"""Tests for cross-platform remote-execution P0 hardening (MCP isolation, platform-neutral wording, web_switch workdir)."""
from __future__ import annotations

import http.server
import json
import os
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import runs as app_runs
from covey.app import web_switch
from covey.backends.agy import bridge as agy_bridge
from covey.backends.claude import argv as claude_argv
from covey.backends.claude import bridge as claude_bridge
from covey.backends.codex import remote_exec as codex_remote_exec
from covey.core import exec_targets, remote_mcp_bridge
from covey.core.harness import BridgeContext


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _make_ctx(state_dir: Path, workdir: Path, *, topic_id: str = "t-hardening", options: dict | None = None):
    topic_dir = state_dir / "topics" / topic_id
    topic_dir.mkdir(parents=True, exist_ok=True)
    return BridgeContext(
        profile="covey",
        default_workdir=workdir,
        workdir=workdir,
        state_dir=state_dir,
        sessions_dir=state_dir / "sessions",
        model="",
        effort="",
        timeout=60,
        backend_cmd=["agy"],
        skip_permissions=True,
        topic_id=topic_id,
        workspace_name="remote-ws",
        history_path=topic_dir / "history.jsonl",
        session_path=topic_dir / "session_id",
        options=dict(options or {}),
    )


class RemoteExecHardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workdir = self.root / "placeholder-mac"
        self.workdir.mkdir()
        self.state_dir = self.root / "state"
        self.state_dir.mkdir()
        self.key_file = self.root / "relay.key"
        self.key_file.write_text("fake-relay-key", encoding="utf-8")
        self.cfg_file = self.root / "exec_targets.json"
        self.cfg_file.write_text(json.dumps({
            "mac": {
                "workdir": str(self.workdir),
                "node": "mac",
                "relay_url": "http://127.0.0.1:19999/openapi",
                "key_file": str(self.key_file),
                "remote_root": "/Users/user/repos/sample",
                "harnesses": ["agy", "claude", "codex"],
            }
        }), encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_filter_remote_mcp_servers_drops_browser_and_plugins(self) -> None:
        raw = {
            "covey_bridge": {"command": "python3", "args": ["bridge.py"]},
            "bridge_browser": {"command": "python3", "args": ["browser.py"]},
            "browser_cdp": {"command": "python3", "args": ["cdp.py"]},
            "plugin_demo": {"command": "python3", "args": ["plugin.py"]},
            "plugin:custom": {"command": "python3", "args": ["plugin2.py"]},
        }
        kept = exec_targets.filter_remote_mcp_servers(raw)
        self.assertEqual(set(kept.keys()), {"covey_bridge"})

    def test_is_remote_workdir_fails_closed_on_corrupt_config(self) -> None:
        other = self.root / "local-repo"
        other.mkdir()
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False):
            self.assertTrue(exec_targets.is_remote_workdir(self.workdir))
            self.assertFalse(exec_targets.is_remote_workdir(other))

        corrupt = self.root / "corrupt.json"
        corrupt.write_text("{broken", encoding="utf-8")
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(corrupt)}, clear=False):
            self.assertTrue(exec_targets.is_remote_workdir(other))

        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": "0"}, clear=False):
            self.assertFalse(exec_targets.is_remote_workdir(self.workdir))

    def test_agy_and_claude_strip_browser_plugin_mcp_and_keep_placeholder_clean(self) -> None:
        real_home = self.root / "real-home"
        for sub in ("plugins", "skills", "rules"):
            (real_home / ".gemini" / "config" / sub).mkdir(parents=True)
            (real_home / ".gemini" / "config" / sub / "leak.txt").write_text("host", encoding="utf-8")
        (real_home / ".gemini" / "config" / "mcp_config.json").write_text(
            json.dumps({"mcpServers": {"owner_secret": {"command": "echo"}}}),
            encoding="utf-8",
        )
        ctx = _make_ctx(
            self.state_dir,
            self.workdir,
            options={
                "mcp_config": {
                    "mcpServers": {
                        "covey_bridge": {"command": "python3", "args": ["b.py"]},
                        "bridge_browser": {"command": "python3", "args": ["browser.py"]},
                        "plugin_extra": {"command": "python3", "args": ["plugin.py"]},
                    }
                }
            },
        )
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False), \
             mock.patch.object(Path, "home", return_value=real_home):
            # Antigravity remote_env
            homes = agy_bridge.Homes(ctx, rules="规则", checkpoint_path=str(self.state_dir / "cp.json"))
            try:
                env = homes.env({"HOME": str(real_home)})
                cfg_dir = Path(env["HOME"]) / ".gemini" / "config"
                mcp_cfg = json.loads((cfg_dir / "mcp_config.json").read_text(encoding="utf-8"))
                self.assertEqual(set(mcp_cfg["mcpServers"].keys()), {"win_exec", "covey_bridge"})
                guard_cfg = json.loads((cfg_dir / "remote-guard.json").read_text(encoding="utf-8"))
                self.assertEqual(set(guard_cfg["allow_mcp_servers"]), {"win_exec", "covey_bridge"})
                for forbidden in ("plugins", "skills", "rules"):
                    self.assertFalse((cfg_dir / forbidden).exists(), f"{forbidden} must not leak into remote home")
            finally:
                homes.close()

            # Claude RemoteTurnFiles
            target = exec_targets.match(self.workdir)
            self.assertIsNotNone(target)
            with claude_argv.RemoteTurnFiles(ctx, target, checkpoint_path=str(self.state_dir / "cp.json")) as rf:
                self.assertEqual(set(rf.mcp_config()["mcpServers"].keys()), {"win_exec", "covey_bridge"})
                guard_cfg = json.loads(rf.guard_cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(set(guard_cfg["allow_mcp_servers"]), {"win_exec", "covey_bridge"})

            # Placeholder directory stays completely empty (no plugin skills or artifacts written there).
            self.assertEqual(list(self.workdir.iterdir()), [])

    def test_codex_prompt_and_remote_wording_are_platform_neutral(self) -> None:
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False):
            target = exec_targets.match(self.workdir)
            self.assertIsNotNone(target)
            assert target is not None
            inst = codex_remote_exec.remote_developer_instructions(target, read_only=False)
            self.assertIn("主控节点", inst)
            self.assertNotIn("Mac 主节点", inst)
            self.assertNotIn("Mac 本机", inst)

        exec_tool = next(t for t in remote_mcp_bridge.TOOLS if t["name"] == "win_exec")
        self.assertIn("macOS", exec_tool["description"])
        shell_enum = exec_tool["inputSchema"]["properties"]["shell"]["enum"]
        for sh in ("auto", "zsh", "bash", "sh", "powershell", "cmd"):
            self.assertIn(sh, shell_enum)

        # Offline probe message must not hardcode win_agent.py
        payload = {"ok": True, "nodes": [{"node": "mac", "online": False, "age_sec": 120}]}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                pass

            def do_GET(self) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _ThreadedHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            t = exec_targets.ExecTarget(
                name="mac",
                workdir=self.workdir,
                node="mac",
                relay_url=f"http://127.0.0.1:{port}/openapi",
                key_file=self.key_file,
            )
            ok, reason = exec_targets.probe_online(t)
            self.assertFalse(ok)
            self.assertNotIn("win_agent.py", reason)
            self.assertIn("远端执行端", reason)

            payload["nodes"] = []
            ok2, reason2 = exec_targets.probe_online(t)
            self.assertFalse(ok2)
            self.assertNotIn("win_agent.py", reason2)
            self.assertIn("远端执行端", reason2)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_runs_repo_note_skips_remote_placeholder_workdir(self) -> None:
        ctx = _make_ctx(self.state_dir, self.workdir)
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False), \
             mock.patch("covey.app.runs.repo_peers.note", return_value="other topic") as note_mock:
            self.assertEqual(app_runs.Runs._repo_note(ctx, SimpleNamespace()), "")
            note_mock.assert_not_called()

    def test_web_switch_passes_workdir_for_remote_claude_capabilities(self) -> None:
        captured_ctxs: list = []
        backend = claude_bridge.ClaudeBackend()
        fake_app = SimpleNamespace(
            spec=SimpleNamespace(name="claude", title="Claude Code"),
            backend=backend,
            harness=SimpleNamespace(context=SimpleNamespace(default_workdir=self.root)),
            default_workdir=self.root,
        )
        topic = {
            "harness_id": "claude",
            "model": "claude-opus",
            "effort": "high",
            "work_mode": "",
            "workspace_name": "mac",
            "workdir": str(self.workdir),
            "binding_revision": 1,
        }
        target = SimpleNamespace(topic_id="t-web-remote")
        env = SimpleNamespace(
            state_dir=str(self.state_dir),
            profile="covey",
            topics=SimpleNamespace(
                apps={"claude": fake_app},
                target=lambda state, tid, chat: (fake_app, target, topic),
            ),
            runtime=SimpleNamespace(log=lambda msg: None),
        )

        def spy_available_models(topics, ctx):
            captured_ctxs.append(ctx)
            return {
                "claude:claude-opus": {
                    "harness": "claude",
                    "model": "claude-opus",
                    "title": "Claude Code",
                    "label": "Claude · opus",
                    "levels": ["high"],
                    "default": "high",
                }
            }

        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False), \
             mock.patch("covey.app.lead_harness.target", return_value=None), \
             mock.patch("covey.app.web_launch.base_app", return_value=("claude", fake_app)), \
             mock.patch("covey.app.launch_models.available_models", side_effect=spy_available_models), \
             mock.patch("covey.app.web_launch.model_choice", return_value=("claude", "claude:claude-opus", {"label": "Claude · opus"}, "high", "", False)):
            with self.assertRaises(ValueError) as exc_ctx:
                web_switch.switch(
                    env, "op-1", "oc_chat", "t-web-remote",
                    {"model": "claude:claude-opus", "effort": "high", "workspace": "mac", "run_mode": "direct"},
                )
            self.assertIn("配置没有变化", str(exc_ctx.exception))
            self.assertEqual(len(captured_ctxs), 1)
            self.assertEqual(captured_ctxs[0].workdir, str(self.workdir))
            # Passing topic's workdir makes Claude capabilities hide rewind for remote exec targets.
            self.assertFalse(backend.capabilities(captured_ctxs[0]).rewind)


if __name__ == "__main__":
    unittest.main()
