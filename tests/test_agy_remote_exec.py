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
from covey.backends.agy import remote_guard_hook, remote_mcp_bridge
from covey.core import exec_targets
from covey.core.harness import BridgeContext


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
                "remote_root": "/mnt/data/sample",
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
            self.assertEqual(found.node, "rubrics")
            self.assertEqual(found.relay_url, "http://127.0.0.1:18765/openapi")
            self.assertEqual(found.key_file, self.key_file.resolve())
            self.assertEqual(found.remote_root, "/mnt/data/sample")

            other = self.root / "other-dir"
            other.mkdir()
            self.assertIsNone(exec_targets.match(other))

        env_path = {"COVEY_EXEC_TARGETS": str(self.cfg_file)}
        self.assertIsNotNone(exec_targets.match(self.workdir, env_path))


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
                "remote_root": "/mnt/bn/sample",
            }
        }), encoding="utf-8")

        try:
            with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(cfg_file)}, clear=False):
                ctx = _make_ctx(self.state_dir, self.workdir)
                backend = agy_bridge.AntigravityBackend()

                refused = backend.start_refusal(ctx)
                self.assertIsNotNone(refused)
                assert refused is not None
                self.assertEqual(refused[0], "workdir_missing")
                self.assertIn("离线", refused[1])
                self.assertIn("5 分钟前", refused[1])

                state["payload"] = {"ok": True, "nodes": [{"node": "rubrics", "online": True, "age_sec": 2}]}
                self.assertIsNone(backend.start_refusal(ctx))

                state["payload"] = {"ok": True, "nodes": []}
                refused2 = backend.start_refusal(ctx)
                self.assertIsNotNone(refused2)
                assert refused2 is not None
                self.assertIn("尚未上线", refused2[1])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_homes_injects_isolated_mcp_guard_hook_and_command_deny(self) -> None:
        cfg_file = self.root / "exec_targets.json"
        cfg_file.write_text(json.dumps({
            "rubrics": {
                "workdir": str(self.workdir),
                "node": "rubrics",
                "relay_url": "http://127.0.0.1:19999/openapi",
                "key_file": str(self.key_file),
                "remote_root": "/mnt/bn/sample",
            }
        }), encoding="utf-8")
        cp_path = str(self.state_dir / "checkpoints" / "turn-1.json")

        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(cfg_file)}, clear=False), \
             mock.patch.object(Path, "home", return_value=self.real_home):
            ctx = _make_ctx(
                self.state_dir,
                self.workdir,
                topic_id="t289",
                options={"mcp_config": {"mcpServers": {"covey_bridge": {"command": "python3", "args": ["-c", "pass"]}}}},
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

                # Isolated MCP: has win_exec + covey_bridge, does NOT inherit owner_secret_mcp or plugins.
                mcp_cfg = json.loads((cfg_dir / "mcp_config.json").read_text(encoding="utf-8"))
                self.assertIn("win_exec", mcp_cfg["mcpServers"])
                self.assertIn("covey_bridge", mcp_cfg["mcpServers"])
                self.assertNotIn("owner_secret_mcp", mcp_cfg["mcpServers"])
                self.assertFalse((cfg_dir / "plugins").exists())

                # Guard hook and 0600 private JSON configs written.
                hooks = json.loads((cfg_dir / "hooks.json").read_text(encoding="utf-8"))
                self.assertIn(remote_guard_hook.HOOK_NAME, hooks)
                for fname in ("remote-exec.json", "remote-guard.json"):
                    fpath = cfg_dir / fname
                    self.assertTrue(fpath.is_file())
                    self.assertEqual(stat.S_IMODE(fpath.stat().st_mode), 0o600)

                guard_cfg = json.loads((cfg_dir / "remote-guard.json").read_text(encoding="utf-8"))
                self.assertEqual(guard_cfg["node"], "rubrics")
                self.assertIn(cp_path, guard_cfg["allow_write_files"])
                self.assertIn(str(self.state_dir / "topics" / "t289" / agy_bridge.CONTEXT_FILE),
                              guard_cfg["allow_read_files"])

                rules_text = (priv / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
                self.assertIn("远端节点 `rubrics`", rules_text)
                self.assertIn("/mnt/bn/sample", rules_text)
            finally:
                homes.close()


class RemoteGuardHookTest(unittest.TestCase):
    def test_whitelist_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cp = root / "checkpoints" / "cp.json"
            turn_ctx = root / "topics" / "t1" / "agy-turn.md"
            pull_dir = root / "pulled"
            schema_dir = root / "mcp" / "win_exec"
            cfg = {
                "node": "rubrics",
                "allow_mcp_servers": ["win_exec"],
                "allow_read_dirs": [str(pull_dir), str(schema_dir)],
                "allow_read_files": [str(turn_ctx), str(cp)],
                "allow_write_files": [str(cp)],
            }
            # Allowed cases
            self.assertEqual(
                remote_guard_hook.decide({"toolCall": {"name": "call_mcp_tool", "arguments": {"ServerName": "win_exec"}}}, cfg)["decision"],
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
            # Denied cases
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
            # Fail-closed on invalid input
            self.assertEqual(remote_guard_hook.decide(None, cfg)["decision"], "deny")
            self.assertEqual(remote_guard_hook.decide({"toolCall": {"name": "win_info"}}, None)["decision"], "deny")

            # Real subprocess execution via python -I -B <hook> <cfg_file>
            cfg_file = root / "guard.json"
            cfg_file.write_text(json.dumps(cfg), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-I", "-B", str(Path(remote_guard_hook.__file__).resolve()), str(cfg_file)],
                input=json.dumps({"toolCall": {"name": "write_file", "arguments": {"Path": "/tmp/should_block.txt"}}}),
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertEqual(json.loads(proc.stdout)["decision"], "deny")


class RemoteMcpBridgeSafetyAndReuseTest(unittest.TestCase):
    def test_write_never_retries_read_retries_and_keep_alive_reuses_socket(self) -> None:
        hits: dict[str, int] = {}
        mode = {"kind": "502"}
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
                tool = str(data.get("tool") or "")
                hits[tool] = hits.get(tool, 0) + 1
                kind = mode["kind"]
                if kind == "502":
                    if tool == "win_read" and hits[tool] >= 2:
                        self._send(200, {"call_id": "cid-ok"})
                        return
                    self._send(502, {"error": "bad gateway"})
                    return
                if kind == "400":
                    self._send(400, {"error": "invalid"})
                    return
                self._send(200, {"call_id": f"cid-{hits[tool]}"})

            def do_GET(self) -> None:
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
            try:
                for wtool in ("win_write", "win_edit", "win_exec"):
                    with self.assertRaises(remote_mcp_bridge.UncertainWriteError) as ctx:
                        bridge.invoke_remote(wtool, {"command": "echo hi"})
                    self.assertIn("[uncertain]", str(ctx.exception))
                    self.assertEqual(hits[wtool], 1)

                res = bridge.invoke_remote("win_read", {"path": "a.py"})
                self.assertTrue(res["ok"])
                self.assertEqual(hits["win_read"], 2)

                hits.clear()
                mode["kind"] = "400"
                with self.assertRaises(RuntimeError) as ctx:
                    bridge.invoke_remote("win_write", {"path": "a", "content": "b"})
                self.assertNotIsInstance(ctx.exception, remote_mcp_bridge.UncertainWriteError)
                self.assertEqual(hits["win_write"], 1)

                # Verify Keep-Alive connection reuse across 10 sequential calls (20 HTTP requests).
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
