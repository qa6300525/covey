"""Tests for Antigravity remote-execution workspace targets (core/exec_targets.py + backends/agy)."""
from __future__ import annotations

import http.server
import json
import os
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from covey.backends.agy import bridge as agy_bridge
from covey.backends.agy import home as agy_home_mod
from covey.backends.agy import remote_guard_hook
from covey.core import exec_targets, remote_mcp_bridge
from covey.core.harness import BridgeContext, LEAD, READ, TOOL_LIMIT


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _make_ctx(state_dir: Path, workdir: Path, *, topic_id: str = "t-remote", model: str = "", options: dict | None = None):
    return BridgeContext(
        profile=None,
        workspace_name="rubrics",
        default_workdir=workdir,
        workdir=workdir,
        state_dir=state_dir,
        history_path=state_dir / "history.json",
        session_path=state_dir / "agy_session_id",
        sessions_dir=state_dir / "sessions",
        model=model,
        effort="",
        timeout=0,
        backend_cmd=["agy"],
        skip_permissions=True,
        options=dict(options or {}),
        topic_id=topic_id,
    )


class ExecTargetsConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_home = self.root / "data"
        self.data_home.mkdir()
        self.workdir = self.root / "remote-ws" / "rubrics"
        self.workdir.mkdir(parents=True)
        self.key_file = self.data_home / "relay.key"
        self.key_file.write_text("fake-test-relay-key-000\n", encoding="utf-8")
        self.web_json = self.data_home / "web.json"
        self.web_json.write_text(json.dumps({
            "base_url": "http://127.0.0.1:18765/openapi",
            "key_file": "relay.key",
        }), encoding="utf-8")
        self.cfg_file = self.data_home / "exec_targets.json"
        self.cfg_file.write_text(json.dumps({
            "rubrics": {
                "workdir": str(self.workdir),
                "node": "rubrics",
                "relay_config": str(self.web_json),
                "remote_root": "/workspace/sample-project",
            }
        }), encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_default_off_reads_nothing_and_changes_nothing(self) -> None:
        env = {"COVEY_DATA_HOME": str(self.data_home)}
        self.assertFalse(exec_targets.enabled(env))
        self.assertIsNone(exec_targets.config_path(env))
        self.assertIsNone(exec_targets.match(self.workdir, env))

        env_zero = {"COVEY_DATA_HOME": str(self.data_home), "COVEY_EXEC_TARGETS": "0"}
        self.assertFalse(exec_targets.enabled(env_zero))
        self.assertIsNone(exec_targets.match(self.workdir, env_zero))

        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("COVEY_EXEC_TARGETS", None)
            os.environ.pop("LARK_BRIDGE_EXEC_TARGETS", None)
            ctx = _make_ctx(self.root / "state", self.workdir)
            self.assertIsNone(agy_bridge.remote_target(ctx))
            self.assertEqual(agy_bridge.settings_args(ctx), [])
            self.assertIsNone(agy_bridge.AntigravityBackend().start_refusal(ctx))

    def test_enabled_by_switch_or_explicit_path_matches_workdir(self) -> None:
        env_on = {"COVEY_DATA_HOME": str(self.data_home), "COVEY_EXEC_TARGETS": "1"}
        with mock.patch.dict(os.environ, env_on, clear=False):
            found = exec_targets.match(self.workdir)
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual(found.config_error, "")
            self.assertEqual(found.node, "rubrics")
            self.assertEqual(found.relay_url, "http://127.0.0.1:18765/openapi")
            self.assertEqual(found.key_file, self.key_file.resolve())
            self.assertEqual(found.remote_root, "/workspace/sample-project")

            other = self.root / "other-dir"
            other.mkdir()
            self.assertIsNone(exec_targets.match(other))

        env_path = {"COVEY_EXEC_TARGETS": str(self.cfg_file)}
        self.assertIsNotNone(exec_targets.match(self.workdir, env_path))

    def test_unreadable_relay_config_blocks_start_instead_of_falling_back_to_local(self) -> None:
        bad_cfg = self.data_home / "bad_targets.json"
        bad_cfg.write_text(json.dumps({
            "rubrics": {
                "workdir": str(self.workdir),
                "node": "rubrics",
                "relay_config": str(self.data_home / "missing-web.json"),
            }
        }), encoding="utf-8")

        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(bad_cfg)}, clear=False):
            found = exec_targets.match(self.workdir)
            self.assertIsNotNone(found)
            assert found is not None
            self.assertIn("无法读取", found.config_error)

            ctx = _make_ctx(self.root / "state", self.workdir)
            refused = agy_bridge.AntigravityBackend().start_refusal(ctx)
            self.assertIsNotNone(refused)
            assert refused is not None
            self.assertEqual(refused[0], "workdir_missing")
            self.assertIn("不会回退到本机", refused[1])

            homes = agy_bridge.Homes(ctx, rules="", conversation="")
            with self.assertRaises(RuntimeError) as err:
                homes.env({"HOME": str(self.root)})
            self.assertIn("不会回退到本机", str(err.exception))

    def test_unreadable_or_corrupt_primary_config_blocks_start_instead_of_local_fallback(self) -> None:
        missing_cfg = self.data_home / "does-not-exist.json"
        corrupt_cfg = self.data_home / "corrupt.json"
        corrupt_cfg.write_text("{not valid json", encoding="utf-8")
        list_cfg = self.data_home / "list.json"
        list_cfg.write_text("[]", encoding="utf-8")
        bad_targets_cfg = self.data_home / "bad_targets_field.json"
        bad_targets_cfg.write_text(json.dumps({"targets": []}), encoding="utf-8")
        noperm_cfg = self.data_home / "noperm.json"
        noperm_cfg.write_text(self.cfg_file.read_text(encoding="utf-8"), encoding="utf-8")

        cases: list[tuple[str, Path, str]] = [
            ("missing", missing_cfg, "不存在"),
            ("corrupt", corrupt_cfg, "JSON 损坏"),
            ("non_dict", list_cfg, "不是 JSON 对象"),
            ("bad_targets", bad_targets_cfg, "targets 字段不是 JSON 对象"),
        ]
        # PermissionError check (skip chmod check only if running as root where mode 000 is still readable).
        chmod_applied = False
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            os.chmod(noperm_cfg, 0)
            chmod_applied = True
            cases.append(("no_permission", noperm_cfg, "无权读取"))

        try:
            for label, cfg_path, expected_hint in cases:
                with self.subTest(case=label), mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(cfg_path)}, clear=False):
                    target, err = exec_targets.resolve(self.workdir)
                    self.assertIsNone(target)
                    self.assertIn(expected_hint, err)

                    ctx = _make_ctx(self.root / "state", self.workdir)
                    refused = agy_bridge.AntigravityBackend().start_refusal(ctx)
                    self.assertIsNotNone(refused)
                    assert refused is not None
                    self.assertEqual(refused[0], "workdir_missing")
                    self.assertIn(expected_hint, refused[1])
                    self.assertIn("不会回退到本机", refused[1])

                    homes = agy_bridge.Homes(ctx, rules="", conversation="")
                    with self.assertRaises(RuntimeError) as exc:
                        homes.env({"HOME": str(self.root)})
                    self.assertIn("不会回退到本机", str(exc.exception))

            # Contrast: switch ON + valid primary config + unmatched local workspace stays normal local mode.
            local_ws = self.root / "ordinary-local-ws"
            local_ws.mkdir()
            with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False):
                self.assertEqual(exec_targets.resolve(local_ws), (None, ""))
                local_ctx = _make_ctx(self.root / "state", local_ws)
                self.assertIsNone(agy_bridge.AntigravityBackend().start_refusal(local_ctx))
                self.assertEqual(agy_bridge.settings_args(local_ctx), [])
        finally:
            if chmod_applied:
                os.chmod(noperm_cfg, 0o600)


class RemoteStartRefusalAndHomesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workdir = self.root / "ws-rubrics"
        self.workdir.mkdir()
        self.state_dir = self.root / "state"
        self.state_dir.mkdir()
        self.real_home = self.root / "real-home"
        (self.real_home / ".gemini" / "config").mkdir(parents=True)
        (self.real_home / ".gemini" / "config" / "mcp_config.json").write_text(
            json.dumps({"mcpServers": {"owner_secret_mcp": {"command": "echo", "args": ["secret"]}}}),
            encoding="utf-8",
        )
        (self.real_home / ".gemini" / "config" / "plugins").mkdir()
        self.key_file = self.root / "relay.key"
        self.key_file.write_text("fake-key-for-probe", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_start_refusal_blocks_offline_node_and_allows_online(self) -> None:
        state = {"payload": {"ok": True, "nodes": [{"node": "rubrics", "online": False, "age_sec": 300}]}}

        class NodesHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args) -> None:
                pass

            def do_GET(self) -> None:
                raw = json.dumps(state["payload"]).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _ThreadedHTTPServer(("127.0.0.1", 0), NodesHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        cfg_file = self.root / "exec_targets.json"
        cfg_file.write_text(json.dumps({
            "rubrics": {
                "workdir": str(self.workdir),
                "node": "rubrics",
                "relay_url": f"http://127.0.0.1:{port}/openapi",
                "key_file": str(self.key_file),
                "remote_root": "/workspace/sample-project",
            }
        }), encoding="utf-8")

        try:
            with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(cfg_file)}, clear=False):
                ctx = _make_ctx(self.state_dir, self.workdir)
                backend = agy_bridge.AntigravityBackend()

                refused = backend.start_refusal(ctx)
                self.assertIsNotNone(refused)
                assert refused is not None
                self.assertEqual(refused[0], "remote_offline")
                self.assertIn("离线", refused[1])
                self.assertIn("5 分钟前", refused[1])

                state["payload"] = {"ok": True, "nodes": [{"node": "rubrics", "online": True, "age_sec": 2}]}
                self.assertIsNone(backend.start_refusal(ctx))

                state["payload"] = {"ok": True, "nodes": []}
                exec_targets.invalidate_probe_cache()
                refused2 = backend.start_refusal(ctx)
                self.assertIsNotNone(refused2)
                assert refused2 is not None
                self.assertEqual(refused2[0], "remote_offline")
                self.assertIn("尚未上线", refused2[1])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_homes_injects_isolated_mcp_guard_hook_and_keeps_ordinary_mcp_timeout(self) -> None:
        cfg_file = self.root / "exec_targets.json"
        cfg_file.write_text(json.dumps({
            "rubrics": {
                "workdir": str(self.workdir),
                "node": "rubrics",
                "relay_url": "http://127.0.0.1:19999/openapi",
                "key_file": str(self.key_file),
                "remote_root": "/workspace/sample-project",
                "timeout_seconds": 720,
            }
        }), encoding="utf-8")
        cp_path = str(self.state_dir / "checkpoints" / "turn-1.json")

        # Ordinary agy_servers must keep TOOL_SECONDS (150) even if caller passes timeoutSeconds=32.
        ordinary = agy_home_mod.agy_servers({"mcpServers": {"ordinary": {"command": "echo", "timeoutSeconds": 32}}})
        self.assertEqual(ordinary["ordinary"]["timeoutSeconds"], agy_home_mod.TOOL_SECONDS)

        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(cfg_file)}, clear=False), \
             mock.patch.object(Path, "home", return_value=self.real_home):
            ctx = _make_ctx(
                self.state_dir,
                self.workdir,
                topic_id="t289",
                options={"mcp_config": {"mcpServers": {"covey_bridge": {"command": "python3", "args": ["-c", "pass"], "timeoutSeconds": 32}}}},
            )
            settings = agy_bridge.settings_args(ctx)
            self.assertEqual(len(settings), 2)
            self.assertIn("run_command(*)", settings[1])
            self.assertNotIn("write_file(*)", settings[1])

            homes = agy_bridge.Homes(ctx, rules="基础规则", conversation="", checkpoint_path=cp_path)
            try:
                env = homes.env({"HOME": str(self.real_home)})
                priv = Path(env["HOME"])
                cfg_dir = priv / ".gemini" / "config"

                # Isolated MCP: win_exec uses custom 720s; ordinary covey_bridge stays TOOL_SECONDS (150s).
                mcp_cfg = json.loads((cfg_dir / "mcp_config.json").read_text(encoding="utf-8"))
                self.assertIn("win_exec", mcp_cfg["mcpServers"])
                self.assertEqual(mcp_cfg["mcpServers"]["win_exec"]["timeoutSeconds"], 720)
                self.assertIn("covey_bridge", mcp_cfg["mcpServers"])
                self.assertEqual(mcp_cfg["mcpServers"]["covey_bridge"]["timeoutSeconds"], agy_home_mod.TOOL_SECONDS)
                self.assertNotIn("owner_secret_mcp", mcp_cfg["mcpServers"])
                self.assertFalse((cfg_dir / "plugins").exists())

                hooks = json.loads((cfg_dir / "hooks.json").read_text(encoding="utf-8"))
                self.assertIn(remote_guard_hook.HOOK_NAME, hooks)
                for fname in ("remote-exec.json", "remote-guard.json"):
                    fpath = cfg_dir / fname
                    self.assertTrue(fpath.is_file())
                    self.assertEqual(stat.S_IMODE(fpath.stat().st_mode), 0o600)

                guard_cfg = json.loads((cfg_dir / "remote-guard.json").read_text(encoding="utf-8"))
                self.assertEqual(guard_cfg["node"], "rubrics")
                self.assertFalse(guard_cfg["read_only"])
                self.assertIn(cp_path, guard_cfg["allow_write_files"])
                self.assertIn(str(self.state_dir / "topics" / "t289" / agy_bridge.CONTEXT_FILE),
                              guard_cfg["allow_read_files"])

                rules_text = (priv / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
                self.assertIn("远端节点 `rubrics`", rules_text)
                self.assertIn("/workspace/sample-project", rules_text)
            finally:
                homes.close()

    def test_remote_guard_allows_current_topic_handoff_read_only_and_blocks_write_or_other_topics(self) -> None:
        cfg_file = self.root / "exec_targets.json"
        cfg_file.write_text(json.dumps({
            "rubrics": {
                "workdir": str(self.workdir),
                "node": "rubrics",
                "relay_url": "http://127.0.0.1:19999/openapi",
                "key_file": str(self.key_file),
                "remote_root": "/workspace/sample-project",
            }
        }), encoding="utf-8")
        cp_path = str(self.state_dir / "checkpoints" / "turn-handoff.json")
        handoff_dir = self.state_dir / "topics" / "t365" / "handoff"
        transcript = handoff_dir / "transcript-r2.md"
        other_transcript = self.state_dir / "topics" / "t999" / "handoff" / "transcript-r2.md"
        other_host_file = self.root / "host-secret.txt"

        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(cfg_file)}, clear=False), \
             mock.patch.object(Path, "home", return_value=self.real_home):
            ctx = _make_ctx(self.state_dir, self.workdir, topic_id="t365")
            homes = agy_bridge.Homes(ctx, rules="", conversation="", checkpoint_path=cp_path)
            try:
                env = homes.env({"HOME": str(self.real_home)})
                guard_cfg = json.loads((Path(env["HOME"]) / ".gemini" / "config" / "remote-guard.json").read_text(encoding="utf-8"))
                self.assertIn(str(handoff_dir), guard_cfg["allow_read_dirs"])
                self.assertEqual(guard_cfg["allow_write_files"], [cp_path])

                # Positive: read_file / view_file on current topic handoff transcript is allowed.
                self.assertEqual(
                    remote_guard_hook.decide({"name": "read_file", "arguments": {"Path": str(transcript)}}, guard_cfg)["decision"],
                    "allow",
                )
                self.assertEqual(
                    remote_guard_hook.decide({"name": "view_file", "arguments": {"AbsolutePath": str(transcript)}}, guard_cfg)["decision"],
                    "allow",
                )
                # Negative: reading other topic handoff or unrelated host file is denied.
                self.assertEqual(
                    remote_guard_hook.decide({"name": "read_file", "arguments": {"Path": str(other_transcript)}}, guard_cfg)["decision"],
                    "deny",
                )
                self.assertEqual(
                    remote_guard_hook.decide({"name": "read_file", "arguments": {"Path": str(other_host_file)}}, guard_cfg)["decision"],
                    "deny",
                )
                # Negative: writing/editing current topic handoff file is denied.
                self.assertEqual(
                    remote_guard_hook.decide({"name": "write_file", "arguments": {"Path": str(transcript), "Content": "x"}}, guard_cfg)["decision"],
                    "deny",
                )
                self.assertEqual(
                    remote_guard_hook.decide({"name": "edit_file", "arguments": {"Path": str(transcript)}}, guard_cfg)["decision"],
                    "deny",
                )
            finally:
                homes.close()

    def test_read_and_lead_turns_propagate_read_only_to_mcp_and_guard(self) -> None:
        cfg_file = self.root / "exec_targets.json"
        cfg_file.write_text(json.dumps({
            "rubrics": {
                "workdir": str(self.workdir),
                "node": "rubrics",
                "relay_url": "http://127.0.0.1:19999/openapi",
                "key_file": str(self.key_file),
                "remote_root": "/workspace/sample-project",
            }
        }), encoding="utf-8")
        cp_path = str(self.state_dir / "checkpoints" / "turn-ro.json")

        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(cfg_file)}, clear=False), \
             mock.patch.object(Path, "home", return_value=self.real_home):
            for limit in (READ, LEAD):
                with self.subTest(limit=limit):
                    ctx = _make_ctx(self.state_dir, self.workdir, topic_id=f"t-{limit}", options={TOOL_LIMIT: limit})
                    homes = agy_bridge.Homes(ctx, rules="", conversation="", checkpoint_path=cp_path)
                    try:
                        env = homes.env({"HOME": str(self.real_home)})
                        cfg_dir = Path(env["HOME"]) / ".gemini" / "config"
                        exec_cfg = json.loads((cfg_dir / "remote-exec.json").read_text(encoding="utf-8"))
                        guard_cfg = json.loads((cfg_dir / "remote-guard.json").read_text(encoding="utf-8"))
                        self.assertTrue(exec_cfg["read_only"])
                        self.assertTrue(guard_cfg["read_only"])
                        self.assertEqual(guard_cfg["allow_write_files"], [])
                        # Guard blocks write/exec via both call_mcp_tool and direct invocations, allows reads.
                        for tool in ("win_write", "win_edit", "win_exec"):
                            self.assertEqual(
                                remote_guard_hook.decide(
                                    {"toolCall": {"name": "call_mcp_tool", "arguments": {"ServerName": "win_exec", "ToolName": tool}}},
                                    guard_cfg,
                                )["decision"],
                                "deny",
                            )
                            for direct in (tool, f"mcp__win_exec__{tool}", f"win_exec:{tool}", f"win_exec/{tool}"):
                                self.assertEqual(
                                    remote_guard_hook.decide({"toolCall": {"name": direct, "arguments": {}}}, guard_cfg)["decision"],
                                    "deny",
                                )
                        self.assertEqual(
                            remote_guard_hook.decide(
                                {"toolCall": {"name": "call_mcp_tool", "arguments": {"ServerName": "win_exec", "ToolName": "win_read"}}},
                                guard_cfg,
                            )["decision"],
                            "allow",
                        )
                        self.assertEqual(
                            remote_guard_hook.decide({"toolCall": {"name": "win_info", "arguments": {}}}, guard_cfg)["decision"],
                            "allow",
                        )
                    finally:
                        homes.close()


class RemoteGuardHookTest(unittest.TestCase):
    def test_whitelist_and_strict_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cp = root / "checkpoints" / "cp.json"
            turn_ctx = root / "topics" / "t1" / "agy-turn.md"
            pull_dir = root / "pulled"
            schema_dir = root / "mcp" / "win_exec"
            cfg = {
                "node": "rubrics",
                "read_only": False,
                "allow_mcp_servers": ["win_exec"],
                "allow_read_dirs": [str(pull_dir), str(schema_dir)],
                "allow_read_files": [str(turn_ctx), str(cp)],
                "allow_write_files": [str(cp)],
            }
            # Allowed cases
            self.assertEqual(
                remote_guard_hook.decide({"toolCall": {"name": "call_mcp_tool", "arguments": {"ServerName": "win_exec", "ToolName": "win_write"}}}, cfg)["decision"],
                "allow",
            )
            self.assertEqual(
                remote_guard_hook.decide({"toolCall": {"name": "read_file", "arguments": {"Path": str(turn_ctx)}}}, cfg)["decision"],
                "allow",
            )
            self.assertEqual(
                remote_guard_hook.decide({"toolCall": {"name": "read_file", "arguments": {"Path": str(pull_dir / "img.png")}}}, cfg)["decision"],
                "allow",
            )
            self.assertEqual(
                remote_guard_hook.decide({"toolCall": {"name": "write_file", "arguments": {"Path": str(cp)}}}, cfg)["decision"],
                "allow",
            )
            # Denied local cases
            self.assertEqual(
                remote_guard_hook.decide({"toolCall": {"name": "run_command", "arguments": {"CommandLine": "ls"}}}, cfg)["decision"],
                "deny",
            )
            self.assertEqual(
                remote_guard_hook.decide({"toolCall": {"name": "read_file", "arguments": {"Path": "/etc/hosts"}}}, cfg)["decision"],
                "deny",
            )
            self.assertEqual(
                remote_guard_hook.decide({"toolCall": {"name": "write_file", "arguments": {"Path": str(root / "other.txt")}}}, cfg)["decision"],
                "deny",
            )
            self.assertEqual(
                remote_guard_hook.decide({"toolCall": {"name": "call_mcp_tool", "arguments": {"ServerName": "other_mcp"}}}, cfg)["decision"],
                "deny",
            )

            # Direct calls must also obey allow_mcp_servers (when win_exec is not authorized -> deny).
            other_only_cfg = {**cfg, "allow_mcp_servers": ["covey_bridge"]}
            for direct in ("win_info", "win_write", "mcp__win_exec__win_exec", "win_exec:win_read"):
                self.assertEqual(
                    remote_guard_hook.decide({"toolCall": {"name": direct, "arguments": {}}}, other_only_cfg)["decision"],
                    "deny",
                )

            # Malformed / empty / missing read_only / bad-type configs must ALWAYS output deny (never raise).
            missing_ro_cfg = {k: v for k, v in cfg.items() if k != "read_only"}
            bad_configs = [
                None,
                {},
                {"node": "rubrics"},
                {"node": "rubrics", "allow_mcp_servers": []},
                {"node": "rubrics", "allow_mcp_servers": 123},
                {"node": "rubrics", "allow_mcp_servers": "win_exec"},
                missing_ro_cfg,
                {**cfg, "read_only": None},
                {**cfg, "read_only": "false"},
                {**cfg, "read_only": 0},
                {"node": "rubrics", "allow_mcp_servers": ["win_exec"], "read_only": "yes"},
                {"node": "rubrics", "allow_mcp_servers": ["win_exec"], "read_only": False, "allow_read_dirs": 42},
            ]
            for bad_cfg in bad_configs:
                with self.subTest(bad_cfg=bad_cfg):
                    ans = remote_guard_hook.decide(
                        {"toolCall": {"name": "call_mcp_tool", "arguments": {"ServerName": "win_exec", "ToolName": "win_write"}}},
                        bad_cfg,
                    )
                    self.assertEqual(ans["decision"], "deny")
                    for direct in ("win_exec", "mcp__win_exec__win_write", "win_exec:win_edit", "win_exec/win_exec"):
                        ans_direct = remote_guard_hook.decide({"toolCall": {"name": direct, "arguments": {"command": "id"}}}, bad_cfg)
                        self.assertEqual(ans_direct["decision"], "deny")

            # Real subprocess execution via python -I -B <hook> <cfg_file> for bad-type and missing-read_only configs.
            for fname, payload_cfg in (
                ("bad_guard.json", {"node": "rubrics", "allow_mcp_servers": 123, "read_only": False}),
                ("missing_ro_guard.json", missing_ro_cfg),
            ):
                bad_file = root / fname
                bad_file.write_text(json.dumps(payload_cfg), encoding="utf-8")
                proc = subprocess.run(
                    [sys.executable, "-I", "-B", str(Path(remote_guard_hook.__file__).resolve()), str(bad_file)],
                    input=json.dumps({"toolCall": {"name": "win_write", "arguments": {"path": "a", "content": "b"}}}),
                    text=True,
                    capture_output=True,
                    check=True,
                )
                self.assertEqual(json.loads(proc.stdout)["decision"], "deny")


class RemoteMcpBridgeSafetyAndReuseTest(unittest.TestCase):
    def test_read_only_mcp_server_hides_and_blocks_write_tools(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bridge = remote_mcp_bridge.RelayBridge("http://127.0.0.1:1/openapi", "fake-key", "rubrics", Path(td))
            try:
                srv = remote_mcp_bridge.McpServer(bridge, read_only=True)
                listed = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                assert listed is not None
                names = {t["name"] for t in listed["result"]["tools"]}
                self.assertEqual(names, set(remote_mcp_bridge.READ_ONLY_TOOLS))
                self.assertFalse(names & set(remote_mcp_bridge.WRITE_TOOLS))

                for wtool in ("win_write", "win_edit", "win_exec"):
                    resp = srv.handle({
                        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                        "params": {"name": wtool, "arguments": {"command": "id"}},
                    })
                    assert resp is not None
                    self.assertTrue(resp["result"]["isError"])
                    self.assertIn("只读模式", resp["result"]["content"][0]["text"])

                # Default McpServer must fail closed to read-only (never assume writable); non-bool raises ValueError.
                default_srv = remote_mcp_bridge.McpServer(bridge)
                default_names = {t["name"] for t in default_srv.listed_tools()}
                self.assertEqual(default_names, set(remote_mcp_bridge.READ_ONLY_TOOLS))
                with self.assertRaises(ValueError):
                    remote_mcp_bridge.McpServer(bridge, read_only="false")  # type: ignore[arg-type]

                # Missing or non-bool read_only in remote-exec.json must be rejected by parse_config & main().
                key_file = Path(td) / "relay.key"
                key_file.write_text("fake-key", encoding="utf-8")
                base_cfg = {
                    "relay_url": "http://127.0.0.1:1/openapi",
                    "key_file": str(key_file),
                    "node": "rubrics",
                    "pull_dir": td,
                }
                for bad_exec_cfg in (
                    dict(base_cfg),
                    {**base_cfg, "read_only": None},
                    {**base_cfg, "read_only": "false"},
                    {**base_cfg, "read_only": 0},
                ):
                    with self.assertRaises(ValueError):
                        remote_mcp_bridge.parse_config(bad_exec_cfg)

                cfg_missing_ro = Path(td) / "exec_missing_ro.json"
                cfg_missing_ro.write_text(json.dumps(base_cfg), encoding="utf-8")
                proc = subprocess.run(
                    [sys.executable, "-I", "-B", str(Path(remote_mcp_bridge.__file__).resolve()), str(cfg_missing_ro)],
                    input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(proc.stdout.strip(), "")
                self.assertIn("read_only", proc.stderr)
            finally:
                bridge.close()

    def test_write_four_uncertain_cases_preserve_call_id_and_never_resubmit(self) -> None:
        hits: dict[str, int] = {}
        mode = {"kind": "submit_502"}
        accepts = 0
        lock = threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args) -> None:
                pass

            def _send(self, code: int, body: dict) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                data = json.loads((self.rfile.read(length) if length else b"{}").decode("utf-8"))
                kind = mode["kind"]
                if self.path.endswith("/cancel"):
                    hits["cancel"] = hits.get("cancel", 0) + 1
                    if kind == "timeout_cancel_fail":
                        self._send(500, {"error": "cancel boom"})
                        return
                    self._send(200, {"ok": True})
                    return

                tool = str(data.get("tool") or "")
                hits[tool] = hits.get(tool, 0) + 1
                if kind == "submit_502":
                    if tool == "win_read" and hits[tool] >= 2:
                        self._send(200, {"call_id": "cid-read-ok"})
                        return
                    self._send(502, {"error": "bad gateway"})
                    return
                if kind == "missing_call_id":
                    self._send(200, {"ok": True})
                    return
                if kind == "result_502":
                    self._send(200, {"call_id": "cid-res-502"})
                    return
                if kind == "timeout_cancel_fail":
                    self._send(200, {"call_id": "cid-timeout-99"})
                    return
                if kind == "result_expired":
                    self._send(200, {"call_id": f"cid-exp-{tool}"})
                    return
                if kind == "result_cancelled":
                    self._send(200, {"call_id": f"cid-can-{tool}"})
                    return
                if kind == "400":
                    self._send(400, {"error": "invalid"})
                    return
                self._send(200, {"call_id": f"cid-{hits[tool]}"})

            def do_GET(self) -> None:
                kind = mode["kind"]
                if kind == "result_502":
                    self._send(502, {"error": "result proxy lost"})
                    return
                if kind == "timeout_cancel_fail":
                    self._send(200, {"status": "running"})
                    return
                if kind == "result_expired":
                    self._send(200, {"status": "expired", "error": "record expired"})
                    return
                if kind == "result_cancelled":
                    self._send(200, {"status": "cancelled", "error": "cancelled while running"})
                    return
                self._send(200, {"status": "done", "result": {"ok": True}})

        class CountingSrv(_ThreadedHTTPServer):
            def get_request(self):
                nonlocal accepts
                req = super().get_request()
                with lock:
                    accepts += 1
                return req

        srv = CountingSrv(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        with tempfile.TemporaryDirectory() as td:
            bridge = remote_mcp_bridge.RelayBridge(f"http://127.0.0.1:{port}/openapi", "fake-key", "rubrics", Path(td))
            mcp = remote_mcp_bridge.McpServer(bridge, read_only=False)
            try:
                # Case 1: Submit 502/drop -> uncertain, strictly 1 submit; read tool retries.
                mode["kind"] = "submit_502"
                for wtool in ("win_write", "win_edit", "win_exec"):
                    with self.assertRaises(remote_mcp_bridge.UncertainWriteError) as ctx:
                        bridge.invoke_remote(wtool, {"command": "echo hi"})
                    self.assertIn("[uncertain]", str(ctx.exception))
                    self.assertEqual(hits[wtool], 1)
                self.assertTrue(bridge.invoke_remote("win_read", {"path": "a.py"})["ok"])
                self.assertEqual(hits["win_read"], 2)

                # Case 2: Missing call_id on write -> uncertain, strictly 1 submit.
                hits.clear()
                mode["kind"] = "missing_call_id"
                with self.assertRaises(remote_mcp_bridge.UncertainWriteError) as ctx:
                    bridge.invoke_remote("win_write", {"path": "a.py", "content": "x"})
                self.assertIn("[uncertain]", str(ctx.exception))
                self.assertEqual(hits["win_write"], 1)

                # Case 3: GET /result fails after write submit -> uncertain with call_id, strictly 1 submit.
                hits.clear()
                mode["kind"] = "result_502"
                resp = mcp.call_tool({"name": "win_edit", "arguments": {"path": "a.py", "target": "1", "replacement": "2"}})
                self.assertTrue(resp["isError"])
                msg = resp["content"][0]["text"]
                self.assertIn("[uncertain]", msg)
                self.assertIn("cid-res-502", msg)
                self.assertEqual(hits["win_edit"], 1)

                # Case 4: Timeout + cancel failure -> uncertain with call_id, strictly 1 submit.
                hits.clear()
                mode["kind"] = "timeout_cancel_fail"
                post_submit_calls = 0

                def fake_monotonic() -> float:
                    nonlocal post_submit_calls
                    if hits.get("win_exec", 0) == 0:
                        return 0.0
                    post_submit_calls += 1
                    # KeepAlivePool._release() calls monotonic once, then invoke_remote sets deadline,
                    # then the while loop computes rem = deadline - monotonic().
                    return 10.0 if post_submit_calls <= 2 else 10000.0

                with mock.patch.object(remote_mcp_bridge.time, "monotonic", side_effect=fake_monotonic):
                    with self.assertRaises(remote_mcp_bridge.UncertainWriteError) as ctx:
                        bridge.invoke_remote("win_exec", {"command": "sleep 10"}, total_timeout=1.0)
                self.assertIn("[uncertain]", str(ctx.exception))
                self.assertIn("cid-timeout-99", str(ctx.exception))
                self.assertIn("取消请求失败", str(ctx.exception))
                self.assertEqual(hits["win_exec"], 1)

                # Case 5 & 6: Relay returns expired or cancelled -> uncertain with call_id, strictly 1 submit.
                for kind, prefix, token in (
                    ("result_expired", "cid-exp-", "expired"),
                    ("result_cancelled", "cid-can-", "cancelled"),
                ):
                    hits.clear()
                    mode["kind"] = kind
                    for wtool in ("win_write", "win_edit", "win_exec"):
                        resp = mcp.call_tool({"name": wtool, "arguments": {"path": "a.py", "command": "echo hi"}})
                        self.assertTrue(resp["isError"])
                        msg = resp["content"][0]["text"]
                        self.assertIn("[uncertain]", msg)
                        self.assertIn(f"{prefix}{wtool}", msg)
                        self.assertIn(token, msg)
                        self.assertIn("只读核查", msg)
                        self.assertEqual(hits[wtool], 1)
                    # Read-only tool stays ordinary RuntimeError (not UncertainWriteError).
                    with self.assertRaises(RuntimeError) as rctx:
                        bridge.invoke_remote("win_read", {"path": "a.py"})
                    self.assertNotIsInstance(rctx.exception, remote_mcp_bridge.UncertainWriteError)

                # Explicit 400 rejection -> NOT UncertainWriteError, strictly 1 submit.
                hits.clear()
                mode["kind"] = "400"
                with self.assertRaises(RuntimeError) as ctx:
                    bridge.invoke_remote("win_write", {"path": "a", "content": "b"})
                self.assertNotIsInstance(ctx.exception, remote_mcp_bridge.UncertainWriteError)
                self.assertEqual(hits["win_write"], 1)

                # Keep-Alive reuse across 10 calls (20 HTTP requests).
                mode["kind"] = "ok"
                accepts_before = accepts
                for _ in range(10):
                    self.assertTrue(bridge.invoke_remote("win_info", {})["ok"])
                self.assertLessEqual(accepts - accepts_before, 2)
            finally:
                bridge.close()
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
