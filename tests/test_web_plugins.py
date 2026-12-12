"""End-to-end tests for Bridge Plugin Center sync (``plugin:index`` / ``plugin:item:<id>``), dual-lane ``plugin_op``
dispatch, all 22 plugin actions, write-only secrets, redacted logs, read-only inbox hooks and < v80 compatibility."""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.app.plugins.manager import PluginManager
from covey.app.web import web_plugins, web_sync as app_web
from covey.core import plugin_logs, plugin_market, plugin_ops, plugin_store
from covey.core.state import read_object
from test_web_sync import WebCase


FAKE_WEB_PLUGIN_SCRIPT = textwrap.dedent(
    """\
    import json
    import sys

    polls = 0
    pin_submitted = []
    logged_out = []
    config_updates = []

    def send(obj):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") or {}

        if method == "shutdown":
            break
        if method == "config.update":
            config_updates.append(params)
            sys.stderr.write(f"config updated secret={(params.get('secrets') or {}).get('api_key', '')}\\n")
            sys.stderr.flush()
            continue
        if method == "connection.resumed":
            continue

        if method == "initialize":
            sec = (params.get("secrets") or {}).get("api_key", "")
            sys.stderr.write(f"boot ok secret={sec}\\n")
            sys.stderr.flush()
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "ok": True,
                    "version": params.get("version", "1.0.0"),
                    "capabilities": ["status", "auth", "inbox"],
                    "auth_state": "signed_out",
                },
            })
            continue

        if method == "ping":
            send({"jsonrpc": "2.0", "id": rid, "result": {"pong": True}})
            continue

        if method == "settings.check":
            cfg = params.get("config") or {}
            if cfg.get("endpoint") == "https://bad.example.com":
                send({"jsonrpc": "2.0", "id": rid, "result": {"ok": False, "message": "无法连通该接口地址"}})
            else:
                send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True, "message": "连通正常"}})
            continue

        if method == "auth.start":
            polls = 0
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "step": "qr",
                    "step_id": "step-qr-1",
                    "title": "扫码登录",
                    "qr_url": "https://login.example.com/qr/demo-session",
                    "poll_interval_ms": 1500,
                    "expires_in_seconds": 180,
                },
            })
            continue

        if method == "auth.poll":
            polls += 1
            if polls == 1:
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {"step": "scanned", "step_id": "step-scan", "prompt": "已在手机扫码，请确认"},
                })
            else:
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "step": "pin",
                        "step_id": "step-pin",
                        "prompt": "请输入 6 位数字验证码",
                        "min_length": 6,
                        "max_length": 6,
                        "attempts_left": 3,
                    },
                })
            continue

        if method == "auth.submit":
            vals = params.get("values") or {}
            pin = str(vals.get("pin") or "")
            pin_submitted.append(pin)
            if pin == "123456":
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "step": "succeeded",
                        "account_id": "acct-demo-1",
                        "display_name": "测试账号",
                        "credentials": {"access_token": "tok-super-secret-value-9999"},
                    },
                })
            else:
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "step": "pin",
                        "step_id": "step-pin",
                        "prompt": "验证码错误，请重试",
                        "min_length": 6,
                        "max_length": 6,
                        "attempts_left": 2,
                        "error": "验证码错误",
                    },
                })
            continue

        if method == "auth.logout":
            logged_out.append(params.get("connection_id"))
            send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}})
            continue

        if method == "connector.inbox":
            limit = int(params.get("limit") or 20)
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "items": [
                        {
                            "id": "m-1",
                            "chat_name": "产品讨论群",
                            "sender": "王明",
                            "snippet": "请查看接口文档 token=demo-secret-token-1234567890",
                            "at": 1700000001,
                            "open_url": "https://chat.example.com/thread/1",
                            "unread_hint": "3 条未读",
                        },
                        {
                            "id": "m-2",
                            "chat_name": "安全测试",
                            "sender": "外部",
                            "snippet": "危险链接应被过滤",
                            "at": "2026-12-08T01:00:00Z",
                            "open_url": "javascript:alert(1)",
                        },
                    ][:limit]
                },
            })
            continue

        send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}})
    """
)


def _make_manifest(
    plugin_id: str,
    version: str,
    *,
    name: str = "演示连接器",
    description: str = "支持扫码、配置与只读收件箱的测试插件",
    official_protocol: bool = True,
    risk_notice: str = "",
    requires_login: bool = False,
    extra_hosts: tuple[str, ...] = (),
) -> dict:
    return {
        "manifest_version": 1,
        "id": plugin_id,
        "name": name,
        "version": version,
        "description": description,
        "publisher": "Example Team",
        "homepage": "https://plugins.example.com/" + plugin_id,
        "license": "MIT",
        "official_protocol": official_protocol,
        **({"risk_notice": risk_notice} if risk_notice else {}),
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "binary",
            "entry": ["run.sh"],
            "activation": "on_startup",
            "ready_timeout_seconds": 15,
            "rpc_timeout_seconds": 15,
        },
        "contributes": {
            "connector": {
                "id": plugin_id,
                "capabilities": ["inbox"],
                "connection_provider": plugin_id,
            }
        },
        "auth": {
            "connection_provider": plugin_id,
            "mode": "multi_step",
            "supported_steps": ["qr", "scanned", "pin"],
            "requires_login_after_install": requires_login,
        },
        "configuration": {
            "type": "object",
            "required": ["endpoint"],
            "properties": {
                "endpoint": {
                    "type": "string",
                    "title": "服务地址",
                    "format": "uri",
                    "default": "https://api.example.com",
                    "clears_secrets": ["api_key"],
                },
                "mode": {
                    "type": "string",
                    "title": "同步模式",
                    "oneOf": [
                        {"const": "fast", "title": "极速"},
                        {"const": "safe", "title": "稳妥"},
                    ],
                    "default": "safe",
                },
                "notes": {
                    "type": "string",
                    "title": "备注",
                    "format": "textarea",
                    "minLength": 0,
                    "maxLength": 200,
                },
                "model": {
                    "type": "string",
                    "title": "辅助模型",
                    "format": "model_picker",
                },
            },
        },
        "secrets": [
            {
                "key": "api_key",
                "title": "接口密钥",
                "description": "仅写不回显的接口凭证",
                "managed_by": "user",
                "required": False,
            }
        ],
        "settings_check": {"enabled": True, "timeout_seconds": 10},
        "permissions": {
            "network_hosts": ["api.example.com", "login.example.com", *extra_hosts],
            "local_data": True,
            "connections": [plugin_id],
            "write_confirmation": "confirm_external",
            "risk_level": "low" if official_protocol else "high",
            "summary": ["访问测试接口并拉取只读消息摘要"],
        },
    }


def _build_tarball(dest: Path, manifest: dict, script_body: str = FAKE_WEB_PLUGIN_SCRIPT) -> tuple[str, int]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        mf_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        info = tarfile.TarInfo("covey-plugin.json")
        info.size = len(mf_bytes)
        info.mode = 0o600
        tf.addfile(info, io.BytesIO(mf_bytes))

        py_bytes = script_body.encode("utf-8")
        py_info = tarfile.TarInfo("plugin_main.py")
        py_info.size = len(py_bytes)
        py_info.mode = 0o600
        tf.addfile(py_info, io.BytesIO(py_bytes))

        sh_bytes = f"#!/bin/sh\nexec {sys.executable} -u \"$(dirname \"$0\")/plugin_main.py\"\n".encode("utf-8")
        sh_info = tarfile.TarInfo("run.sh")
        sh_info.size = len(sh_bytes)
        sh_info.mode = 0o700
        tf.addfile(sh_info, io.BytesIO(sh_bytes))
    raw = buf.getvalue()
    dest.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest(), len(raw)


def _write_market_index(dest: Path, market_id: str, name: str, trust_tier: str, entries: list[dict]) -> None:
    payload = {
        "index_version": 1,
        "market_id": market_id,
        "name": name,
        "trust_tier": trust_tier,
        "updated_at": "2026-12-08T00:00:00Z",
        "plugins": entries,
    }
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


class WebPluginsEndToEndTest(WebCase):
    def setUp(self):
        super().setUp()
        exec_base = os.environ.get("BRIDGE_TEST_EXEC_TMPDIR") or None
        self.tmp_plugins = tempfile.TemporaryDirectory(dir=exec_base)
        self.addCleanup(self.tmp_plugins.cleanup)
        self.data_root = Path(self.tmp_plugins.name) / "data"
        self.market_dir = Path(self.tmp_plugins.name) / "markets"
        self.market_dir.mkdir(parents=True, exist_ok=True)
        self.paths = plugin_store.PluginPaths(self.data_root, self.state)
        self._real_extension_declared_markets = plugin_market._extension_declared_markets
        ext_markets = mock.patch.object(plugin_market, "_extension_declared_markets", return_value=[])
        ext_markets.start()
        self.addCleanup(ext_markets.stop)
        self.pm = PluginManager(self.paths)
        self.addCleanup(self.pm.close)
        self.addCleanup(self.sync.ops.web_plugins.wait_workers, 5.0)
        self.runtime.plugins = self.pm
        self.runtime.access.is_owner = lambda uid: True
        self.env.features = ()
        self.seq = 0

        # Configure local file:// official + private static markets (zero external network).
        mf_v1 = _make_manifest("demo-conn", "1.0.0", requires_login=True)
        sha_v1, size_v1 = _build_tarball(self.market_dir / "demo-conn-1.0.0.tar.gz", mf_v1)
        self.official_index = self.market_dir / "official.json"
        _write_market_index(
            self.official_index,
            plugin_market.OFFICIAL_MARKET_ID,
            "官方测试源",
            "official",
            [{
                "id": "demo-conn",
                "category": "connector",
                "tags": ["inbox", "demo"],
                "manifest": mf_v1,
                "packages": [{
                    "platforms": ["any"],
                    "url": (self.market_dir / "demo-conn-1.0.0.tar.gz").as_uri(),
                    "sha256": sha_v1,
                    "size_bytes": size_v1,
                }],
            }],
        )

        mf_priv = _make_manifest(
            "priv-chat",
            "0.5.0",
            name="私源渠道",
            official_protocol=False,
            risk_notice="使用非官方协议接入，存在账号风控风险",
        )
        sha_priv, size_priv = _build_tarball(self.market_dir / "priv-chat-0.5.0.tar.gz", mf_priv)
        self.private_index = self.market_dir / "private.json"
        _write_market_index(
            self.private_index,
            "team-private",
            "团队私有源",
            "private",
            [{
                "id": "priv-chat",
                "category": "channel",
                "tags": ["wechat"],
                "manifest": mf_priv,
                "packages": [{
                    "platforms": ["any"],
                    "url": (self.market_dir / "priv-chat-0.5.0.tar.gz").as_uri(),
                    "sha256": sha_priv,
                    "size_bytes": size_priv,
                }],
            }],
        )
        plugin_market.add_market_source(self.paths, plugin_market.OFFICIAL_MARKET_ID, self.official_index.as_uri(),
                                        name="官方测试源", trust_tier="official")
        plugin_market.add_market_source(self.paths, "team-private", self.private_index.as_uri(),
                                        name="团队私有源", trust_tier="private")

        self.sync.ops.web_plugins.upgrade_observe_seconds = 0.05
        self.web.contract = 80
        self.web.writes_acks = True
        self.web.skips = True

    def _run_plugin_op(self, *, topic="", project="", **payload) -> dict:
        self.seq += 1
        op_id = f"op-plug-{self.seq}"
        self.web.op("plugin_op", self.seq, op_id, topic=topic, project=project, **payload)
        with mock.patch.object(app_web, "OP_WAIT", 5.0):
            self.sync.inbox_once()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            found = next((a for a in self.web.acks if a.get("op_id") == op_id), None)
            if found is not None:
                return found
            time.sleep(0.02)
        self.fail(f"timed out waiting for ack of {op_id}")

    def _wait_op_settled(self, op_run_id: str, timeout: float = 8.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rec = read_object(self.paths.ops_file)
            for op in rec.get("ops") or ():
                if op.get("op_run_id") == op_run_id and op.get("state") in ("succeeded", "failed", "canceled"):
                    return op
            time.sleep(0.03)
        self.fail(f"async plugin op {op_run_id} did not settle in {timeout}s")

    def _latest_setting(self, key: str) -> dict | None:
        items = [it for it in self.web.items("settings") if it.get("key") == key]
        return items[-1]["data"] if items else None

    def test_old_page_under_v80_gets_no_plugin_keys_and_v80_handshake_pushes_incrementally(self):
        self.web.contract = 79
        self.sync.page_contract = None
        self.sync.pass_once()
        self.assertEqual([it for it in self.web.items("settings") if str(it["key"]).startswith("plugin:")], [])
        self.assertEqual(self.sync.push_plugins(force=True), 0)

        self.web.contract = 80
        self.sync.inbox_once()  # Handshake updates page_contract -> 80 and resets plugins_stamps.
        self.assertEqual(self.sync.page_contract, 80)
        pushed = self.sync.push_plugins()
        self.assertGreaterEqual(pushed, 1)
        idx = self._latest_setting("plugin:index")
        self.assertIsNotNone(idx)
        self.assertEqual(idx["v"], 80)
        self.assertEqual(len(idx["markets"]), 2)
        self.assertEqual(self.sync.push_plugins(), 0)  # Unchanged stamps skip redundant push.

    def test_extension_declared_plugin_markets_included_in_configured_and_index(self):
        ext_mf = _make_manifest("ext-demo", "1.0.0", name="扩展私有插件")
        ext_sha, ext_size = _build_tarball(self.market_dir / "ext-demo-1.0.0.tar.gz", ext_mf)
        ext_index = self.market_dir / "ext-private.json"
        _write_market_index(
            ext_index,
            "ext-company",
            "扩展私有源",
            "private",
            [{
                "id": "ext-demo",
                "category": "connector",
                "tags": ["internal"],
                "manifest": ext_mf,
                "packages": [{
                    "platforms": ["any"],
                    "url": (self.market_dir / "ext-demo-1.0.0.tar.gz").as_uri(),
                    "sha256": ext_sha,
                    "size_bytes": ext_size,
                }],
            }],
        )
        declared_json = json.dumps([{
            "id": "ext-company",
            "name": "扩展私有源",
            "url": ext_index.as_uri(),
            "trust_tier": "private",
            "enabled": True,
        }], ensure_ascii=False)

        with mock.patch.object(plugin_market, "_extension_declared_markets", self._real_extension_declared_markets), \
                mock.patch.object(
                    plugin_market.extensions,
                    "setting",
                    side_effect=lambda name, default="": declared_json if name == "plugin_markets" else default,
                ):
            configured = plugin_market.configured_markets(self.paths)
            by_id = {m["id"]: m for m in configured}
            self.assertEqual(set(by_id), {plugin_market.OFFICIAL_MARKET_ID, "team-private", "ext-company"})
            self.assertEqual(by_id["ext-company"]["name"], "扩展私有源")
            self.assertEqual(by_id["ext-company"]["url"], ext_index.as_uri())
            self.assertEqual(by_id["ext-company"]["trust_tier"], "private")
            self.assertFalse(by_id["ext-company"]["builtin"])

            self.sync.inbox_once()
            ack_sync = self._run_plugin_op(action="market_sync", market_id="ext-company")
            self.assertEqual(ack_sync["state"], "done")
            self.assertTrue(ack_sync["data"]["ok"])

            self.sync.push_plugins(force=True)
            idx = self._latest_setting("plugin:index")
            self.assertIsNotNone(idx)
            markets_by_id = {m["id"]: m for m in idx["markets"]}
            self.assertEqual(set(markets_by_id), {plugin_market.OFFICIAL_MARKET_ID, "team-private", "ext-company"})
            self.assertEqual(markets_by_id["ext-company"]["name"], "扩展私有源")
            self.assertEqual(markets_by_id["ext-company"]["kind"], "private")
            self.assertEqual(markets_by_id["ext-company"]["count"], 1)

    def test_dual_lane_read_does_not_block_behind_slow_write_lane(self):
        self.sync.inbox_once()  # Learn contract=80.
        entered = threading.Event()
        release = threading.Event()
        orig_refresh = plugin_market.refresh_all_markets

        def slow_refresh(paths, market_id="", include_official=True):
            entered.set()
            release.wait(5.0)
            return orig_refresh(paths, market_id=market_id, include_official=include_official)

        with mock.patch.object(plugin_market, "refresh_all_markets", side_effect=slow_refresh), \
                mock.patch.object(app_web, "OP_WAIT", 0.0):
            self.seq += 1
            write_id = f"op-write-{self.seq}"
            self.web.op("plugin_op", self.seq, write_id, action="market_sync")
            self.seq += 1
            read_id = f"op-read-{self.seq}"
            self.web.op("plugin_op", self.seq, read_id, action="catalog_fetch")
            self.sync.inbox_once()

            self.assertTrue(entered.wait(3.0), "write op did not start")
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if any(a.get("op_id") == read_id for a in self.web.acks):
                    break
                time.sleep(0.02)
            read_ack = next((a for a in self.web.acks if a.get("op_id") == read_id), None)
            self.assertIsNotNone(read_ack, "plugin-read lane was blocked by plugins write lane")
            self.assertEqual(read_ack["state"], "done")
            self.assertFalse(any(a.get("op_id") == write_id for a in self.web.acks))
            release.set()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if any(a.get("op_id") == write_id for a in self.web.acks):
                    break
                time.sleep(0.02)
            self.assertTrue(any(a.get("op_id") == write_id and a.get("state") == "done" for a in self.web.acks))

    def test_full_22_action_lifecycle_secrets_auth_logs_inbox_and_uninstall_deletion(self):
        self.sync.inbox_once()  # Handshake v80.

        # 1. market_sync + 2. catalog_fetch
        ack_sync = self._run_plugin_op(action="market_sync")
        self.assertEqual(ack_sync["state"], "done")
        self.assertTrue(ack_sync["data"]["ok"])

        ack_cat = self._run_plugin_op(action="catalog_fetch", source="official", q="demo")
        self.assertEqual(ack_cat["state"], "done")
        self.assertEqual([it["id"] for it in ack_cat["data"]["items"]], ["demo-conn"])
        self.assertEqual(len(ack_cat["data"]["markets"]), 2)

        # 3. preview + 4. preview_status + 5. preview_cancel
        ack_prev_cancel = self._run_plugin_op(action="preview", plugin_id="priv-chat", market_id="team-private")
        self.assertEqual(ack_prev_cancel["state"], "done")
        self.assertIn("unofficial_risk", ack_prev_cancel["data"])
        prev_cancel_id = ack_prev_cancel["data"]["preview_id"]
        ack_status = self._run_plugin_op(action="preview_status", preview_id=prev_cancel_id)
        self.assertEqual(ack_status["data"]["status"], "ready")
        ack_cancel = self._run_plugin_op(action="preview_cancel", preview_id=prev_cancel_id)
        self.assertTrue(ack_cancel["data"]["ok"])
        ack_status_after = self._run_plugin_op(action="preview_status", preview_id=prev_cancel_id)
        self.assertEqual(ack_status_after["data"]["status"], "missing")

        # 6. preview + 7. async install (returns op_run_id immediately, active_ops settles with next='auth')
        ack_prev = self._run_plugin_op(action="preview", plugin_id="demo-conn", market_id=plugin_market.OFFICIAL_MARKET_ID)
        self.assertEqual(ack_prev["state"], "done")
        preview = ack_prev["data"]
        self.assertIsInstance(preview["expires_at"], int)
        self.assertEqual(preview["publisher"], "Example Team")

        ack_inst = self._run_plugin_op(
            action="install",
            plugin_id="demo-conn",
            preview_id=preview["preview_id"],
            permissions_digest=preview["permissions_digest"],
        )
        self.assertEqual(ack_inst["state"], "done")
        op_run_id = ack_inst["data"]["op_run_id"]
        self.assertTrue(op_run_id.startswith("op-"))
        settled = self._wait_op_settled(op_run_id)
        self.assertEqual(settled["state"], "succeeded")
        self.assertEqual(settled["next"], "auth")
        self.sync.push_plugins(force=True)
        idx = self._latest_setting("plugin:index")
        detail = self._latest_setting("plugin:item:demo-conn")
        self.assertIsNotNone(detail)
        self.assertEqual(detail["v"], 80)
        self.assertTrue(any(op["op_run_id"] == op_run_id and op["state"] == "succeeded" and op.get("next") == "auth"
                            for op in idx["active_ops"]))
        # Verify schema normalization: multiline, model format, oneOf, bound_url_field.
        props = detail["config_schema"]["properties"]
        self.assertEqual(set(props), {"endpoint", "mode", "notes", "model"})
        self.assertTrue(props["notes"]["multiline"])
        self.assertEqual(props["model"]["format"], "model")
        self.assertEqual(props["mode"]["oneOf"], [{"const": "fast", "title": "极速"}, {"const": "safe", "title": "稳妥"}])
        self.assertEqual(detail["secrets"][0]["bound_url_field"], "endpoint")
        # Also verify order & x-enum-labels normalization helper directly.
        norm_schema, _ = web_plugins._normalize_config_schema({
            "type": "object",
            "order": ["z_field", "a_field"],
            "properties": {
                "a_field": {"type": "string", "enum": ["x", "y"], "x-enum-labels": {"x": "甲", "y": "乙"}},
                "z_field": {"type": "string"},
            },
        })
        self.assertEqual(list(norm_schema["properties"]), ["z_field", "a_field"])
        self.assertEqual(norm_schema["properties"]["a_field"]["oneOf"], [{"const": "x", "title": "甲"}, {"const": "y", "title": "乙"}])

        # 8. secret_set (write-only, never echoed, <12 no hint, >=12 masked 4-char hint) + 9. secret_clear
        short_secret = "short999"
        ack_short = self._run_plugin_op(action="secret_set", plugin_id="demo-conn", name="api_key", value=short_secret)
        self.assertEqual(ack_short["state"], "done")
        self.assertNotIn("hint", ack_short["data"])
        self.assertNotIn(short_secret, json.dumps(self.web.acks))
        self.assertNotIn(short_secret, json.dumps(self.web.upserts))

        long_secret = "demo-secret-token-1234567890"
        ack_sec = self._run_plugin_op(action="secret_set", plugin_id="demo-conn", name="api_key", value=long_secret)
        self.assertEqual(ack_sec["state"], "done")
        self.assertEqual(ack_sec["data"]["hint"], "7890")
        self.assertNotIn(long_secret, json.dumps(self.web.acks))
        self.assertNotIn(long_secret, json.dumps(self.web.upserts))
        detail = self._latest_setting("plugin:item:demo-conn")
        self.assertTrue(detail["secrets"][0]["set"])
        self.assertEqual(detail["secrets"][0]["hint"], "7890")

        # 10. auth_start -> 11. auth_poll (scanned -> pin) -> 12. auth_submit (PIN -> confirmed) -> 13. auth_logout
        ack_as = self._run_plugin_op(action="auth_start", plugin_id="demo-conn")
        self.assertEqual(ack_as["state"], "done")
        challenge = ack_as["data"]
        self.assertEqual(challenge["kind"], "qr")
        self.assertEqual(challenge["status"], "pending")
        self.assertTrue(challenge["qr"]["rows"])
        self.assertTrue(set("".join(challenge["qr"]["rows"])).issubset({"0", "1"}))
        sid = challenge["session_id"]

        ack_p1 = self._run_plugin_op(action="auth_poll", plugin_id="demo-conn", session_id=sid)
        self.assertEqual(ack_p1["data"]["status"], "scanned")
        ack_p2 = self._run_plugin_op(action="auth_poll", plugin_id="demo-conn", session_id=sid)
        self.assertEqual(ack_p2["data"]["kind"], "fields")
        self.assertEqual(ack_p2["data"]["mode"], "pin")
        self.assertEqual(ack_p2["data"]["status"], "need_verifycode")
        self.assertEqual(ack_p2["data"]["remaining_attempts"], 3)

        ack_sub_ok = self._run_plugin_op(action="auth_submit", plugin_id="demo-conn", session_id=sid, pin="123456")
        self.assertEqual(ack_sub_ok["state"], "done")
        self.assertTrue(ack_sub_ok["data"]["done"])
        self.assertEqual(ack_sub_ok["data"]["status"], "confirmed")
        self.assertEqual(ack_sub_ok["data"]["account"], "测试账号")
        self.assertNotIn("tok-super-secret-value-9999", json.dumps(self.web.acks))
        self.assertNotIn("tok-super-secret-value-9999", json.dumps(self.web.upserts))
        self.assertEqual(self._latest_setting("plugin:item:demo-conn")["auth_tracks"][0]["state"], "signed_in")

        # 14. config_save: schema field_errors, settings.check failure, then valid save with SetConfigClearing
        ack_bad_schema = self._run_plugin_op(
            action="config_save", plugin_id="demo-conn", config={"endpoint": "not-a-uri"}, check=True
        )
        self.assertEqual(ack_bad_schema["state"], "done")
        self.assertFalse(ack_bad_schema["data"]["ok"])
        self.assertIn("endpoint", ack_bad_schema["data"]["field_errors"])

        # Start plugin so settings.check executes against live subprocess.
        self.pm.supervisor.start_plugin("demo-conn")
        ack_bad_probe = self._run_plugin_op(
            action="config_save", plugin_id="demo-conn", config={"endpoint": "https://bad.example.com"}, check=True
        )
        self.assertEqual(ack_bad_probe["state"], "done")
        self.assertFalse(ack_bad_probe["data"]["ok"])
        self.assertIn("无法连通", ack_bad_probe["data"]["check_error"])

        ack_cfg_ok = self._run_plugin_op(
            action="config_save", plugin_id="demo-conn", config={"endpoint": "https://api2.example.com"}, check=True
        )
        self.assertEqual(ack_cfg_ok["state"], "done")
        self.assertTrue(ack_cfg_ok["data"]["ok"])
        self.assertEqual(ack_cfg_ok["data"]["cleared_secrets"], ["api_key"])
        self.assertFalse(self._latest_setting("plugin:item:demo-conn")["secrets"][0]["set"])

        # Re-set secret then clear explicitly via secret_clear.
        self._run_plugin_op(action="secret_set", plugin_id="demo-conn", name="api_key", value=long_secret)
        ack_clear = self._run_plugin_op(action="secret_clear", plugin_id="demo-conn", name="api_key")
        self.assertEqual(ack_clear["state"], "done")
        self.assertFalse(ack_clear["data"]["set"])

        # 15. logs_fetch (since_seq pagination, src filter, secret redaction -> '***')
        self.pm.supervisor.log_ring("demo-conn").set_secrets([long_secret])
        self.pm.supervisor.log_ring("demo-conn").append(f"leaked={long_secret}", source="plugin")
        self.pm.supervisor.log_ring("demo-conn").append("hub watchdog ok", source="host")
        ack_logs_1 = self._run_plugin_op(action="logs_fetch", plugin_id="demo-conn", since_seq=0, limit=50, src="all")
        self.assertEqual(ack_logs_1["state"], "done")
        all_text = "\n".join(line["text"] for line in ack_logs_1["data"]["lines"])
        self.assertNotIn(long_secret, all_text)
        self.assertIn("***", all_text)
        next_seq = ack_logs_1["data"]["next_seq"]
        self.pm.supervisor.log_ring("demo-conn").append("after-cursor-line", source="host")
        ack_logs_2 = self._run_plugin_op(action="logs_fetch", plugin_id="demo-conn", since_seq=next_seq, src="hub", q="cursor")
        self.assertEqual(len(ack_logs_2["data"]["lines"]), 1)
        self.assertEqual(ack_logs_2["data"]["lines"][0]["src"], "hub")

        # 16. inbox_fetch (read-only via subprocess RPC, https URL filtering, redacted snippet, zero sync_state write)
        upserts_before = len(self.web.upserts)
        ack_inbox = self._run_plugin_op(action="inbox_fetch", plugin_id="demo-conn", limit=20)
        self.assertEqual(ack_inbox["state"], "done")
        self.assertTrue(ack_inbox["data"]["readonly"])
        self.assertEqual(len(self.web.upserts), upserts_before)  # Never written to sync_state!
        inbox_items = ack_inbox["data"]["items"]
        self.assertEqual(len(inbox_items), 2)
        self.assertEqual(inbox_items[0]["open_url"], "https://chat.example.com/thread/1")
        self.assertNotIn(long_secret, inbox_items[0]["snippet"])
        self.assertIn("***", inbox_items[0]["snippet"])
        self.assertNotIn("open_url", inbox_items[1])  # javascript: URL stripped.

        # auth_logout
        ack_logout = self._run_plugin_op(action="auth_logout", plugin_id="demo-conn")
        self.assertEqual(ack_logout["state"], "done")
        self.assertEqual(self._latest_setting("plugin:item:demo-conn")["auth_tracks"][0]["state"], "signed_out")

        # 17. toggle (v1 hot off/on) + 18. restart
        ack_off = self._run_plugin_op(action="toggle", plugin_id="demo-conn", enabled=False)
        self.assertEqual(ack_off["state"], "done")
        self.assertFalse(self._latest_setting("plugin:item:demo-conn")["enabled"])
        ack_on = self._run_plugin_op(action="toggle", plugin_id="demo-conn", enabled=True)
        self.assertEqual(ack_on["state"], "done")
        self.assertTrue(self._latest_setting("plugin:item:demo-conn")["enabled"])
        ack_restart = self._run_plugin_op(action="restart", plugin_id="demo-conn")
        self.assertEqual(ack_restart["state"], "done")
        self.assertEqual(ack_restart["data"]["status"], "running")

        # 19. auto_upgrade_set + 20. check_updates + 21. async upgrade + 22. async rollback + uninstall SyncDeleted
        ack_auto = self._run_plugin_op(action="auto_upgrade_set", plugin_id="demo-conn", auto_upgrade=True)
        self.assertEqual(ack_auto["state"], "done")
        self.assertTrue(self._latest_setting("plugin:item:demo-conn")["updates"]["auto_upgrade"])

        # Publish v1.1.0 with an extra host (triggers needs_permission).
        mf_v2 = _make_manifest("demo-conn", "1.1.0", extra_hosts=("cdn.example.com",))
        sha_v2, size_v2 = _build_tarball(self.market_dir / "demo-conn-1.1.0.tar.gz", mf_v2)
        _write_market_index(
            self.official_index,
            plugin_market.OFFICIAL_MARKET_ID,
            "官方测试源",
            "official",
            [{
                "id": "demo-conn",
                "category": "connector",
                "manifest": mf_v2,
                "packages": [{
                    "platforms": ["any"],
                    "url": (self.market_dir / "demo-conn-1.1.0.tar.gz").as_uri(),
                    "sha256": sha_v2,
                    "size_bytes": size_v2,
                }],
            }],
        )
        ack_chk = self._run_plugin_op(action="check_updates", plugin_id="demo-conn")
        self.assertEqual(ack_chk["state"], "done")
        self.assertEqual(ack_chk["data"]["upgradable_count"], 1)

        ack_prev_up = self._run_plugin_op(action="preview", plugin_id="demo-conn")
        self.assertEqual(ack_prev_up["data"]["from_version"], "1.0.0")
        self.assertTrue(ack_prev_up["data"].get("added_permissions"))
        ack_up = self._run_plugin_op(
            action="upgrade",
            plugin_id="demo-conn",
            preview_id=ack_prev_up["data"]["preview_id"],
            permissions_digest=ack_prev_up["data"]["permissions_digest"],
            accept_unofficial_risk=True,
        )
        self.assertEqual(ack_up["state"], "done")
        self.assertEqual(self._wait_op_settled(ack_up["data"]["op_run_id"])["state"], "succeeded")
        self.assertEqual(plugin_store.get_installed(self.paths, "demo-conn")["current_version"], "1.1.0")

        ack_rb = self._run_plugin_op(action="rollback", plugin_id="demo-conn", version="1.0.0")
        self.assertEqual(ack_rb["state"], "done")
        self.assertEqual(self._wait_op_settled(ack_rb["data"]["op_run_id"])["state"], "succeeded")
        rec_after_rb = plugin_store.get_installed(self.paths, "demo-conn")
        self.assertEqual(rec_after_rb["current_version"], "1.0.0")
        self.assertIn("1.1.0", rec_after_rb["skipped_versions"])

        ack_uninst = self._run_plugin_op(action="uninstall", plugin_id="demo-conn", keep_data=False)
        self.assertEqual(ack_uninst["state"], "done")
        self.assertEqual(self._wait_op_settled(ack_uninst["data"]["op_run_id"])["state"], "succeeded")
        self.sync.push_plugins(force=True)
        deleted_keys = [d["key"] for batch in self.web.upserts for d in (batch.get("deleted") or ())]
        self.assertIn("plugin:item:demo-conn", deleted_keys)

    def _publish_demo_conn(self, version: str, extra_hosts: tuple[str, ...] = (), *, official: bool = True) -> None:
        manifest = _make_manifest(
            "demo-conn", version, requires_login=True, extra_hosts=extra_hosts, official_protocol=official,
            risk_notice="" if official else "走非官方协议，可能触发风控",
        )
        if not official:
            # Only the protocol flag flips: the permissions stay as they were, so the update check alone asks nothing.
            manifest["permissions"]["risk_level"] = "low"
        sha, size = _build_tarball(self.market_dir / f"demo-conn-{version}.tar.gz", manifest)
        _write_market_index(
            self.official_index,
            plugin_market.OFFICIAL_MARKET_ID,
            "官方测试源",
            "official",
            [{
                "id": "demo-conn",
                "category": "connector",
                "manifest": manifest,
                "packages": [{
                    "platforms": ["any"],
                    "url": (self.market_dir / f"demo-conn-{version}.tar.gz").as_uri(),
                    "sha256": sha,
                    "size_bytes": size,
                }],
            }],
        )

    def test_new_version_without_new_permissions_installs_itself_and_the_rest_wait(self):
        """没有新增权限的新版本，检查更新时直接在后台装上；要多给权限的只标“有新版本”，等用户点。"""
        self.sync.inbox_once()  # Handshake v80.
        self.assertEqual(self._run_plugin_op(action="market_sync")["state"], "done")
        prev = self._run_plugin_op(action="preview", plugin_id="demo-conn", market_id=plugin_market.OFFICIAL_MARKET_ID)["data"]
        inst = self._run_plugin_op(action="install", plugin_id="demo-conn", preview_id=prev["preview_id"],
                                   permissions_digest=prev["permissions_digest"])
        self.assertEqual(self._wait_op_settled(inst["data"]["op_run_id"])["state"], "succeeded")

        self._publish_demo_conn("1.0.1")
        self.assertEqual(self._run_plugin_op(action="check_updates", plugin_id="demo-conn")["state"], "done")
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if plugin_store.get_installed(self.paths, "demo-conn")["current_version"] == "1.0.1":
                break
            time.sleep(0.05)
        self.assertEqual(plugin_store.get_installed(self.paths, "demo-conn")["current_version"], "1.0.1")
        for _ in range(160):
            if not self.sync.ops.web_plugins._running_heavy:
                break
            time.sleep(0.05)

        self._publish_demo_conn("1.1.0", extra_hosts=("cdn.example.com",))
        with mock.patch.object(self.sync.ops.web_plugins, "_act_install_or_upgrade", wraps=self.sync.ops.web_plugins._act_install_or_upgrade) as started:
            self.assertEqual(self._run_plugin_op(action="check_updates", plugin_id="demo-conn")["state"], "done")
        started.assert_not_called()
        self.assertEqual(plugin_store.get_installed(self.paths, "demo-conn")["current_version"], "1.0.1")
        self.assertEqual(
            plugin_market.check_available_updates(self.paths)["demo-conn"]["upgrade_state"], "needs_permission")

    def test_background_upgrade_leaves_a_switch_to_unofficial_protocol_for_the_owner(self):
        """装的时候是官方协议、新版改成非官方协议的，用户没确认过这层风险：后台不替他确认，等他自己点。"""
        self.sync.inbox_once()  # Handshake v80.
        self.assertEqual(self._run_plugin_op(action="market_sync")["state"], "done")
        prev = self._run_plugin_op(action="preview", plugin_id="demo-conn", market_id=plugin_market.OFFICIAL_MARKET_ID)["data"]
        inst = self._run_plugin_op(action="install", plugin_id="demo-conn", preview_id=prev["preview_id"],
                                   permissions_digest=prev["permissions_digest"])
        self.assertEqual(self._wait_op_settled(inst["data"]["op_run_id"])["state"], "succeeded")
        self.assertTrue(plugin_store.get_installed(self.paths, "demo-conn")["official_protocol"])

        self._publish_demo_conn("1.0.1", official=False)
        web_plugins = self.sync.ops.web_plugins
        with mock.patch.object(web_plugins, "_act_install_or_upgrade", wraps=web_plugins._act_install_or_upgrade) as started:
            self.assertEqual(self._run_plugin_op(action="check_updates", plugin_id="demo-conn")["state"], "done")
        started.assert_not_called()
        self.assertEqual(plugin_store.get_installed(self.paths, "demo-conn")["current_version"], "1.0.0")
        self.assertEqual(list(self.paths.staging_dir.glob("preview-*")), [])

    def test_extension_off_the_list_still_answers_inbox_and_a_toggle_restarts_after_ack(self):
        class DemoFeature:
            plugin_id = "demo-ext"

            def plugin_sync_state(self, pid: str):
                if pid == "demo_hook":
                    return {
                        "has_inbox": True,
                        "channel_notice": "双轨连接正常",
                        "auth_tracks": [{
                            "track_id": "official_ro",
                            "label": "官方只读",
                            "state": "signed_in",
                            "account": "测试用户",
                            "can_login": True,
                            "can_logout": True,
                        }],
                    }
                return None

            def plugin_inbox_fetch(self, pid: str, limit: int):
                return [{
                    "id": "ext-1",
                    "chat_name": "扩展收件箱",
                    "sender": "系统",
                    "snippet": "来自扩展钩子的只读消息",
                    "at": 1700000100,
                    "open_url": "https://docs.example.com/1",
                }][:limit]

        self.env.features = (DemoFeature(),)
        fake_hook_entry = {
            "id": "demo_hook",
            "name": "demo_hook",
            "summary": "内置扩展",
            "version": "bundled",
            "previous_version": "",
            "source": "builtin",
            "origin": "release_bundled",
            "market_id": "",
            "runtime_kind": "core_hook",
            "activation": "on_startup",
            "capabilities": ["core_hook"],
            "core_hook_details": {"hooks": ["turn"], "path": "/secret/local/abs/path/demo_hook"},
            "enabled": True,
            "requires_restart": True,
            "status": "running",
            "status_note": "",
            "auth_state": "none",
            "auth_account": "",
            "official_protocol": True,
            "unofficial": False,
            "risk_notice": "",
            "upgradable_to": "",
            "upgrade_state": "",
            "attention": False,
            "has_inbox": False,
            "capabilities_ui": {"can_toggle": True, "can_upgrade": False, "can_rollback": False, "can_uninstall": False, "disabled_reasons": {}},
        }

        self.sync.inbox_once()
        with mock.patch("covey.core.plugin_catalog.project_core_hooks", return_value=[fake_hook_entry]):
            self.sync.push_plugins(force=True)
            # An extension is no longer on the page's plugin list (it lives in its team's market as a plugin) ...
            self.assertIsNone(self._latest_setting("plugin:item:demo_hook"))
            self.assertNotIn("/secret/local/abs/path", json.dumps(self.web.upserts))

            # ... but what a page still sends for one is handled as before: its inbox, a stale toggle.
            ack_inbox = self._run_plugin_op(action="inbox_fetch", plugin_id="demo_hook", limit=10)
            self.assertEqual(ack_inbox["state"], "done")
            self.assertEqual(ack_inbox["data"]["items"][0]["id"], "ext-1")

            # core_hook toggle schedules delayed graceful restart ONLY AFTER /sync/ack completes.
            events: list[str] = []
            orig_ack = self.sync.ack

            def tracked_ack(*args, **kwargs):
                res = orig_ack(*args, **kwargs)
                events.append("acked")
                return res

            def fake_restart(state_dir, log):
                events.append("restarted")

            with mock.patch("covey.app.launch.home_switch.manifest_of", return_value={"desired_state": "running"}), \
                    mock.patch("covey.service.plugins.turn", return_value={"ok": True, "message": "ok"}), \
                    mock.patch.object(self.sync, "ack", side_effect=tracked_ack), \
                    mock.patch.object(web_plugins, "_schedule_core_hook_restart", side_effect=fake_restart):
                ack_tog = self._run_plugin_op(action="toggle", plugin_id="demo_hook", enabled=False)
                self.assertEqual(ack_tog["state"], "done")
                deadline = time.monotonic() + 2.0
                while len(events) < 2 and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(events, ["acked", "restarted"])

    def test_snapshot_size_budgets_and_guardrail_rejections(self):
        # Oversized plugin:index trims cleanly <= 32 KiB.
        huge_index = {
            "v": 80,
            "attention_count": 0,
            "global_auto_upgrade": True,
            "items": [
                {
                    "id": f"p-{i}",
                    "name": f"Plugin {i}",
                    "summary": "说明" * 40,
                    "version": "1.0.0",
                    "source": "official",
                    "capabilities": ["connector"],
                    "enabled": True,
                    "status": "running",
                    "status_note": "长状态" * 40,
                    "auth_state": "none",
                    "attention": False,
                    "updated_at": 1700000000,
                }
                for i in range(180)
            ],
            "markets": [],
            "active_ops": [],
            "rev": "0" * 16,
        }
        trimmed_index = web_plugins._enforce_index_budget(huge_index)
        self.assertLessEqual(web_plugins._json_bytes(trimmed_index), web_plugins.INDEX_MAX_BYTES)

        # Oversized plugin:item:<id> trims cleanly <= 64 KiB.
        huge_detail = {
            "v": 80,
            "id": "big-plug",
            "enabled": True,
            "can_toggle": True,
            "status": "error",
            "error": "E" * 5000,
            "config_values": {f"k{i}": "V" * 1500 for i in range(60)},
            "secrets": [],
            "meta": {"version": "1.0.0", "publisher": "X", "source": "official", "runtime_kind": "process",
                     "capabilities": ["connector"], "permissions": []},
            "updates": {"can_update": False, "auto_upgrade": False, "can_rollback": False},
            "danger": {"can_uninstall": True, "has_data_dir": False},
            "rev": "1" * 16,
        }
        trimmed_detail = web_plugins._enforce_detail_budget(huge_detail)
        self.assertLessEqual(web_plugins._json_bytes(trimmed_detail), web_plugins.ITEM_MAX_BYTES)

        # Guardrails: forbid topic_key/project_key, non-owner, path traversal preview_id.
        self.sync.inbox_once()
        ack_topic = self._run_plugin_op(topic="a" * 32, action="catalog_fetch")
        self.assertEqual(ack_topic["state"], "failed")
        ack_trav = self._run_plugin_op(
            action="install", plugin_id="demo-conn", preview_id="../escape", permissions_digest="12345678"
        )
        self.assertEqual(ack_trav["state"], "failed")
        with mock.patch.object(self.runtime.access, "is_owner", return_value=False):
            ack_non_owner = self._run_plugin_op(action="catalog_fetch")
            self.assertEqual(ack_non_owner["state"], "failed")

    def _publish_plugin_pkg(
        self,
        plugin_id: str,
        version: str,
        *,
        requires_login: bool = False,
        script_body: str = FAKE_WEB_PLUGIN_SCRIPT,
    ) -> None:
        manifest = _make_manifest(plugin_id, version, requires_login=requires_login)
        tar_path = self.market_dir / f"{plugin_id}-{version}.tar.gz"
        sha, size = _build_tarball(tar_path, manifest, script_body=script_body)
        _write_market_index(
            self.official_index,
            plugin_market.OFFICIAL_MARKET_ID,
            "官方测试源",
            "official",
            [{
                "id": plugin_id,
                "category": "connector",
                "manifest": manifest,
                "packages": [{
                    "platforms": ["any"],
                    "url": tar_path.as_uri(),
                    "sha256": sha,
                    "size_bytes": size,
                }],
            }],
        )
        plugin_market.refresh_all_markets(self.paths, market_id=plugin_market.OFFICIAL_MARKET_ID, include_official=False)

    def test_heavy_op_releases_lock_and_lifecycle_before_terminal_state_on_all_transitions(self):
        """Heavy ops release their exclusivity lock and finish lifecycle hooks before ops.json becomes terminal."""
        wp = self.sync.ops.web_plugins
        pid = "race-plug"
        self._publish_plugin_pkg(pid, "1.0.0", requires_login=False)

        lifecycle_events: list[tuple[str, str]] = []
        self.pm.add_lifecycle_listener(lambda ev, p: lifecycle_events.append((ev, p)))

        orig_finish = plugin_ops.finish_op
        finish_snapshots: dict[str, dict] = {}
        active_gate: list[tuple[threading.Event, threading.Event] | None] = [None]
        lock = threading.Lock()

        def arm_next_pause() -> tuple[threading.Event, threading.Event]:
            reached = threading.Event()
            release = threading.Event()
            self.addCleanup(release.set)
            with lock:
                active_gate[0] = (reached, release)
            return reached, release

        def intercepted_finish(paths, op_run_id, final_state, **kwargs):
            with wp._lock:
                heavy_held = pid in wp._running_heavy
            with self.pm.supervisor._lock:
                reconcile_held = pid in self.pm.supervisor._in_progress_ops
            finish_snapshots[op_run_id] = {
                "state": final_state,
                "heavy_held": heavy_held,
                "reconcile_held": reconcile_held,
                "lifecycle": list(lifecycle_events),
            }
            res = orig_finish(paths, op_run_id, final_state, **kwargs)
            with lock:
                gate = active_gate[0]
                active_gate[0] = None
            if gate is not None:
                gate[0].set()
                gate[1].wait(5.0)
            return res

        # Also hold a barrier inside commit_install for the upgrade op so we can verify token ownership:
        # releasing the paused install worker's finally block must not drop the upgrade worker's lock.
        orig_commit = self.pm.commit_install
        upgrade_entered = threading.Event()
        upgrade_continue = threading.Event()
        self.addCleanup(upgrade_continue.set)
        hold_next_commit = [False]

        def wrapped_commit(*args, **kwargs):
            if hold_next_commit[0]:
                hold_next_commit[0] = False
                upgrade_entered.set()
                upgrade_continue.wait(5.0)
            return orig_commit(*args, **kwargs)

        with mock.patch.object(plugin_ops, "finish_op", side_effect=intercepted_finish), \
                mock.patch.object(self.pm, "commit_install", side_effect=wrapped_commit):
            # 1) install v1.0.0 -> pause right after finish_op, immediately fire upgrade v1.1.0.
            _, prev_inst, _ = wp.execute({"action": "preview", "plugin_id": pid, "market_id": plugin_market.OFFICIAL_MARKET_ID})
            inst_reached, inst_release = arm_next_pause()
            _, inst_res, _ = wp.execute({
                "action": "install",
                "plugin_id": pid,
                "preview_id": prev_inst["preview_id"],
                "permissions_digest": prev_inst["permissions_digest"],
            })
            inst_op = inst_res["op_run_id"]
            self.assertTrue(inst_reached.wait(8.0))
            self.assertEqual(plugin_ops.get_op(self.paths, inst_op)["state"], "succeeded")

            self._publish_plugin_pkg(pid, "1.1.0", requires_login=False)
            _, prev_up, _ = wp.execute({"action": "preview", "plugin_id": pid})
            hold_next_commit[0] = True
            up_reached, up_release = arm_next_pause()
            _, up_res, _ = wp.execute({
                "action": "upgrade",
                "plugin_id": pid,
                "preview_id": prev_up["preview_id"],
                "permissions_digest": prev_up["permissions_digest"],
            })
            up_op = up_res["op_run_id"]
            self.assertTrue(upgrade_entered.wait(5.0))

            # Release the old install worker while upgrade is active; its finally block must NOT clobber upgrade's lock.
            inst_release.set()
            time.sleep(0.05)
            with wp._lock:
                self.assertIn(pid, wp._running_heavy)
            with self.assertRaisesRegex(ValueError, "已有安装或卸载操作正在进行"):
                wp.execute({"action": "uninstall", "plugin_id": pid, "keep_data": False})

            # 2) Let upgrade finish -> pause right after finish_op, immediately fire rollback -> v1.0.0.
            upgrade_continue.set()
            self.assertTrue(up_reached.wait(8.0))
            self.assertEqual(plugin_ops.get_op(self.paths, up_op)["state"], "succeeded")

            rb_reached, rb_release = arm_next_pause()
            _, rb_res, _ = wp.execute({"action": "rollback", "plugin_id": pid, "version": "1.0.0"})
            rb_op = rb_res["op_run_id"]
            up_release.set()
            self.assertTrue(rb_reached.wait(8.0))
            self.assertEqual(plugin_ops.get_op(self.paths, rb_op)["state"], "succeeded")

            # 3) While rollback worker is paused right after finish_op, immediately fire uninstall.
            un_reached, un_release = arm_next_pause()
            _, un_res, _ = wp.execute({"action": "uninstall", "plugin_id": pid, "keep_data": False})
            un_op = un_res["op_run_id"]
            rb_release.set()
            self.assertTrue(un_reached.wait(8.0))
            self.assertEqual(plugin_ops.get_op(self.paths, un_op)["state"], "succeeded")

            # 4) While uninstall worker is paused right after finish_op, immediately fire reinstall (requires_login=True
            #    so we also exercise the not-should-start branch in commit_install).
            self._publish_plugin_pkg(pid, "1.0.0", requires_login=True)
            _, prev_re, _ = wp.execute({"action": "preview", "plugin_id": pid, "market_id": plugin_market.OFFICIAL_MARKET_ID})
            _, re_res, _ = wp.execute({
                "action": "install",
                "plugin_id": pid,
                "preview_id": prev_re["preview_id"],
                "permissions_digest": prev_re["permissions_digest"],
            })
            re_op = re_res["op_run_id"]
            un_release.set()
            self.assertEqual(self._wait_op_settled(re_op)["state"], "succeeded")
            wp.wait_workers(5.0)

        for op_id, expected_event in (
            (inst_op, ("enabled", pid)),
            (up_op, ("enabled", pid)),
            (rb_op, ("rolled_back", pid)),
            (un_op, ("uninstalled", pid)),
            (re_op, ("enabled", pid)),
        ):
            snap = finish_snapshots[op_id]
            self.assertEqual(snap["state"], "succeeded", op_id)
            self.assertFalse(snap["heavy_held"], f"heavy lock still held when finish_op ran for {op_id}")
            self.assertFalse(snap["reconcile_held"], f"suspend_reconcile still held when finish_op ran for {op_id}")
            self.assertIn(expected_event, snap["lifecycle"], f"lifecycle event missing before finish_op for {op_id}")

    def test_failed_heavy_ops_release_lock_before_marking_failed_for_immediate_retry(self):
        """Failed heavy ops (in manager and in worker fallback except) release the lock before ops.json becomes failed."""
        wp = self.sync.ops.web_plugins
        pid = "fail-race-plug"
        self._publish_plugin_pkg(pid, "1.0.0", requires_login=False)

        orig_finish = plugin_ops.finish_op
        finish_snapshots: dict[str, dict] = {}
        pause_all_failed = threading.Event()
        release_failed = threading.Event()
        failed_reached = threading.Event()
        self.addCleanup(release_failed.set)

        def intercepted_finish(paths, op_run_id, final_state, **kwargs):
            with wp._lock:
                heavy_held = pid in wp._running_heavy
            with self.pm.supervisor._lock:
                reconcile_held = pid in self.pm.supervisor._in_progress_ops
            finish_snapshots[op_run_id] = {
                "state": final_state,
                "heavy_held": heavy_held,
                "reconcile_held": reconcile_held,
            }
            res = orig_finish(paths, op_run_id, final_state, **kwargs)
            if final_state == "failed" and pause_all_failed.is_set():
                failed_reached.set()
                release_failed.wait(5.0)
            return res

        with mock.patch.object(plugin_ops, "finish_op", side_effect=intercepted_finish):
            # Path A: plugin_market.commit_install fails inside PluginManager -> immediate retry install must not hit lock.
            _, prev1, _ = wp.execute({"action": "preview", "plugin_id": pid, "market_id": plugin_market.OFFICIAL_MARKET_ID})
            pause_all_failed.set()
            with mock.patch.object(plugin_market, "commit_install", side_effect=RuntimeError("simulated commit error")):
                _, fail_inst, _ = wp.execute({
                    "action": "install",
                    "plugin_id": pid,
                    "preview_id": prev1["preview_id"],
                    "permissions_digest": prev1["permissions_digest"],
                })
                self.assertTrue(failed_reached.wait(8.0))
            self.assertEqual(plugin_ops.get_op(self.paths, fail_inst["op_run_id"])["state"], "failed")
            self.assertFalse(finish_snapshots[fail_inst["op_run_id"]]["heavy_held"])
            self.assertFalse(finish_snapshots[fail_inst["op_run_id"]]["reconcile_held"])

            # Immediately install while failed worker is still paused after finish_op.
            _, prev2, _ = wp.execute({"action": "preview", "plugin_id": pid, "market_id": plugin_market.OFFICIAL_MARKET_ID})
            _, ok_inst, _ = wp.execute({
                "action": "install",
                "plugin_id": pid,
                "preview_id": prev2["preview_id"],
                "permissions_digest": prev2["permissions_digest"],
            })
            release_failed.set()
            self.assertEqual(self._wait_op_settled(ok_inst["op_run_id"])["state"], "succeeded")
            wp.wait_workers(5.0)

            # Path B: upgrade crashes on startup -> auto-rollback marks op failed -> immediate uninstall must not hit lock.
            crashing_script = "import sys\nsys.exit(2)\n"
            self._publish_plugin_pkg(pid, "1.1.0", requires_login=False, script_body=crashing_script)
            _, prev_bad_up, _ = wp.execute({"action": "preview", "plugin_id": pid})
            failed_reached.clear()
            release_failed.clear()
            _, bad_up, _ = wp.execute({
                "action": "upgrade",
                "plugin_id": pid,
                "preview_id": prev_bad_up["preview_id"],
                "permissions_digest": prev_bad_up["permissions_digest"],
            })
            self.assertTrue(failed_reached.wait(8.0))
            bad_rec = plugin_ops.get_op(self.paths, bad_up["op_run_id"])
            self.assertEqual(bad_rec["state"], "failed")
            self.assertIn("已自动回滚", bad_rec["error"])
            self.assertFalse(finish_snapshots[bad_up["op_run_id"]]["heavy_held"])
            self.assertFalse(finish_snapshots[bad_up["op_run_id"]]["reconcile_held"])

            # While auto-rollback upgrade worker is STILL paused after finish_op, immediately start upgrade to v1.2.0.
            self._publish_plugin_pkg(pid, "1.2.0", requires_login=False)
            _, prev_good_up, _ = wp.execute({"action": "preview", "plugin_id": pid})
            pause_all_failed.clear()
            _, good_up, _ = wp.execute({
                "action": "upgrade",
                "plugin_id": pid,
                "preview_id": prev_good_up["preview_id"],
                "permissions_digest": prev_good_up["permissions_digest"],
            })
            release_failed.set()
            self.assertEqual(self._wait_op_settled(good_up["op_run_id"])["state"], "succeeded")
            wp.wait_workers(5.0)

            pause_all_failed.set()
            failed_reached.clear()
            release_failed.clear()
            with mock.patch.object(self.pm, "rollback_plugin", side_effect=RuntimeError("unexpected rollback crash")):
                _, bad_rb, _ = wp.execute({"action": "rollback", "plugin_id": pid, "version": "1.0.0"})
                self.assertTrue(failed_reached.wait(8.0))
            self.assertEqual(plugin_ops.get_op(self.paths, bad_rb["op_run_id"])["state"], "failed")
            self.assertFalse(finish_snapshots[bad_rb["op_run_id"]]["heavy_held"])

            # Immediately fire uninstall while failed rollback worker is still paused after finish_op,
            # and also test uninstall fallback except -> immediate retry uninstall.
            release_failed_rb = release_failed
            failed_reached_un = threading.Event()
            release_failed_un = threading.Event()
            self.addCleanup(release_failed_un.set)
            # Swap to a dedicated gate for uninstall fallback failure while keeping rollback worker paused.
            orig_intercept = intercepted_finish

            def intercepted_un_finish(paths, op_run_id, final_state, **kwargs):
                if op_run_id == bad_rb["op_run_id"]:
                    return orig_intercept(paths, op_run_id, final_state, **kwargs)
                with wp._lock:
                    heavy_held = pid in wp._running_heavy
                finish_snapshots[op_run_id] = {"state": final_state, "heavy_held": heavy_held, "reconcile_held": False}
                res = orig_finish(paths, op_run_id, final_state, **kwargs)
                if final_state == "failed":
                    failed_reached_un.set()
                    release_failed_un.wait(5.0)
                return res

            with mock.patch.object(plugin_ops, "finish_op", side_effect=intercepted_un_finish):
                with mock.patch.object(self.pm, "uninstall_plugin", side_effect=RuntimeError("unexpected uninstall crash")):
                    _, bad_un, _ = wp.execute({"action": "uninstall", "plugin_id": pid, "keep_data": False})
                    self.assertTrue(failed_reached_un.wait(8.0))
                self.assertEqual(plugin_ops.get_op(self.paths, bad_un["op_run_id"])["state"], "failed")
                self.assertFalse(finish_snapshots[bad_un["op_run_id"]]["heavy_held"])

                # While BOTH failed rollback and failed uninstall workers are still paused after finish_op, retry uninstall!
                _, ok_un, _ = wp.execute({"action": "uninstall", "plugin_id": pid, "keep_data": False})
                release_failed_rb.set()
                release_failed_un.set()
                self.assertEqual(self._wait_op_settled(ok_un["op_run_id"])["state"], "succeeded")
                wp.wait_workers(5.0)


FAKE_CARD_SECRET = "fake-card-secret-0001"


def _nested(kind: str, levels: int, leaf: dict) -> dict:
    """``leaf`` inside ``levels`` wrappers of ``kind`` (a container, a panel or a one-column set)."""
    block = leaf
    for _ in range(levels):
        if kind == "columns":
            block = {"type": "columns", "columns": [{"blocks": [block]}]}
        else:
            block = {"type": kind, "title": "层", "blocks": [block]}
    return block


def _leaf_of(block: dict) -> dict:
    while block["type"] in ("container", "panel", "columns"):
        block = block["columns"][0]["blocks"][0] if block["type"] == "columns" else block["blocks"][0]
    return block


class CardLayoutV96Test(unittest.TestCase):
    """The optional layout fields of a structured card (docs/web.md 数据约定 v96): kept as the page draws them, dropped when out
    of range or unsafe, six levels of nesting kept whole, and a card that says none of them comes out as it did before."""

    def setUp(self):
        self.redactor = plugin_logs.PluginLogRing("chat-im")
        self.redactor.set_secrets([FAKE_CARD_SECRET])

    def norm(self, raw: dict) -> dict | None:
        return web_plugins._normalize_im_card(raw, self.redactor)

    def test_the_contract_is_96_or_newer(self):
        from covey.core import web_sync

        self.assertGreaterEqual(web_sync.CONTRACT_VERSION, 96)
        self.assertEqual(web_plugins.IM_CARD_MAX_DEPTH, 6)

    def test_every_layout_field_in_range_is_kept_as_the_page_draws_it(self):
        card = self.norm({
            "header": {"title": "服务告警", "tone": "red"},
            "density": "Compact",
            "header_url": "https://example.com/alarm/1",
            "blocks": [
                {"type": "markdown", "content": "正文", "size": "SM"},
                {"type": "rich", "size": "xs", "blocks": [{"type": "paragraph", "spans": [
                    {"type": "tag", "text": "T2115", "tone": "blue", "solid": True},
                    {"type": "tag", "text": "空心", "tone": "green", "solid": False}]}]},
                {"type": "image", "resource_key": "img_avatar", "width": 28, "height": 28.4, "fit": "cover", "radius": "full",
                 "compact": True, "preview": False, "natural_width": 640, "natural_height": "480px"},
                {"type": "image", "resource_key": "img_round", "radius": 0, "fit": "contain"},
                {"type": "panel", "title": "你问", "borderless": True, "icon_position": "inline", "title_size": "xs",
                 "title_tone": "grey", "blocks": [{"type": "markdown", "content": "问题"}]},
                {"type": "container", "border": False, "solid": True, "padding": "tight", "radius": 24, "width": "auto",
                 "height": 28, "url": "https://example.com/topic/T2123", "tone": "blue",
                 "blocks": [{"type": "markdown", "content": "T2123"}]},
                {"type": "columns", "gap": "tight", "wrap": "never", "tone": "blue", "columns": [
                    {"width": "28px", "padding": "none", "valign": "center", "blocks": [{"type": "image", "resource_key": "img_a"}]},
                    {"width": 7.6, "align": "right", "blocks": [{"type": "markdown", "content": "窄"}]},
                    {"width": "auto", "padding": "normal", "blocks": [{"type": "markdown", "content": "名字"}]},
                    {"width": "weighted", "weight": 2, "blocks": [{"type": "markdown", "content": "旧写法"}]},
                ]},
                {"type": "divider", "spacing": "tight"},
                {"type": "actions", "items": [
                    {"label": "查看", "style": "primary_text", "size": "sm", "width": "fill"},
                    {"label": "忽略", "style": "danger_text", "size": "xs", "width": "auto"},
                    {"label": "选择处理人", "kind": "select", "placeholder": "请选择"},
                    {"label": "补充说明", "kind": "input", "placeholder": f"别写 {FAKE_CARD_SECRET}", "multiline": True},
                ]},
            ],
        })
        self.assertEqual(card["density"], "compact")
        self.assertEqual(card["header_url"], "https://example.com/alarm/1")
        md, rich, avatar, round_img, panel, box, cols, divider, actions = card["blocks"]
        self.assertEqual(md, {"type": "markdown", "content": "正文", "size": "sm"})
        self.assertEqual(rich["size"], "xs")
        self.assertEqual(rich["blocks"][0]["spans"], [{"type": "tag", "text": "T2115", "tone": "blue", "solid": True},
                                                      {"type": "tag", "text": "空心", "tone": "green"}])
        self.assertEqual(avatar, {"type": "image", "resource_key": "img_avatar", "width": 28, "height": 28, "fit": "cover",
                                  "radius": "full", "compact": True, "preview": False, "natural_width": 640,
                                  "natural_height": 480})
        self.assertEqual((round_img["radius"], round_img["fit"]), (0, "contain"))
        self.assertEqual({k: panel[k] for k in ("borderless", "icon_position", "title_size", "title_tone")},
                         {"borderless": True, "icon_position": "inline", "title_size": "xs", "title_tone": "grey"})
        self.assertEqual({k: v for k, v in box.items() if k != "blocks"},
                         {"type": "container", "tone": "blue", "border": False, "solid": True, "padding": "tight", "radius": 24,
                          "width": "auto", "height": 28, "url": "https://example.com/topic/T2123"})
        self.assertEqual((cols["gap"], cols["wrap"], cols["tone"]), ("tight", "never", "blue"))
        first, second, third, fourth = cols["columns"]
        self.assertEqual((first["width"], first["padding"], first["valign"]), (28, "none", "center"))
        self.assertEqual((second["width"], second["align"]), (8, "right"), "7.6 px rounds to 8, the narrowest column")
        self.assertEqual((third["width"], third["padding"]), ("auto", "normal"))
        self.assertEqual((fourth["width"], fourth["weight"]), ("weighted", 2))
        self.assertEqual(divider, {"type": "divider", "spacing": "tight"})
        self.assertEqual(actions["items"], [
            {"label": "查看", "style": "primary_text", "size": "sm", "width": "fill"},
            {"label": "忽略", "style": "danger_text", "size": "xs", "width": "auto"},
            {"label": "选择处理人", "kind": "select", "placeholder": "请选择"},
            {"label": "补充说明", "kind": "input", "placeholder": "别写 ***", "multiline": True},
        ])

    def test_values_out_of_range_or_of_the_wrong_kind_are_dropped(self):
        card = self.norm({
            "header": {"title": "卡"},
            "density": "dense",
            "blocks": [
                {"type": "markdown", "content": "a", "size": "xl"},
                {"type": "image", "resource_key": "img_1", "width": 11, "height": 601, "fit": "stretch", "radius": 33,
                 "compact": "yes", "preview": 0, "natural_width": 0, "natural_height": -5},
                {"type": "image", "resource_key": "img_2", "width": True, "height": float("nan"), "radius": "half",
                 "natural_width": float("inf"), "natural_height": 10 ** 30},
                {"type": "panel", "title": "p", "borderless": 1, "icon_position": "top", "title_size": "huge",
                 "title_tone": "rainbow", "blocks": [{"type": "markdown", "content": "b"}]},
                {"type": "container", "border": "false", "padding": "loose", "radius": 25, "width": "half", "height": 15,
                 "blocks": [{"type": "markdown", "content": "c"}]},
                {"type": "container", "height": 121, "radius": -1, "blocks": [{"type": "markdown", "content": "d"}]},
                {"type": "columns", "gap": "wide", "wrap": "always", "tone": "plaid", "columns": [
                    {"width": 7.4, "padding": "big", "blocks": [{"type": "markdown", "content": "e"}]},
                    {"width": 601, "blocks": [{"type": "markdown", "content": "f"}]},
                    {"width": "7px", "blocks": [{"type": "markdown", "content": "g"}]},
                    {"width": "28 pt", "blocks": [{"type": "markdown", "content": "h"}]},
                    {"width": "fill", "blocks": [{"type": "markdown", "content": "i"}]},
                ]},
                {"type": "divider", "spacing": "loose"},
                {"type": "actions", "items": [{"label": "x", "style": "ghost", "size": "lg", "width": "half",
                                               "multiline": "true", "placeholder": "   "}]},
            ],
        })
        self.assertNotIn("density", card)
        layout_keys = {"size", "width", "height", "fit", "radius", "compact", "preview", "natural_width", "natural_height",
                       "borderless", "icon_position", "title_size", "title_tone", "border", "solid", "padding", "url", "gap",
                       "wrap", "spacing", "style", "multiline", "placeholder"}

        def said(node: dict) -> set:
            return set(node) & layout_keys

        md, img1, img2, panel, box1, box2, cols, divider, actions = card["blocks"]
        for block in (md, img1, img2, panel, box1, box2, divider):
            self.assertEqual(said(block), set(), block)
        self.assertEqual(set(cols) & {"gap", "wrap", "tone"}, set())
        for col in cols["columns"]:
            self.assertEqual(said(col), set(), col)
        self.assertEqual(actions["items"], [{"label": "x"}])

    def test_unsafe_links_are_dropped_and_a_header_link_needs_a_header(self):
        for bad in ("javascript:alert(1)", "data:text/html,hi", "ftp://example.com/x", "https://exa mple.com", "//example.com",
                    "https://example.com/a\nb", 42):
            card = self.norm({"header": {"title": "卡"}, "header_url": bad, "blocks": [
                {"type": "container", "url": bad, "blocks": [{"type": "markdown", "content": "a"}]}]})
            self.assertNotIn("header_url", card, bad)
            self.assertNotIn("url", card["blocks"][0], bad)
        card = self.norm({"header_url": "https://example.com/a", "blocks": [{"type": "markdown", "content": "没有卡头"}]})
        self.assertNotIn("header_url", card, "nothing to put the header's link on")
        card = self.norm({"header": {"title": "卡", "open_url": "https://example.com/old"}, "header_url": "mailto:a@example.com",
                          "blocks": []})
        self.assertEqual((card["header"]["open_url"], card["header_url"]), ("https://example.com/old", "mailto:a@example.com"))

    def test_five_and_six_levels_of_nesting_are_kept_whole_and_the_seventh_is_cut(self):
        leaf = {"type": "markdown", "content": "最里面"}
        for kind in ("container", "panel", "columns"):
            for levels in (5, 6):
                card = self.norm({"blocks": [_nested(kind, levels, leaf)]})
                self.assertNotIn("truncated", card, (kind, levels))
                self.assertEqual(_leaf_of(card["blocks"][0]), leaf, (kind, levels))
            card = self.norm({"header": {"title": "卡"}, "blocks": [_nested(kind, 7, leaf)]})
            self.assertIs(card["truncated"], True, kind)
            self.assertNotIn("最里面", json.dumps(card, ensure_ascii=False), kind)
        # Six levels of mixed wrappers, a platform's notice card: a column set in a panel in a container, twice.
        mixed = leaf
        for kind in ("columns", "panel", "container", "columns", "panel", "container"):
            mixed = _nested(kind, 1, mixed)
        card = self.norm({"blocks": [mixed]})
        self.assertNotIn("truncated", card)
        self.assertEqual(_leaf_of(card["blocks"][0]), leaf)
        # A row of buttons six levels down is still a row of buttons, kept last.
        bar = _nested("container", 6, {"type": "actions", "items": [{"label": "批准"}]})
        card = self.norm({"blocks": [{"type": "markdown", "content": "正文"}, bar]})
        self.assertEqual(_leaf_of(card["blocks"][-1]), {"type": "actions", "items": [{"label": "批准"}]})

    def test_a_card_without_any_v96_field_comes_out_as_before(self):
        old = {
            "header": {"title": "审批", "subtitle": "张三提交", "tone": "orange", "tags": [{"text": "待审", "tone": "red"}],
                       "open_url": "https://example.com/approve"},
            "blocks": [
                {"type": "markdown", "content": "**请假** 2 天"},
                {"type": "rich", "blocks": [{"type": "paragraph", "spans": [{"type": "tag", "text": "P0", "tone": "orange"}]}]},
                {"type": "note", "content": "备注"},
                {"type": "divider"},
                {"type": "tags", "items": [{"text": "人事"}]},
                {"type": "fields", "items": [{"markdown": "**天数** 2", "short": True}]},
                {"type": "columns", "columns": [
                    {"width": 120, "weight": 2, "align": "center", "valign": "bottom", "tone": "grey",
                     "blocks": [{"type": "image", "resource_key": "img_1", "alt": "图", "aspect_ratio": 1.5}]},
                    {"width": "auto", "blocks": [{"type": "file", "name": "a.pdf", "size_bytes": 10}]}]},
                {"type": "panel", "title": "详情", "expanded": True, "blocks": [
                    {"type": "table", "table": {"columns": ["项", "值"], "rows": [["a", "1"]], "page_size": 5}}]},
                {"type": "container", "tone": "blue", "blocks": [{"type": "unsupported", "label": "投票"}]},
                {"type": "actions", "items": [{"label": "同意", "kind": "button", "style": "primary",
                                               "url": "https://example.com/ok", "disabled": True}]},
            ],
        }
        self.assertEqual(self.norm(old), {
            "header": {"title": "审批", "subtitle": "张三提交", "tone": "orange", "tags": [{"text": "待审", "tone": "red"}],
                       "open_url": "https://example.com/approve"},
            "blocks": [
                {"type": "markdown", "content": "**请假** 2 天"},
                {"type": "rich", "blocks": [{"type": "paragraph", "spans": [{"type": "tag", "text": "P0", "tone": "orange"}]}]},
                {"type": "note", "content": "备注"},
                {"type": "divider"},
                {"type": "tags", "items": [{"text": "人事"}]},
                {"type": "fields", "items": [{"markdown": "**天数** 2", "short": True}]},
                {"type": "columns", "columns": [
                    {"blocks": [{"type": "image", "resource_key": "img_1", "alt": "图", "aspect_ratio": 1.5}], "weight": 2,
                     "width": 120, "align": "center", "valign": "bottom", "tone": "grey"},
                    {"blocks": [{"type": "file", "name": "a.pdf", "size_bytes": 10}], "width": "auto"}]},
                {"type": "panel", "title": "详情", "blocks": [
                    {"type": "table", "table": {"columns": ["项", "值"], "rows": [["a", "1"]], "page_size": 5}}],
                 "expanded": True},
                {"type": "container", "blocks": [{"type": "unsupported", "label": "投票"}], "tone": "blue"},
                {"type": "actions", "items": [{"label": "同意", "kind": "button", "style": "primary",
                                               "url": "https://example.com/ok", "disabled": True}]},
            ],
        })


if __name__ == "__main__":
    unittest.main()
