"""Plugin login protocol: one login attempt never touches the plugin's overall state, the device-code step, host
directories a plugin reuses (``permissions.host_dirs``), detail-page rows (``contributes.detail_rows``) and what the
web plugin center projects of them (one account row, the reason a plugin waits, ``auth_cancel``)."""
from __future__ import annotations

import json
import os
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.plugins import auth_flow, supervisor
from covey.app.web import web_plugins
from covey.core import plugin_manifest, plugin_rpc, plugin_secrets, plugin_store

from test_plugin_runtime import install_fake_plugin
from test_plugin_settings_and_proxy_decouple import _base_manifest, _install_plugin

HOST_DIRS = [
    {"path": ".tool-cli", "env": "TOOL_CLI_CONFIG_DIR", "title": "本机命令行工具的登录配置"},
    {"path": ".local/share/tool-cli", "env": "TOOL_CLI_DATA_DIR", "title": "本机命令行工具的令牌"},
]


def _with_permissions(**extra) -> dict:
    data = _base_manifest()
    data["permissions"] = {**data["permissions"], **extra}
    return data


class HostDirsManifestTests(unittest.TestCase):
    def test_parse_digest_and_diff(self):
        plain = plugin_manifest.parse_manifest_dict(_base_manifest())
        self.assertEqual(plain.permissions.host_dirs, ())
        self.assertNotIn("host_dirs", plain.permissions.to_dict())

        mf = plugin_manifest.parse_manifest_dict(_with_permissions(host_dirs=HOST_DIRS))
        self.assertEqual([d.env for d in mf.permissions.host_dirs], ["TOOL_CLI_CONFIG_DIR", "TOOL_CLI_DATA_DIR"])
        self.assertEqual(mf.permissions.to_dict()["host_dirs"][0]["path"], ".tool-cli")
        self.assertNotEqual(mf.permissions_digest, plain.permissions_digest)

        # Reusing a host directory is a new grant: an upgrade that adds one waits for the owner.
        diff = plugin_manifest.diff_permissions(plain.permissions.to_dict(), mf.permissions.to_dict())
        self.assertTrue(diff["expanded"])
        self.assertEqual([row["env"] for row in diff["added_host_dirs"]], ["TOOL_CLI_CONFIG_DIR", "TOOL_CLI_DATA_DIR"])
        same = plugin_manifest.diff_permissions(mf.permissions.to_dict(), mf.permissions.to_dict())
        self.assertFalse(same["expanded"])
        self.assertEqual(same["added_host_dirs"], [])
        # Retitling a directory is not a new grant.
        retitled = [{**HOST_DIRS[0], "title": "换个说法"}, HOST_DIRS[1]]
        mf2 = plugin_manifest.parse_manifest_dict(_with_permissions(host_dirs=retitled))
        self.assertEqual(mf2.permissions_digest, mf.permissions_digest)

    def test_rejects_escapes_credentials_and_protected_names(self):
        bad_rows = (
            {"path": "/etc", "env": "X_DIR", "title": "绝对路径"},
            {"path": "~/.tool", "env": "X_DIR", "title": "波浪号"},
            {"path": "a/../../b", "env": "X_DIR", "title": "上跳"},
            {"path": ".ssh", "env": "X_DIR", "title": "钥匙"},
            {"path": ".gnupg/x", "env": "X_DIR", "title": "钥匙"},
            {"path": "$HOME/x", "env": "X_DIR", "title": "变量"},
            {"path": ".tool", "env": "HOME", "title": "改家目录"},
            {"path": ".tool", "env": "COVEY_STATE_DIR", "title": "改核心变量"},
            {"path": ".tool", "env": "lower_case", "title": "坏名字"},
            {"path": ".tool", "env": "X_DIR", "title": ""},
        )
        for row in bad_rows:
            with self.subTest(row=row), self.assertRaises(plugin_manifest.ManifestError):
                plugin_manifest.parse_manifest_dict(_with_permissions(host_dirs=[row]))
        with self.assertRaises(plugin_manifest.ManifestError):
            plugin_manifest.parse_manifest_dict(_with_permissions(host_dirs=[HOST_DIRS[0], {**HOST_DIRS[1], "env": "TOOL_CLI_CONFIG_DIR"}]))
        with self.assertRaises(plugin_manifest.ManifestError):
            plugin_manifest.parse_manifest_dict(_with_permissions(host_dirs=[{**HOST_DIRS[0], "env": f"D{i}_DIR"} for i in range(5)]))

    def test_resolve_stays_inside_home_and_away_from_covey_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            outside = root / "outside"
            covey_data = home / ".covey"
            for d in (home, outside, covey_data):
                d.mkdir(parents=True)
            (home / ".linked").symlink_to(outside)
            specs = (
                plugin_manifest.HostDirSpec(path=".tool-cli", env="A_DIR", title="还没建的目录也交出去"),
                plugin_manifest.HostDirSpec(path=".linked", env="B_DIR", title="链接到家目录外"),
                plugin_manifest.HostDirSpec(path=".covey/plugins", env="C_DIR", title="Covey 自己的数据"),
            )
            pairs, refused = plugin_manifest.resolve_host_dirs(specs, home, [covey_data])
            self.assertEqual(pairs, [("A_DIR", str(home / ".tool-cli"))])
            self.assertEqual(len(refused), 2)
            self.assertIn("家目录以外", refused[0])
            self.assertIn("Covey 自己的数据目录", refused[1])
            self.assertFalse((home / ".tool-cli").exists())

    def test_supervisor_hands_declared_dirs_to_the_plugin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            paths = plugin_store.resolve_paths(data_home=root / "data", state_dir=root / "state")
            plugin_store.ensure_layout(paths)
            vdir = install_fake_plugin(paths, "demo-host", "1.0.0")
            mf_file = vdir / plugin_manifest.MANIFEST_FILENAME
            data = json.loads(mf_file.read_text(encoding="utf-8"))
            data["permissions"]["host_dirs"] = HOST_DIRS[:1]
            mf_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            home = root / "home"
            home.mkdir()
            seen: dict[str, str] = {}
            real_start = plugin_rpc.PluginRpcClient.start

            def spy(client, argv, cwd, env):
                seen.update(env)
                return real_start(client, argv, cwd, env)

            sup = supervisor.PluginSupervisor(paths)
            self.addCleanup(lambda: sup.stop_all(total_timeout=3.0))
            with mock.patch.object(plugin_rpc.PluginRpcClient, "start", spy), mock.patch.dict(os.environ, {"HOME": str(home)}):
                sup.start_plugin("demo-host")
            self.assertEqual(seen["TOOL_CLI_CONFIG_DIR"], str(home / ".tool-cli"))
            self.assertNotEqual(seen["HOME"], str(home))


class DetailRowsAndAuthFieldsTests(unittest.TestCase):
    def test_detail_rows_point_at_single_fields(self):
        data = _base_manifest()
        data["auth"]["title"] = "示例账号"
        data["auth"]["supported_steps"] = ["qr", "scanned", "device_code"]
        data["auth"]["tracks"][1]["login_label"] = "扫码登录"
        data["contributes"]["detail_rows"] = [
            {"id": "agent", "title": "/agent", "fields": ["group_a.prefix", "default_model"]},
        ]
        mf = plugin_manifest.parse_manifest_dict(data)
        assert mf.auth is not None
        self.assertEqual(mf.auth.title, "示例账号")
        self.assertEqual(mf.auth.tracks[1].login_label, "扫码登录")
        self.assertEqual(mf.detail_rows[0].fields, ("group_a.prefix", "default_model"))
        self.assertEqual(mf.detail_rows[0].to_dict()["title"], "/agent")
        for fields in (["nope"], ["group_a"], ["group_a.prefix", "group_a.prefix"], []):
            bad = json.loads(json.dumps(data))
            bad["contributes"]["detail_rows"][0]["fields"] = fields
            with self.subTest(fields=fields), self.assertRaises(plugin_manifest.ManifestError):
                plugin_manifest.parse_manifest_dict(bad)
        too_long = json.loads(json.dumps(data))
        too_long["auth"]["tracks"][1]["login_label"] = "一" * 11
        with self.assertRaises(plugin_manifest.ManifestError):
            plugin_manifest.parse_manifest_dict(too_long)


class AuthAttemptStateTests(unittest.TestCase):
    """A login attempt is a session of its own: failing or cancelling it leaves the plugin as it was."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _flow(self, manifest: dict, prior: str):
        paths, _ = _install_plugin(self.root, manifest)
        sup = supervisor.PluginSupervisor(paths)
        managed = sup.get_managed(manifest["id"])
        managed.auth_state = prior
        return paths, sup, managed, auth_flow.AuthFlowManager(paths, sup)

    def test_multi_track_failure_and_cancel_leave_plugin_state(self):
        paths, sup, managed, flow = self._flow(_base_manifest(), "signed_in")
        with mock.patch.object(sup, "call", side_effect=plugin_rpc.RpcTimeoutError(plugin_rpc.ERR_RPC_TIMEOUT, "timed out")):
            view = flow.start("demo-conn", "demo-web:web_enhanced")
        self.assertEqual(view["state"], "failed")
        self.assertEqual(view["error_kind"], "unavailable")
        self.assertEqual(managed.auth_state, "signed_in")

        replies = iter([
            {"step": "qr", "qr_url": "https://example.com/qr/1"},
            {"step": "failed", "error": "ConnectionError", "error_kind": "network"},
        ])
        with mock.patch.object(sup, "call", side_effect=lambda *a, **k: next(replies)):
            s1 = flow.start("demo-conn", "demo-web:web_enhanced")
            self.assertEqual(managed.auth_state, "signed_in")
            s2 = flow.poll(s1["session_id"])
        self.assertEqual((s2["state"], s2["error_kind"]), ("failed", "network"))
        self.assertEqual(managed.auth_state, "signed_in")

        # Another track's attempt does not cancel this one; a second attempt on the same track does.
        with mock.patch.object(sup, "call", return_value={"step": "qr", "qr_url": "https://example.com/qr/2"}):
            a = flow.start("demo-conn", "demo-web:web_enhanced")
            b = flow.start("demo-conn", "demo-cli:official_ro")
            self.assertEqual(flow.get_session(a["session_id"])["state"], "qr")
            c = flow.start("demo-conn", "demo-web:web_enhanced")
            self.assertEqual(flow.get_session(a["session_id"])["state"], "cancelled")
            self.assertEqual(flow.cancel_open("demo-conn", "demo-cli:official_ro"), 1)
            self.assertEqual(flow.get_session(b["session_id"])["state"], "cancelled")
            self.assertEqual(flow.get_session(c["session_id"])["state"], "qr")
        self.assertEqual(managed.auth_state, "signed_in")
        self.assertIsNotNone(paths)

    def test_single_track_goes_back_to_what_it_was(self):
        single = _base_manifest()
        single["auth"].pop("tracks")
        _, sup, managed, flow = self._flow(single, "signed_in")
        with mock.patch.object(sup, "call", return_value={"step": "failed", "error": "x"}):
            flow.start("demo-conn")
        self.assertEqual(managed.auth_state, "signed_in")

        managed.auth_state = "signed_out"
        with mock.patch.object(sup, "call", return_value={"step": "qr", "qr_url": "https://example.com/qr/1"}):
            s = flow.start("demo-conn")
            self.assertEqual(managed.auth_state, "pending")
            flow.cancel(s["session_id"])
        self.assertEqual(managed.auth_state, "signed_out")
        with mock.patch.object(sup, "call", return_value={"step": "failed", "error": "x"}):
            flow.start("demo-conn")
        self.assertEqual(managed.auth_state, "error")

    def test_a_single_track_login_that_runs_out_here_goes_back_to_what_it_was(self):
        """Out of time or of QR refreshes by the host's own clock, not the plugin's ``expired``: the plugin is not left
        ``pending`` (登录中) for good."""
        single = _base_manifest()
        single["auth"].pop("tracks")
        _, sup, managed, flow = self._flow(single, "signed_out")
        qr = {"step": "qr", "qr_url": "https://example.com/qr/1", "expires_in_seconds": 30}
        with mock.patch.object(sup, "call", return_value=qr):
            s = flow.start("demo-conn")
            self.assertEqual(managed.auth_state, "pending")
            flow._sessions[s["session_id"]].qr_refresh_count = auth_flow.MAX_QR_REFRESHES
            flow._sessions[s["session_id"]].expires_at_mono = 1.0  # Long past.
            view = flow.poll(s["session_id"])
        self.assertEqual(view["state"], "expired")
        self.assertEqual(managed.auth_state, "expired")
        with mock.patch.object(sup, "call", side_effect=[qr, {"step": "qr_expired"}]):
            s = flow.start("demo-conn")
            flow._sessions[s["session_id"]].qr_refresh_count = auth_flow.MAX_QR_REFRESHES
            self.assertEqual(flow.poll(s["session_id"])["state"], "expired")
        self.assertEqual(managed.auth_state, "expired")

    def test_a_qr_refresh_the_plugin_does_not_answer_is_said_not_raised(self):
        _, sup, managed, flow = self._flow(_base_manifest(), "signed_in")
        qr = {"step": "qr", "qr_url": "https://example.com/qr/1", "expires_in_seconds": 30}
        with mock.patch.object(sup, "call", return_value=qr):
            s = flow.start("demo-conn", "demo-web:web_enhanced")
        flow._sessions[s["session_id"]].expires_at_mono = 1.0  # The code ran out: the next poll asks for a new one.
        with mock.patch.object(sup, "call", side_effect=plugin_rpc.RpcTimeoutError(plugin_rpc.ERR_RPC_TIMEOUT, "timed out")):
            view = flow.poll(s["session_id"])
        self.assertEqual(view["state"], "qr")
        self.assertIn("timed out", view["error"])
        self.assertEqual(flow._sessions[s["session_id"]].qr_refresh_count, 1)
        self.assertEqual(managed.auth_state, "signed_in")

    def test_device_code_step_and_success_without_credentials(self):
        paths, sup, _, flow = self._flow(_base_manifest(), "signed_out")
        device = {"step": "device_code", "verify_url": "https://api.example.com/device?c=1", "user_code": "AB-12",
                  "expires_in_seconds": 120, "instructions": "在浏览器里点同意"}
        with mock.patch.object(sup, "call", return_value=device):
            view = flow.start("demo-conn", "demo-cli:official_ro")
        self.assertEqual(view["state"], "device_code")
        self.assertEqual(view["user_code"], "AB-12")
        self.assertIn("qr_matrix", view)
        challenge = web_plugins._project_auth_challenge(view)
        self.assertEqual(challenge["kind"], "device_code")
        self.assertEqual(challenge["device_code"], {"verify_url": "https://api.example.com/device?c=1", "user_code": "AB-12"})
        self.assertIn("qr", challenge)

        with mock.patch.object(sup, "call", return_value={"step": "succeeded", "account_id": "u-9", "display_name": "林屿"}), \
             mock.patch.object(sup, "broadcast_connection_resumed", return_value=[]):
            done = flow.poll(view["session_id"])
        self.assertEqual(done["state"], "succeeded")
        self.assertEqual(plugin_store.get_connection(paths, "demo-cli:official_ro")["auth_state"], "signed_in")
        self.assertEqual(plugin_secrets.read_connection_secrets(paths, "demo-cli:official_ro"), {})

        with mock.patch.object(sup, "call", return_value={**device, "verify_url": "https://evil.invalid/device"}):
            with self.assertRaisesRegex(auth_flow.AuthFlowError, "白名单"):
                flow.start("demo-conn", "demo-cli:official_ro")
        failed = [s for s in flow._sessions.values() if s.state == "failed"]
        self.assertEqual(len(failed), 1)


class WebPluginCenterProjectionTests(unittest.TestCase):
    def _center(self, root: Path, manifest: dict):
        paths, state_dir = _install_plugin(root, manifest)
        fake_runtime = SimpleNamespace(log=lambda _msg: None, plugins=None)
        wp = web_plugins.WebPlugins(SimpleNamespace(runtime=fake_runtime, state_dir=state_dir))
        wp._fallback_manager = web_plugins.PluginManager(paths)
        self.addCleanup(wp._fallback_manager.close)
        return paths, wp

    def test_one_account_reason_hidden_auth_secret_and_detail_fields(self):
        data = _base_manifest()
        data["auth"]["title"] = "示例账号"
        data["secrets"] = [
            {"key": "web_session", "title": "网页会话凭据", "managed_by": "auth"},
            {"key": "api_key", "title": "接口密钥", "managed_by": "user"},
        ]
        data["permissions"]["host_dirs"] = HOST_DIRS[:1]
        data["contributes"]["detail_rows"] = [{"id": "agent", "title": "/agent", "fields": ["group_a.prefix"]}]
        with tempfile.TemporaryDirectory() as tmp:
            _, wp = self._center(Path(tmp), data)
            wp.handle_auth_status("demo-conn", {"tracks": [
                {"track_id": "official_ro", "state": "signed_in", "account": "林屿"},
                {"track_id": "web_enhanced", "state": "expired", "login_label": "扫码登录"},
            ]})
            snaps = wp.build_all()
            row = next(r for r in snaps[web_plugins.INDEX_KEY]["items"] if r["id"] == "demo-conn")
            self.assertEqual(row["auth_state"], "expired")
            self.assertTrue(row["attention"])
            self.assertEqual(row["attention_note"], "示例账号登录已过期")
            detail = snaps[web_plugins.ITEM_PREFIX + "demo-conn"]
            self.assertEqual([s["name"] for s in detail["secrets"]], ["api_key"])
            self.assertEqual(detail["auth_title"], "示例账号")
            self.assertEqual(detail["auth_steps"], ["qr", "scanned"])
            self.assertEqual(detail["detail_rows"][0]["fields"], ["group_a.prefix"])
            self.assertEqual(detail["auth_tracks"][1]["login_label"], "扫码登录")
            host_rows = [p for p in detail["meta"]["permissions"] if p["key"].startswith("host_dir_")]
            self.assertEqual(host_rows[0]["title"], "使用本机目录")
            self.assertIn("~/.tool-cli", host_rows[0]["detail"])

            # Both tracks in: no longer waiting on the owner, whatever a failed attempt said before.
            wp.handle_auth_status("demo-conn", {"tracks": [
                {"track_id": "official_ro", "state": "signed_in"},
                {"track_id": "web_enhanced", "state": "signed_in"},
            ]})
            row2 = next(r for r in wp.build_all()[web_plugins.INDEX_KEY]["items"] if r["id"] == "demo-conn")
            self.assertEqual((row2["auth_state"], row2["attention"]), ("signed_in", False))
            self.assertNotIn("attention_note", row2)

    def test_auth_cancel_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, wp = self._center(Path(tmp), _base_manifest())
            mgr = wp.manager()
            with mock.patch.object(mgr.supervisor, "call", return_value={"step": "qr", "qr_url": "https://example.com/qr/1"}):
                _, started, _ = wp.execute({"action": "auth_start", "plugin_id": "demo-conn", "track_id": "web_enhanced"})
                _, data, push = wp.execute({"action": "auth_cancel", "plugin_id": "demo-conn", "session_id": started["session_id"]})
                self.assertEqual((data["cancelled"], push), (1, True))
                self.assertEqual(mgr.auth.get_session(started["session_id"])["state"], "cancelled")
                _, again, push2 = wp.execute({"action": "auth_cancel", "plugin_id": "demo-conn", "session_id": started["session_id"]})
                self.assertEqual((again["cancelled"], push2), (0, False))
                wp.execute({"action": "auth_start", "plugin_id": "demo-conn", "track_id": "web_enhanced"})
                _, by_track, _ = wp.execute({"action": "auth_cancel", "plugin_id": "demo-conn", "track_id": "web_enhanced"})
                self.assertEqual(by_track["cancelled"], 1)
                _, gone, _ = wp.execute({"action": "auth_cancel", "plugin_id": "demo-conn", "session_id": "auth-unknown"})
                self.assertEqual(gone["cancelled"], 0)
            with self.assertRaises(ValueError):
                wp.execute({"action": "auth_cancel", "plugin_id": "demo-conn", "session_id": "bad id"})

    def test_error_kind_and_added_host_dirs_words(self):
        view = {"session_id": "s", "state": "failed", "error": "boom", "error_kind": "tool_missing"}
        self.assertEqual(web_plugins._project_auth_challenge(view)["error_kind"], "tool_missing")
        self.assertNotIn("error_kind", web_plugins._project_auth_challenge({**view, "error_kind": "made_up"}))
        self.assertEqual(web_plugins._project_auth_challenge({"session_id": "s", "state": "cancelled"})["error_kind"], "cancelled")
        added = web_plugins._format_added_permissions({"expanded": True, "added_host_dirs": HOST_DIRS[:1]})
        self.assertEqual(added[0]["title"], "新增使用本机目录")


# Records every auth.logout it gets in a file (the process is stopped and started again in between), and can be told to
# fail the logout the way a plugin that cannot remove its login folder would.
LOGOUT_PLUGIN_SCRIPT = textwrap.dedent(
    """\
    import json
    import os
    import sys

    behavior = json.loads(os.environ.get("FAKE_BEHAVIOR_JSON", "{}") or "{}")

    def send(obj):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()

    for raw in sys.stdin:
        msg = json.loads(raw)
        method, rid = msg.get("method"), msg.get("id")
        if method == "shutdown":
            break
        if rid is None:
            continue
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True, "auth_state": "signed_in"}})
        elif method == "auth.logout":
            with open(behavior["logout_log"], "a", encoding="utf-8") as fh:
                fh.write(json.dumps(msg.get("params") or {}) + "\\n")
            if behavior.get("logout_fails") == "rpc_error":
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "登录资料删不掉"}})
            elif behavior.get("logout_fails") == "not_ok":
                send({"jsonrpc": "2.0", "id": rid, "result": {"ok": False, "error": "登录资料删不掉"}})
            else:
                send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}})
    """
)


class LogoutReachesOnCallPluginTests(unittest.TestCase):
    """Signing out from the settings page while an on_call plugin sleeps: the host wakes it to clear its own login
    first, and says so when the plugin could not, instead of showing 已退出 and flipping back on the next start."""

    CID = "demo_proto:default"

    def _setup(self, logout_fails: str = ""):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("BRIDGE_TEST_EXEC_TMPDIR") or None)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        paths = plugin_store.resolve_paths(data_home=root / "data", state_dir=root / "state")
        plugin_store.ensure_layout(paths)
        self.logout_log = root / "logout.jsonl"
        install_fake_plugin(paths, "demo-oncall", "1.0.0", activation="on_call", script=LOGOUT_PLUGIN_SCRIPT,
                            behavior={"logout_log": str(self.logout_log), "logout_fails": logout_fails})
        plugin_store.upsert_connection(paths, self.CID, {"owner_plugin_id": "demo-oncall", "auth_state": "signed_in"})
        plugin_secrets.write_connection_secrets(paths, self.CID, {"bot_token": "fake-token-for-test"})
        fake_runtime = SimpleNamespace(log=lambda _msg: None, plugins=None)
        wp = web_plugins.WebPlugins(SimpleNamespace(runtime=fake_runtime, state_dir=paths.state_dir))
        wp._fallback_manager = web_plugins.PluginManager(paths)
        self.addCleanup(wp._fallback_manager.close)
        sup = wp._fallback_manager.supervisor
        # Used once, then left idle past idle_timeout_seconds: the monitor reclaims the process like it does in service.
        sup.call("demo-oncall", "ping", {})
        managed = sup.get_managed("demo-oncall")
        sup.tick_once(now=managed.last_activity_mono + 601.0)
        self.assertEqual(managed.snapshot()["status"], "stopped")
        return paths, wp

    def _logout_calls(self) -> list[dict]:
        if not self.logout_log.exists():
            return []
        return [json.loads(line) for line in self.logout_log.read_text(encoding="utf-8").splitlines()]

    def test_reclaimed_plugin_is_woken_to_sign_out(self):
        paths, wp = self._setup()
        _, data, _ = wp.execute({"action": "auth_logout", "plugin_id": "demo-oncall"})
        self.assertEqual(data, {"ok": True})
        self.assertEqual(self._logout_calls(), [{"connection_id": self.CID}])
        self.assertEqual(plugin_store.get_connection(paths, self.CID)["auth_state"], "signed_out")
        self.assertEqual(plugin_secrets.read_connection_secrets(paths, self.CID), {})

    def test_plugin_failing_to_sign_out_is_reported_and_nothing_is_cleared(self):
        for how in ("rpc_error", "not_ok"):
            with self.subTest(how=how):
                paths, wp = self._setup(logout_fails=how)
                with self.assertRaisesRegex(ValueError, "插件没退出成功，登录还在：登录资料删不掉"):
                    wp.execute({"action": "auth_logout", "plugin_id": "demo-oncall"})
                self.assertEqual(len(self._logout_calls()), 1)
                self.assertEqual(plugin_store.get_connection(paths, self.CID)["auth_state"], "signed_in")
                self.assertEqual(plugin_secrets.read_connection_secrets(paths, self.CID),
                                 {"bot_token": "fake-token-for-test"})

    def test_plugin_that_cannot_start_is_reported(self):
        paths, wp = self._setup()
        mgr = wp.manager()
        with mock.patch.object(mgr.supervisor, "start_plugin", side_effect=RuntimeError("插件启动超时")):
            with self.assertRaisesRegex(ValueError, "插件启动超时"):
                wp.execute({"action": "auth_logout", "plugin_id": "demo-oncall"})
        self.assertEqual(self._logout_calls(), [])
        self.assertEqual(plugin_store.get_connection(paths, self.CID)["auth_state"], "signed_in")


if __name__ == "__main__":
    unittest.main()
