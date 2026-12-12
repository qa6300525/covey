"""Tests for plugin settings pages, standard multi-track auth, proxy/agent decoupling, and retired-settings migration."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.channels.subprocess_adapter import SubprocessChannelAdapter
from covey.app.channels.text_router import (
    AGENT_SIGNATURE,
    TextInteractionRouter,
    ZERO_WIDTH_JOIN,
    extract_agent_command,
    format_agent_reply,
    normalize_agent_prefix,
    parse_model_binding,
)
from covey.app.proxy import owner_send, proxy_send
from covey.app.web import web_plugins, web_settings
from covey.core import app_manifest, migrate, plugin_manifest, plugin_rpc, plugin_schema, plugin_store
from covey.core.channels import CanonicalInboundEvent, ChannelCapabilities, ChannelTarget, OutboundMessage


def _base_manifest(**extra):
    data = {
        "manifest_version": 1,
        "id": "demo-conn",
        "name": "示例连接器",
        "version": "1.0.0",
        "description": "用于测试插件设置页、双轨登录与代答发送解耦",
        "publisher": "Covey",
        "homepage": "https://example.com/demo-conn",
        "license": "MIT",
        "official_protocol": True,
        "engines": {"covey": ">=0.1.0", "plugin_protocol": 1},
        "runtime": {"kind": "python_venv", "entry": ["run.py"], "activation": "on_startup"},
        "contributes": {
            "connector": {
                "id": "demo-conn",
                "capabilities": ["status", "auth", "write_actions"],
                "connection_provider": "demo-prov",
                "write_actions": ["proxy_send", "owner_send"],
            },
            "settings_pages": [
                {
                    "id": "proxy-config",
                    "title": "代答与指令设置",
                    "icon": "wrench",
                    "description": "管理代答开关、模型与白名单",
                    "replaces": "proxy",
                    "route": "proxy",
                }
            ],
        },
        "auth": {
            "connection_provider": "demo-web",
            "mode": "multi_step",
            "supported_steps": ["qr", "scanned"],
            "requires_login_after_install": False,
            "status_rpc": True,
            "notice": "默认开启官方只读轨，可选增强轨独立管理。",
            "tracks": [
                {
                    "id": "official_ro",
                    "label": "官方只读轨",
                    "connection_provider": "demo-cli",
                    "optional": False,
                    "unofficial": False,
                    "can_login": False,
                    "can_logout": False,
                    "hint": "由本机凭证自动续期",
                    "default_state": "signed_in",
                },
                {
                    "id": "web_enhanced",
                    "label": "网页增强轨",
                    "connection_provider": "demo-web",
                    "optional": True,
                    "unofficial": True,
                    "can_login": True,
                    "can_logout": True,
                    "hint": "仅影响增强代答功能",
                    "default_state": "signed_out",
                },
            ],
        },
        "configuration": {
            "type": "object",
            "properties": {
                "enabled_auto": {
                    "type": "boolean",
                    "title": "自动回复开关",
                    "default": False,
                    "confirm_off": {
                        "text": "关闭后将停止自动代答，确定关闭吗？",
                        "confirm_label": "确认关闭",
                    },
                },
                "default_model": {
                    "type": "object",
                    "title": "默认模型",
                    "format": "model_binding",
                    "default": {"harness": "codex", "provider": "official", "model": "gpt-5", "effort": "medium"},
                },
                "group_a": {
                    "type": "object",
                    "title": "高级选项",
                    "properties": {
                        "nested_model": {
                            "type": "object",
                            "title": "子分组模型",
                            "format": "model_binding",
                        },
                        "prefix": {"type": "string", "title": "命令前缀", "default": "/agent"},
                    },
                },
            },
        },
        "permissions": {
            "network_hosts": ["api.example.com"],
            "local_data": True,
            "connections": ["demo-web"],
            "write_confirmation": "confirm_always",
            "risk_level": "medium",
            "summary": ["代发与代答外发"],
        },
    }
    data.update(extra)
    return data


def _install_plugin(tmp_root: Path, manifest_dict: dict, *, enabled: bool = True) -> tuple[plugin_store.PluginPaths, Path]:
    state_dir = tmp_root / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    paths = plugin_store.PluginPaths(data_home=tmp_root, state_dir=state_dir)
    plugin_store.ensure_layout(paths)
    pid = manifest_dict["id"]
    ver = manifest_dict["version"]
    vdir = paths.plugin_version_dir(pid, ver)
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "covey-plugin.json").write_text(json.dumps(manifest_dict, ensure_ascii=False), encoding="utf-8")
    (vdir / "run.py").write_text("# stub\n", encoding="utf-8")
    reg = {
        "schema_version": 1,
        "plugins": {
            pid: {
                "id": pid,
                "name": manifest_dict["name"],
                "current_version": ver,
                "enabled": enabled,
                "source": "local",
                "installed_at": "2026-12-08T00:00:00Z",
                "updated_at": "2026-12-08T00:00:00Z",
            }
        },
    }
    paths.registry_file.write_text(json.dumps(reg, ensure_ascii=False), encoding="utf-8")
    return paths, state_dir


class PluginSettingsAndAuthManifestTests(unittest.TestCase):
    def test_settings_pages_multi_track_auth_and_schema_validation(self):
        mf = plugin_manifest.parse_manifest_dict(_base_manifest())
        self.assertEqual(len(mf.settings_pages), 1)
        self.assertEqual(mf.settings_pages[0].id, "proxy-config")
        self.assertEqual(mf.settings_pages[0].replaces, "proxy")
        self.assertIsNotNone(mf.auth)
        assert mf.auth is not None
        self.assertEqual(len(mf.auth.tracks), 2)
        self.assertTrue(mf.auth.status_rpc)
        self.assertIn("官方只读轨", mf.auth.notice)

        # Schema validates model_binding (both top-level and inside a 1-level group) and confirm_off
        schema = mf.configuration()
        assert schema is not None
        defaults = plugin_schema.extract_defaults(schema)
        self.assertEqual(defaults["default_model"]["harness"], "codex")
        norm, errs = plugin_schema.validate_config(
            schema,
            {
                "enabled_auto": True,
                "default_model": {"harness": "claude", "provider": "official", "model": "opus", "effort": "high"},
                "group_a": {"nested_model": {"harness": "codex", "model": "gpt-5"}, "prefix": "/ai"},
            },
        )
        self.assertEqual(errs, [])
        self.assertEqual(norm["default_model"]["effort"], "high")
        self.assertEqual(norm["group_a"]["nested_model"]["harness"], "codex")

        # Reject invalid keys in model_binding and non-boolean confirm_off
        _, bad_errs = plugin_schema.validate_config(
            schema,
            {"default_model": {"harness": "claude", "bad_key": "x"}},
            require_required=False,
        )
        self.assertTrue(any("bad_key" in e for e in bad_errs))

        bad_schema = {
            "type": "object",
            "properties": {"name": {"type": "string", "confirm_off": "nope"}},
        }
        with self.assertRaises(plugin_schema.SchemaError):
            plugin_schema.validate_schema(bad_schema)

    def test_settings_pages_rejects_html_and_duplicate_ids(self):
        raw = _base_manifest()
        raw["contributes"]["settings_pages"] = [
            {"id": "p1", "title": "页 1", "html": "<div>x</div>"},
        ]
        with self.assertRaises(plugin_manifest.ManifestError):
            plugin_manifest.parse_manifest_dict(raw)

        raw2 = _base_manifest()
        raw2["contributes"]["settings_pages"] = [
            {"id": "p1", "title": "页 1"},
            {"id": "p1", "title": "页 2"},
        ]
        with self.assertRaises(plugin_manifest.ManifestError):
            plugin_manifest.parse_manifest_dict(raw2)

    def test_web_plugins_projects_settings_pages_multi_track_auth_and_workbench_rpc(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths, state_dir = _install_plugin(Path(tmp), _base_manifest())
            plugin_store.upsert_connection(
                paths,
                "demo-web:web_enhanced",
                {
                    "provider": "demo-web",
                    "owner_plugin_id": "demo-conn",
                    "account_id": "u-1",
                    "display_name": "测试账号",
                    "auth_state": "signed_in",
                },
            )
            fake_runtime = SimpleNamespace(log=lambda _msg: None, plugins=None)
            wp = web_plugins.WebPlugins(SimpleNamespace(runtime=fake_runtime, state_dir=state_dir))
            wp._fallback_manager = web_plugins.PluginManager(paths)
            mgr = wp.manager()

            # Simulate auth.status notification overriding live state
            ok = wp.handle_auth_status(
                "demo-conn",
                {
                    "notice": "实时通道状态正常",
                    "tracks": [
                        {"track_id": "official_ro", "state": "signed_in", "account": "cli-owner"},
                        {"track_id": "web_enhanced", "state": "signed_in", "account": "web-owner"},
                    ],
                },
            )
            self.assertTrue(ok)
            snaps = wp.build_all()
            idx_items = snaps[web_plugins.INDEX_KEY]["items"]
            item_row = next(r for r in idx_items if r["id"] == "demo-conn")
            self.assertEqual(item_row["settings_pages"][0]["id"], "proxy-config")
            self.assertEqual(item_row["settings_pages"][0]["replaces"], "proxy")

            detail = snaps[web_plugins.ITEM_PREFIX + "demo-conn"]
            self.assertEqual(detail["channel_notice"], "实时通道状态正常")
            self.assertEqual(len(detail["auth_tracks"]), 2)
            self.assertEqual(detail["auth_tracks"][0]["track_id"], "official_ro")
            self.assertEqual(detail["auth_tracks"][0]["account"], "cli-owner")
            self.assertEqual(detail["auth_tracks"][1]["state"], "signed_in")
            self.assertEqual(detail["config_schema"]["properties"]["default_model"]["format"], "model_binding")
            self.assertIn("confirm_off", detail["config_schema"]["properties"]["enabled_auto"])

            # workbench_view / workbench_action resolve settings_pages entry_id
            with mock.patch.object(mgr.supervisor, "call", return_value={"ok": True, "sections": [], "refresh_plugin": True}) as mcall:
                _, vdata, vpush = wp.execute({
                    "action": "workbench_view",
                    "plugin_id": "demo-conn",
                    "entry_id": "proxy-config",
                    "route": "proxy",
                })
                self.assertEqual(vdata["ok"], True)
                self.assertFalse(vpush)
                _, adata, apush = wp.execute({
                    "action": "workbench_action",
                    "plugin_id": "demo-conn",
                    "entry_id": "proxy-config",
                    "action_id": "toggle",
                    "client_action_id": "act-1",
                    "payload": {"value": True},
                })
                self.assertTrue(apush)
                self.assertEqual(mcall.call_count, 2)

            # managed_list section: whitelists text/select fields, strips HTML/iframe and unsafe URLs, enforces 32 KB limit
            raw_view = {
                "ok": True,
                "sections": [{
                    "id": "models",
                    "kind": "managed_list",
                    "title": "已添加模型",
                    "description": "粘贴链接维护常用模型",
                    "empty_text": "还没有添加模型",
                    "html": "<script>alert(1)</script>",
                    "iframe_url": "https://evil.example/embed",
                    "add": {
                        "action_id": "add_model",
                        "submit_label": "验证并添加",
                        "fields": [
                            {"name": "source", "label": "模型链接或 ID", "required": True, "placeholder": "粘贴链接"},
                            {"name": "mode", "label": "思考模式", "type": "select", "default": "auto",
                             "options": [{"value": "auto", "label": "自动"}, {"value": "none", "label": "关闭"}]},
                            {"name": "bad", "label": "坏字段", "type": "html"},
                        ],
                    },
                    "items": [
                        {
                            "id": "m1",
                            "title": "demo-alpha",
                            "subtitle": "1M 上下文",
                            "tone": "ok",
                            "badge": "健康",
                            "link_url": "https://models.example.com/m1?workspace=home",
                            "html": "<b>no</b>",
                            "actions": [
                                {"action_id": "edit_model", "label": "修改", "fields": [
                                    {"name": "alias", "label": "简称", "value": "demo-alpha"},
                                ]},
                                {"action_id": "remove_model", "label": "移除", "danger": True},
                                {"action_id": "../bad", "label": "非法动作"},
                            ],
                        },
                        {
                            "id": "m2",
                            "title": "unsafe-link",
                            "link_url": "javascript:alert(1)",
                        },
                        {
                            "id": "m3",
                            "title": "plain-http-remote",
                            "link_url": "http://remote.example.com/m3",
                        },
                        {
                            "id": "m4",
                            "title": "loopback-ok",
                            "link_url": "http://127.0.0.1:8765/m4",
                        },
                    ],
                }],
            }
            with mock.patch.object(mgr.supervisor, "call", return_value=raw_view):
                _, ml_data, _ = wp.execute({
                    "action": "workbench_view",
                    "plugin_id": "demo-conn",
                    "entry_id": "proxy-config",
                    "route": "models",
                })
            sec = ml_data["sections"][0]
            self.assertEqual(sec["kind"], "managed_list")
            self.assertNotIn("html", sec)
            self.assertNotIn("iframe_url", sec)
            self.assertEqual([f["name"] for f in sec["add"]["fields"]], ["source", "mode"])
            self.assertEqual(sec["add"]["fields"][0]["type"], "text")
            self.assertEqual(sec["add"]["fields"][1]["value"], "auto")
            self.assertEqual(len(sec["items"]), 4)
            self.assertNotIn("html", sec["items"][0])
            self.assertEqual(sec["items"][0]["link_url"], "https://models.example.com/m1?workspace=home")
            self.assertEqual([a["action_id"] for a in sec["items"][0]["actions"]], ["edit_model", "remove_model"])
            self.assertNotIn("link_url", sec["items"][1])
            self.assertNotIn("link_url", sec["items"][2])
            self.assertEqual(sec["items"][3]["link_url"], "http://127.0.0.1:8765/m4")

            # fields status copy_text / copy_label pass through workbench_view untouched (with secret redaction)
            copy_view = {
                "ok": True,
                "sections": [{
                    "id": "onboard",
                    "kind": "fields",
                    "fields": [{
                        "key": "connect_cmd",
                        "type": "status",
                        "label": "在 Mac 终端粘贴执行",
                        "status_text": "待完成",
                        "tone": "wait",
                        "copy_text": "ssh devbox 'cat ~/.config/covey/mac-connect.sh' | bash -s -- devbox",
                        "copy_label": "复制命令",
                    }],
                }],
            }
            with mock.patch.object(mgr.supervisor, "call", return_value=copy_view):
                _, cp_data, _ = wp.execute({
                    "action": "workbench_view",
                    "plugin_id": "demo-conn",
                    "entry_id": "proxy-config",
                    "route": "onboard",
                })
            cp_field = cp_data["sections"][0]["fields"][0]
            self.assertEqual(
                cp_field["copy_text"],
                "ssh devbox 'cat ~/.config/covey/mac-connect.sh' | bash -s -- devbox",
            )
            self.assertEqual(cp_field["copy_label"], "复制命令")

            huge_items = [{"id": f"m-{i}", "title": f"model-{i}", "subtitle": "x" * 220} for i in range(180)]
            with mock.patch.object(mgr.supervisor, "call", return_value={
                "ok": True, "sections": [{"id": "models", "kind": "managed_list", "items": huge_items}],
            }):
                with self.assertRaisesRegex(ValueError, "32 KB"):
                    wp.execute({
                        "action": "workbench_view",
                        "plugin_id": "demo-conn",
                        "entry_id": "proxy-config",
                        "route": "models",
                    })


class ProxyAndAgentDecoupleTests(unittest.TestCase):
    def test_v1_plugin_replaces_proxy_sender_hook_and_triggers_proxy_redirect(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, state_dir = _install_plugin(Path(tmp), _base_manifest())
            with mock.patch("covey.core.extensions.hook", return_value=None), \
                 mock.patch("covey.core.extensions.manifests", return_value=()), \
                 mock.patch.dict("os.environ", {"COVEY_DATA_HOME": ""}):
                self.assertTrue(proxy_send.available(state_dir))
                self.assertTrue(owner_send.enabled(state_dir))
                self.assertTrue(app_manifest.proxy_sender(state_dir))
                redir = web_settings.proxy_replacement_page(state_dir)
                self.assertEqual(redir, {"plugin_id": "demo-conn", "page_id": "proxy-config", "title": "代答与指令设置"})

    def test_plugin_proxy_sender_tri_state_and_login_recovery_resend(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, state_dir = _install_plugin(Path(tmp), _base_manifest())
            sent_again = []
            fake_sup = mock.MagicMock()
            fake_sup.get_managed.return_value.snapshot.return_value = {"status": "running", "auth_state": "signed_in"}
            fake_proxy = SimpleNamespace(
                runtime=SimpleNamespace(plugins=SimpleNamespace(supervisor=fake_sup), log=lambda _m: None),
                send_again=lambda _ctx: sent_again.append(True),
            )
            ctx = SimpleNamespace(state_dir=state_dir)
            contact = {"kind": "p2p", "target": "ou_1", "chat_id": "oc_1"}
            batch = {"id": "b1", "attempts": 1, "messages": [{"id": "om_1", "position": 1}]}

            with mock.patch.dict("os.environ", {"COVEY_DATA_HOME": ""}):
                sender = proxy_send.PluginProxySender(fake_proxy)
                fake_sup.call.return_value = {"outcome": "SENT", "message_id": "om_out", "create_time": 1700000000000}
                res = sender.web_send(ctx, {}, contact, batch, "好的")
                self.assertTrue(res["ok"])
                self.assertEqual(res["message_id"], "om_out")

                fake_sup.call.side_effect = plugin_rpc.PluginRpcError(plugin_rpc.ERR_AUTH_EXPIRED, "登录已过期", kind="auth_expired")
                res_auth = sender.web_send(ctx, {}, contact, batch, "好的")
                self.assertFalse(res_auth["ok"])
                self.assertFalse(res_auth["submitted"])
                self.assertEqual(res_auth["type"], "auth")

                # Login tracker transitions expired -> signed_in and triggers send_again
                login = proxy_send.PluginProxyLogin(fake_proxy)
                fake_sup.get_managed.return_value.snapshot.return_value = {"status": "running", "auth_state": "expired"}
                self.assertFalse(login.check_login(ctx, {}))
                login.status_next = 0.0
                fake_sup.get_managed.return_value.snapshot.return_value = {"status": "running", "auth_state": "signed_in"}
                self.assertTrue(login.check_login(ctx, {}))
                self.assertEqual(sent_again, [True])

    def test_text_router_custom_prefix_default_model_and_anti_recursion_footer(self):
        self.assertEqual(normalize_agent_prefix(" /ai "), "/ai")
        self.assertEqual(normalize_agent_prefix("/stop"), "/agent")
        self.assertEqual(extract_agent_command("\u200b/ai 帮我总结", "/ai"), "帮我总结")
        self.assertIsNone(extract_agent_command("/ais 帮我总结", "/ai"))
        self.assertIsNone(extract_agent_command("/ai/path", "/ai"))

        self.assertEqual(
            parse_model_binding({"harness": "claude", "provider": "acme", "model": "opus", "effort": "high"}),
            ("claude", "acme/opus", "high"),
        )
        self.assertEqual(parse_model_binding("codex:gpt-5"), ("codex", "gpt-5", ""))

        guarded = format_agent_reply("/ai 继续看下", prefix="/ai", append_signature=True)
        self.assertTrue(guarded.startswith(ZERO_WIDTH_JOIN))
        self.assertTrue(guarded.endswith(AGENT_SIGNATURE))
        # Not duplicated when already present
        self.assertEqual(format_agent_reply(guarded, prefix="/ai", append_signature=True), guarded)

        router = TextInteractionRouter()
        router.set_channel_config(
            "demo",
            agent_prefix="/ai",
            default_model={"harness": "claude", "model": "opus", "effort": "high"},
        )
        ev = CanonicalInboundEvent(
            channel="demo",
            account_id="a1",
            event_id="e1",
            message_id="m1",
            chat_id="c1",
            actor_id="u1",
            text="/ai 查一下状态",
            chat_type="p2p",
            is_owner=True,
        )
        decision = router.route(ev)
        self.assertEqual(decision.action, "agent_command")
        self.assertEqual(decision.text, "查一下状态")
        self.assertEqual(decision.agent_prefix, "/ai")
        self.assertEqual(decision.default_model["harness"], "claude")

    def test_subprocess_adapter_raw_message_mapping_and_reactions(self):
        fake_sup = mock.MagicMock()
        fake_sup.call.return_value = {"ok": True, "outcome": "SENT", "message_id": "raw_reply_1"}
        adapter = SubprocessChannelAdapter(
            "demo-conn",
            fake_sup,
            channel_id="demo",
            capabilities=ChannelCapabilities(reactions=True),
        )
        adapter._stopped = False
        adapter.remember_peer("ch_demo_c1", "raw_chat_1", "acct_1")
        adapter.remember_message("ch_demo_m1", "raw_msg_1")
        target = ChannelTarget(channel="demo", chat_id="ch_demo_c1", reply_to_message_id="ch_demo_m1")

        self.assertTrue(adapter.react(target, "ch_demo_m1", "OnIt"))
        self.assertTrue(adapter.unreact(target, "ch_demo_m1", "OnIt"))
        adapter.send(target, "ref-1", OutboundMessage(text="hello", kind="answer"))

        methods = [c.args[1] for c in fake_sup.call.call_args_list]
        self.assertEqual(methods, ["channel.react", "channel.unreact", "channel.send"])
        self.assertEqual(fake_sup.call.call_args_list[0].args[2]["message_id"], "raw_msg_1")
        self.assertEqual(fake_sup.call.call_args_list[2].args[2]["reply_to"], "raw_msg_1")

    def test_build_model_catalog_excludes_native_default_entries(self):
        choices = {
            "claude:default": {"harness": "claude", "title": "Claude Code", "provider": "official", "provider_title": "官方", "display_name": "Default (recommended)", "levels": ["high"]},
            "claude:claude-opus": {"harness": "claude", "title": "Claude Code", "provider": "official", "provider_title": "官方", "display_name": "Claude Opus", "levels": ["high", "medium"], "recommended": "high"},
        }
        cat = web_settings.build_model_catalog(choices)
        self.assertEqual(len(cat), 1)
        models = cat[0]["providers"][0]["models"]
        self.assertEqual([m["id"] for m in models], ["claude-opus"])
        self.assertTrue(all(ef["value"] != "recommended" for ef in models[0]["efforts"]))


class RetiredSettingsMigrateTests(unittest.TestCase):
    def test_migrates_proxy_agent_anywhere_and_main_thread_with_backup_and_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "proxy").mkdir(parents=True)
            (state / "agent-anywhere").mkdir(parents=True)
            (state / "proxy" / "settings.json").write_text(
                json.dumps({"enabled": True, "harness": "pi", "model": "old-m", "effort": "high"}),
                encoding="utf-8",
            )
            (state / "agent-anywhere" / "settings.json").write_text(
                json.dumps({"prefix": "/ai", "harness": "removed_ext_engine", "model": "m1", "effort": "low"}),
                encoding="utf-8",
            )
            (state / "main-thread.json").write_text(
                json.dumps({
                    "harness": "pi",
                    "model": "m-main",
                    "effort": "high",
                    "model_harness": "pi",
                    "topic_defaults": {"harness": "removed_ext_engine", "model": "m-t", "effort": "medium", "run_mode": "worktree"},
                    "fallback": {"harness": "pi", "model": "m-fb"},
                    "assist": {"harness": "pi", "off": False, "model": "m-a"},
                }),
                encoding="utf-8",
            )

            plan = migrate.plan_retired_settings(state)
            self.assertIsNotNone(plan["proxy"])
            self.assertIsNotNone(plan["agent_anywhere"])
            self.assertEqual(len(plan["main_thread"]), 3)
            self.assertEqual(len(plan["notices"]), 1)

            # Backup failure leaves all files untouched
            with mock.patch.object(migrate.shutil, "copy2", side_effect=OSError("disk full")):
                written, failed = migrate.retire_settings(state)
                self.assertEqual((written, failed), (0, ["backup"]))
            self.assertEqual(json.loads((state / "proxy" / "settings.json").read_text())["harness"], "pi")

            # Real run migrates safely and writes notice
            summary = migrate.migrate(state)
            self.assertEqual(summary[migrate.RETIRED_SETTINGS], {"written": 3, "failed": 0})
            proxy_after = json.loads((state / "proxy" / "settings.json").read_text())
            self.assertNotEqual(proxy_after["harness"], "pi")
            self.assertEqual(proxy_after["model"], "")

            anywhere_after = json.loads((state / "agent-anywhere" / "settings.json").read_text())
            self.assertEqual(anywhere_after["prefix"], "/ai")
            self.assertNotEqual(anywhere_after["harness"], "removed_ext_engine")
            self.assertEqual(anywhere_after["model"], "")

            main_after = json.loads((state / "main-thread.json").read_text())
            self.assertEqual(main_after["harness"], "")
            self.assertNotIn("model_harness", main_after)
            self.assertEqual(main_after["topic_defaults"]["harness"], "")
            self.assertEqual(main_after["topic_defaults"]["run_mode"], "worktree")
            self.assertNotIn("fallback", main_after)
            # Assist choice stays named (contract preserved), surfaced via notice
            self.assertEqual(main_after["assist"]["harness"], "pi")

            notice = migrate.read_retired_settings_notice(state)
            self.assertTrue(notice.get("backup"))
            self.assertGreaterEqual(len(notice.get("items") or ()), 5)

            # Idempotent re-run does nothing
            self.assertEqual(migrate.migrate(state), {})

    def test_retired_settings_unbinds_proxy_contacts_on_retired_topics_preserving_history(self):
        from covey.core import proxy as proxy_records

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "proxy").mkdir(parents=True)
            (state / "proxy" / "settings.json").write_text(
                json.dumps({"enabled": True, "group_chat_id": "oc_proxy", "harness": "pi", "model": "old-m"}),
                encoding="utf-8",
            )
            old_topic = "a1" * 32
            prov_topic = "b2" * 32
            live_topic = "c3" * 32
            topics = {
                old_topic: {
                    "topic_id": old_topic, "chat_id": "oc_proxy", "root_id": "om_old_root",
                    "harness_id": "pi", "model": "", "title": "旧引擎代答历史",
                    "proxy": {"contact": "p2p:ou_old", "chat_id": "oc_proxy", "root_id": "om_old_root"},
                },
                prov_topic: {
                    "topic_id": prov_topic, "chat_id": "oc_proxy", "root_id": "om_prov_root",
                    "harness_id": "claude", "model": "magpie/gpt-x", "title": "旧供应商代答历史",
                    "proxy": {"contact": "p2p:ou_prov", "chat_id": "oc_proxy", "root_id": "om_prov_root"},
                },
                live_topic: {
                    "topic_id": live_topic, "chat_id": "oc_proxy", "root_id": "om_live_root",
                    "harness_id": "claude", "model": "claude-opus-5-5", "title": "正常代答历史",
                    "proxy": {"contact": "p2p:ou_live", "chat_id": "oc_proxy", "root_id": "om_live_root"},
                },
            }
            for tid, data in topics.items():
                path = state / "topics" / tid / "topic.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

            proxy_records.write_contact(state, {
                "key": "p2p:ou_old", "kind": "p2p", "target": "ou_old", "name": "旧引擎联系人",
                "added_at": 100, "seen": ["m1"], "topic_id": old_topic, "root_id": "om_old_root",
                "model_synced_at": 101.0,
            })
            proxy_records.write_contact(state, {
                "key": "p2p:ou_prov", "kind": "p2p", "target": "ou_prov", "name": "旧供应商联系人",
                "added_at": 200, "seen": ["m2"], "topic_id": prov_topic, "root_id": "om_prov_root",
            })
            proxy_records.write_contact(state, {
                "key": "p2p:ou_live", "kind": "p2p", "target": "ou_live", "name": "正常联系人",
                "added_at": 300, "seen": ["m3"], "topic_id": live_topic, "root_id": "om_live_root",
            })

            plan = migrate.plan_retired_settings(state)
            self.assertIsNotNone(plan["proxy"])
            self.assertEqual(len(plan["proxy_contacts"]), 2)
            planned_topics = {item["topic_id"] for item in plan["proxy_contacts"]}
            self.assertEqual(planned_topics, {old_topic, prov_topic})

            # Backup failure leaves contacts and settings untouched
            with mock.patch.object(migrate.shutil, "copy2", side_effect=OSError("disk full")):
                self.assertEqual(migrate.retire_settings(state), (0, ["backup"]))
            by_key = {c["key"]: c for c in proxy_records.read_contacts(state)}
            self.assertEqual(by_key["p2p:ou_old"]["topic_id"], old_topic)

            # Full migration freezes retired topics, rewrites proxy settings, and unbinds stale contacts
            summary = migrate.migrate(state)
            self.assertEqual(summary[migrate.RETIRED_TOPICS], {"written": 2, "failed": 0})
            self.assertEqual(summary[migrate.RETIRED_SETTINGS], {"written": 3, "failed": 0})

            by_key = {c["key"]: c for c in proxy_records.read_contacts(state)}
            for stale_key, expected_seen in (("p2p:ou_old", ["m1"]), ("p2p:ou_prov", ["m2"])):
                self.assertNotIn("topic_id", by_key[stale_key])
                self.assertNotIn("root_id", by_key[stale_key])
                self.assertNotIn("model_synced_at", by_key[stale_key])
                self.assertEqual(by_key[stale_key]["seen"], expected_seen)
            self.assertEqual(by_key["p2p:ou_live"]["topic_id"], live_topic)
            self.assertEqual(by_key["p2p:ou_live"]["root_id"], "om_live_root")

            # Original frozen topics remain intact and readable
            self.assertEqual(
                json.loads((state / "topics" / old_topic / "topic.json").read_text(encoding="utf-8")),
                {**topics[old_topic], "retired": "harness"},
            )
            self.assertEqual(
                json.loads((state / "topics" / prov_topic / "topic.json").read_text(encoding="utf-8")),
                {**topics[prov_topic], "retired": "provider"},
            )
            # Backups include both retired-topics and retired-settings (settings + unbound contacts)
            notice = migrate.read_retired_settings_notice(state)
            self.assertTrue(any(item.get("action") == "unbind" for item in notice.get("items") or ()))
            backup_dir = state / notice["backup"]
            self.assertTrue(backup_dir.is_dir())
            backed_files = sorted(str(p.relative_to(backup_dir)) for p in backup_dir.rglob("*.json"))
            self.assertIn("proxy/settings.json", backed_files)
            self.assertEqual(len([f for f in backed_files if f.startswith("proxy/contacts/")]), 2)
            self.assertEqual(migrate.migrate(state), {})

    def test_retired_settings_reruns_for_stale_proxy_contacts_after_older_migration_mark(self):
        from covey.core import proxy as proxy_records
        from covey.core.roster import NAMES as ACTIVE_HARNESSES, RETIRED as REMOVED_HARNESSES

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "proxy").mkdir(parents=True)
            (state / "proxy" / "settings.json").write_text(
                json.dumps({"enabled": True, "group_chat_id": "oc_proxy", "harness": "claude", "model": ""}),
                encoding="utf-8",
            )
            old_topic = "d4" * 32
            topic_path = state / "topics" / old_topic / "topic.json"
            topic_path.parent.mkdir(parents=True, exist_ok=True)
            topic_data = {
                "topic_id": old_topic, "chat_id": "oc_proxy", "root_id": "om_frozen_root",
                "harness_id": "pi", "retired": "harness", "title": "旧冻结话题",
            }
            topic_path.write_text(json.dumps(topic_data, ensure_ascii=False), encoding="utf-8")
            proxy_records.write_contact(state, {
                "key": "p2p:ou_stale", "kind": "p2p", "target": "ou_stale", "name": "遗留联系人",
                "added_at": 100, "seen": [], "topic_id": old_topic, "root_id": "om_frozen_root",
            })
            # Simulate an older release's migrations.json mark that predates proxy-contacts coverage
            old_covers = sorted(
                [f"harness:{name}" for name in REMOVED_HARNESSES]
                + [f"active:{name}" for name in ACTIVE_HARNESSES]
            )
            (state / migrate.MIGRATIONS).write_text(
                json.dumps({
                    migrate.DESK_RETIRE: {"done": True},
                    migrate.PROJECT_JOINED: {"done": True},
                    migrate.MEMORY_V2: {"done": True},
                    migrate.RETIRED_TOPICS: {"done": True, "covers": sorted(migrate._retired_names())},
                    migrate.RETIRED_SETTINGS: {"done": True, "covers": old_covers},
                }),
                encoding="utf-8",
            )

            summary = migrate.migrate(state)
            self.assertEqual(summary[migrate.RETIRED_SETTINGS], {"written": 1, "failed": 0})
            [contact] = proxy_records.read_contacts(state)
            self.assertNotIn("topic_id", contact)
            self.assertNotIn("root_id", contact)
            self.assertEqual(json.loads(topic_path.read_text(encoding="utf-8")), topic_data)
            self.assertEqual(migrate.migrate(state), {})


if __name__ == "__main__":
    unittest.main()
