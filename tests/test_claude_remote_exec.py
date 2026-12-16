"""Tests for Claude Code remote-execution workspace targets (core/exec_targets.py + core/remote_mcp_bridge.py + backends/claude)."""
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

from covey.app import launch as app_launch
from covey.app import rewind as app_rewind
from covey.backends.agy import remote_mcp_bridge as agy_remote_bridge
from covey.backends.claude import argv as claude_argv
from covey.backends.claude import bridge as claude_bridge
from covey.backends.claude import remote_guard_hook, rewind as claude_rewind, runtime as claude_runtime
from covey.cards import launch_config
from covey.core import exec_targets, remote_mcp_bridge
from covey.core.harness import (
    BridgeContext,
    CONSULT,
    LEAD,
    LOOK,
    PROXY,
    READ,
    RunInputs,
    RunRequest,
    TOOL_LIMIT,
)


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _make_ctx(
    state_dir: Path,
    workdir: Path,
    *,
    topic_id: str = "t-claude-remote",
    model: str = "claude-sonnet-4",
    options: dict | None = None,
) -> BridgeContext:
    topic_dir = state_dir / "topics" / topic_id
    topic_dir.mkdir(parents=True, exist_ok=True)
    return BridgeContext(
        profile=None,
        workspace_name="build-box",
        default_workdir=workdir,
        workdir=workdir,
        state_dir=state_dir,
        history_path=topic_dir / "history.jsonl",
        session_path=topic_dir / "claude_session_id",
        sessions_dir=state_dir / "sessions",
        model=model,
        effort="high",
        timeout=0,
        backend_cmd=["claude"],
        skip_permissions=True,
        options=dict(options or {}),
        topic_id=topic_id,
    )


def _flag_value(argv: list[str], flag: str) -> str:
    idx = argv.index(flag)
    return argv[idx + 1]


class ClaudeRemoteExecCoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_home = self.root / "data"
        self.data_home.mkdir()
        self.state_dir = self.root / "state"
        self.state_dir.mkdir()
        self.workdir = self.root / "remote-ws" / "build-box"
        self.workdir.mkdir(parents=True)
        self.local_workdir = self.root / "local-ws"
        self.local_workdir.mkdir(parents=True)
        self.key_file = self.data_home / "relay.key"
        self.key_file.write_text("fake-test-relay-key-claude\n", encoding="utf-8")
        self.web_json = self.data_home / "web.json"
        self.web_json.write_text(json.dumps({
            "base_url": "http://127.0.0.1:18765/openapi",
            "key_file": "relay.key",
        }), encoding="utf-8")
        self.cfg_file = self.data_home / "exec_targets.json"
        self.cfg_file.write_text(json.dumps({
            "build-box": {
                "workdir": str(self.workdir),
                "node": "build-box",
                "relay_config": str(self.web_json),
                "remote_root": "/workspace/sample-project",
                "timeout_seconds": 420,
            }
        }), encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_core_bridge_extraction_and_agy_compat_reexport(self) -> None:
        self.assertIs(agy_remote_bridge.KeepAlivePool, remote_mcp_bridge.KeepAlivePool)
        self.assertIs(agy_remote_bridge.McpServer, remote_mcp_bridge.McpServer)
        self.assertIs(agy_remote_bridge.UncertainWriteError, remote_mcp_bridge.UncertainWriteError)
        self.assertTrue(claude_argv.REMOTE_MCP_BRIDGE.is_file())
        self.assertEqual(claude_argv.REMOTE_MCP_BRIDGE.resolve(), Path(remote_mcp_bridge.__file__).resolve())

    def test_supported_harnesses_default_and_per_target_intersection(self) -> None:
        self.assertEqual(exec_targets.supported_harnesses(), ("agy", "claude", "codex"))
        cfg = self.data_home / "per_target.json"
        cfg.write_text(json.dumps({
            "all": {"workdir": str(self.workdir), "node": "n1", "relay_config": str(self.web_json)},
            "agy_only": {
                "workdir": str(self.local_workdir), "node": "n2", "relay_config": str(self.web_json),
                "harnesses": ["agy", "pi"],
            },
        }), encoding="utf-8")
        loaded = exec_targets.load({"COVEY_EXEC_TARGETS": str(cfg)})
        self.assertEqual(exec_targets.supported_harnesses(loaded["all"]), ("agy", "claude", "codex"))
        self.assertEqual(exec_targets.supported_harnesses(loaded["agy_only"]), ("agy",))

    def test_switch_off_regression_leaves_claude_argv_env_and_capabilities_unchanged(self) -> None:
        backend = claude_bridge.ClaudeBackend()
        ctx = _make_ctx(self.state_dir, self.workdir)
        base_env = {"PATH": "/usr/bin:/bin", "HOME": str(self.root)}
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.data_home)}, clear=False):
            os.environ.pop("COVEY_EXEC_TARGETS", None)
            os.environ.pop("LARK_BRIDGE_EXEC_TARGETS", None)
            argv_unset = claude_argv.stream_argv(backend, ctx)
            env_unset = claude_argv.turn_env(ctx, base_env)
            caps_unset = backend.capabilities(ctx)
            child_unset = backend.child_env(ctx)
            refusal_unset = backend.start_refusal(ctx)

        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.data_home), "COVEY_EXEC_TARGETS": "0"}, clear=False):
            os.environ.pop("LARK_BRIDGE_EXEC_TARGETS", None)
            self.assertEqual(claude_argv.stream_argv(backend, ctx), argv_unset)
            self.assertEqual(claude_argv.turn_env(ctx, base_env), env_unset)
            self.assertEqual(backend.capabilities(ctx), caps_unset)
            child_zero = {k: v for k, v in backend.child_env(ctx).items() if k != "COVEY_EXEC_TARGETS"}
            self.assertEqual(child_zero, child_unset)
            self.assertEqual(backend.start_refusal(ctx), refusal_unset)

        self.assertNotIn("--strict-mcp-config", argv_unset)
        self.assertNotIn("--tools", argv_unset)
        self.assertNotIn(claude_argv.MCP_TOOL_TIMEOUT, env_unset)
        self.assertNotIn(claude_argv.NO_AUTO_MEMORY, env_unset)
        self.assertTrue(caps_unset.rewind)
        self.assertEqual(child_unset.get(claude_rewind.FILE_CHECKPOINTS_ENV), "1")
        self.assertIsNone(refusal_unset)

    def test_remote_turn_mounts_strict_mcp_strips_local_tools_and_merges_redaction_settings(self) -> None:
        backend = claude_bridge.ClaudeBackend()
        checkpoint = str(self.state_dir / "checkpoints" / "job-1.json")
        ctx = _make_ctx(
            self.state_dir,
            self.workdir,
            options={
                "mcp_config": {"mcpServers": {"bridge": {"command": "python3", "args": ["bridge.py"]}}},
            },
        )
        fake_redaction = {"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:9999"}}
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False), \
             mock.patch.object(claude_argv.redaction, "settings", return_value=dict(fake_redaction)):
            with claude_argv.remote_turn_files(ctx, checkpoint_path=checkpoint) as (target, remote_files):
                self.assertIsNotNone(target)
                self.assertIsNotNone(remote_files)
                assert remote_files is not None and remote_files.dir is not None
                assert remote_files.exec_cfg_path is not None and remote_files.guard_cfg_path is not None

                dir_mode = stat.S_IMODE(remote_files.dir.stat().st_mode)
                exec_mode = stat.S_IMODE(remote_files.exec_cfg_path.stat().st_mode)
                guard_mode = stat.S_IMODE(remote_files.guard_cfg_path.stat().st_mode)
                self.assertEqual(dir_mode, 0o700)
                self.assertEqual(exec_mode, 0o600)
                self.assertEqual(guard_mode, 0o600)

                exec_cfg = json.loads(remote_files.exec_cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(exec_cfg["node"], "build-box")
                self.assertIs(exec_cfg["read_only"], False)

                guard_cfg = json.loads(remote_files.guard_cfg_path.read_text(encoding="utf-8"))
                self.assertIs(guard_cfg["read_only"], False)
                self.assertEqual(guard_cfg["allow_mcp_servers"], ["win_exec", "bridge"])
                self.assertIn(str(ctx.session_path.parent / claude_argv.CONTEXT_FILE), guard_cfg["allow_read_files"])
                self.assertIn(checkpoint, guard_cfg["allow_read_files"])
                self.assertEqual(guard_cfg["allow_write_files"], [checkpoint])

                argv = claude_argv.stream_argv(backend, ctx, remote_files=remote_files)
                self.assertIn("--strict-mcp-config", argv)
                mcp_json = json.loads(_flag_value(argv, "--mcp-config"))
                self.assertEqual(set(mcp_json["mcpServers"].keys()), {"bridge", "win_exec"})
                self.assertIn(str(Path(remote_mcp_bridge.__file__).resolve()), mcp_json["mcpServers"]["win_exec"]["args"])
                allowed = set(_flag_value(argv, "--allowedTools").split(","))
                self.assertEqual(allowed, {"mcp__bridge", "mcp__win_exec"})
                self.assertEqual(_flag_value(argv, "--tools"), "Read,Write,AskUserQuestion")
                self.assertNotIn("--agents", argv)

                settings = json.loads(_flag_value(argv, "--settings"))
                self.assertEqual(settings["env"], fake_redaction["env"])
                self.assertEqual(settings["hooks"]["PreToolUse"][0]["matcher"], ".*")
                hook_cmd = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
                self.assertIn("remote_guard_hook.py", hook_cmd)

                tenv = claude_argv.turn_env(ctx, {"PATH": "/usr/bin"}, remote_target=target)
                self.assertEqual(tenv["ENABLE_TOOL_SEARCH"], "false")
                self.assertEqual(tenv[claude_argv.NO_AUTO_MEMORY], "1")
                self.assertEqual(tenv[claude_argv.MCP_TOOL_TIMEOUT], "420000")

                tmp_dir = remote_files.dir
            self.assertFalse(tmp_dir.exists())

    def test_remote_guard_allows_current_topic_handoff_read_only_and_blocks_write_or_other_topics(self) -> None:
        checkpoint = str(self.state_dir / "checkpoints" / "handoff-rw.json")
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False):
            ctx = _make_ctx(self.state_dir, self.workdir, topic_id="topic-a")
            topic_dir = Path(ctx.session_path).parent
            handoff_dir = topic_dir / "handoff"
            handoff_dir.mkdir(parents=True, exist_ok=True)
            transcript = handoff_dir / "transcript-r2.md"
            summary = handoff_dir / "summary-r2.md"
            other_transcript = self.state_dir / "topics" / "topic-b" / "handoff" / "transcript-r2.md"
            other_host_file = self.root / "secret.txt"
            with claude_argv.remote_turn_files(ctx, checkpoint_path=checkpoint) as (target, remote_files):
                self.assertIsNotNone(target)
                assert remote_files is not None and remote_files.guard_cfg_path is not None
                guard_cfg = json.loads(remote_files.guard_cfg_path.read_text(encoding="utf-8"))
                self.assertIn(str(handoff_dir), guard_cfg["allow_read_dirs"])
                self.assertNotIn(str(transcript), guard_cfg["allow_write_files"])
                self.assertNotIn(str(handoff_dir), guard_cfg["allow_write_files"])

                # Positive: Read current topic's handoff files is allowed.
                self.assertEqual(
                    remote_guard_hook.refusal({"tool_name": "Read", "tool_input": {"file_path": str(transcript)}}, guard_cfg),
                    "",
                )
                self.assertEqual(
                    remote_guard_hook.refusal({"tool_name": "Read", "tool_input": {"file_path": str(summary)}}, guard_cfg),
                    "",
                )
                # Negative: Reading other topics' handoff or arbitrary host files is refused.
                self.assertNotEqual(
                    remote_guard_hook.refusal({"tool_name": "Read", "tool_input": {"file_path": str(other_transcript)}}, guard_cfg),
                    "",
                )
                self.assertNotEqual(
                    remote_guard_hook.refusal({"tool_name": "Read", "tool_input": {"file_path": str(other_host_file)}}, guard_cfg),
                    "",
                )
                # Negative: Writing into current topic's handoff directory is strictly refused.
                self.assertNotEqual(
                    remote_guard_hook.refusal(
                        {"tool_name": "Write", "tool_input": {"file_path": str(transcript), "content": "x"}},
                        guard_cfg,
                    ),
                    "",
                )

    def test_read_lead_and_look_remote_turns_enforce_read_only_and_consult_skips_remote(self) -> None:
        backend = claude_bridge.ClaudeBackend()
        checkpoint = str(self.state_dir / "checkpoints" / "ro.json")
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False):
            for limit in (READ, LEAD, LOOK):
                ctx = _make_ctx(self.state_dir, self.workdir, options={TOOL_LIMIT: limit})
                with claude_argv.remote_turn_files(ctx, checkpoint_path=checkpoint) as (target, remote_files):
                    self.assertIsNotNone(target)
                    assert remote_files is not None and remote_files.exec_cfg_path and remote_files.guard_cfg_path
                    self.assertTrue(remote_files.read_only)
                    exec_cfg = json.loads(remote_files.exec_cfg_path.read_text(encoding="utf-8"))
                    guard_cfg = json.loads(remote_files.guard_cfg_path.read_text(encoding="utf-8"))
                    self.assertIs(exec_cfg["read_only"], True)
                    self.assertIs(guard_cfg["read_only"], True)
                    self.assertEqual(guard_cfg["allow_write_files"], [])
                    argv = claude_argv.stream_argv(backend, ctx, remote_files=remote_files)
                    self.assertEqual(_flag_value(argv, "--tools"), "Read")
                    self.assertNotIn("--agents", argv)

            consult_ctx = _make_ctx(self.state_dir, self.workdir, options={TOOL_LIMIT: CONSULT})
            self.assertEqual(claude_argv.remote_resolution(consult_ctx), (None, ""))
            consult_argv = claude_argv.stream_argv(backend, consult_ctx)
            self.assertEqual(_flag_value(consult_argv, "--mcp-config"), '{"mcpServers":{}}')

            proxy_ctx = _make_ctx(self.state_dir, self.workdir, options={TOOL_LIMIT: PROXY})
            self.assertEqual(claude_argv.remote_resolution(proxy_ctx), (None, ""))

    def test_broken_or_unreadable_config_refuses_start_and_never_falls_back_to_local(self) -> None:
        backend = claude_bridge.ClaudeBackend()
        ctx = _make_ctx(self.state_dir, self.local_workdir)
        missing_cfg = self.data_home / "does_not_exist.json"
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(missing_cfg)}, clear=False):
            refusal = backend.start_refusal(ctx)
            self.assertIsNotNone(refusal)
            assert refusal is not None
            self.assertEqual(refusal[0], "workdir_missing")
            self.assertIn("不存在", refusal[1])
            with self.assertRaises(RuntimeError):
                claude_argv.stream_argv(backend, ctx)
            # Direct run_stream also refuses without spawning ClaudeProcess.
            req = RunRequest(
                context=ctx,
                prompt="hello",
                session_id=None,
                inputs=RunInputs(threading.Event(), run_id="", checkpoint_path=""),
            )
            with mock.patch.object(claude_runtime, "ClaudeProcess", side_effect=AssertionError("must not spawn")):
                result = claude_runtime.run_stream(backend, req, {"PATH": "/usr/bin"})
            self.assertTrue(result.is_error)
            self.assertIn("不存在", result.backend_said)

    def test_online_offline_probe_gating(self) -> None:
        online_flag = {"online": True}
        token = "fake-test-relay-key-claude"

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.headers.get("Authorization") != f"Bearer {token}":
                    self.send_response(401)
                    self.end_headers()
                    return
                body = json.dumps({
                    "nodes": [{"node": "build-box", "online": online_flag["online"], "age_sec": 120}]
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = _ThreadedHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            cfg = self.data_home / "probe_targets.json"
            cfg.write_text(json.dumps({
                "build-box": {
                    "workdir": str(self.workdir),
                    "node": "build-box",
                    "relay_url": f"http://127.0.0.1:{port}",
                    "key_file": str(self.key_file),
                }
            }), encoding="utf-8")
            backend = claude_bridge.ClaudeBackend()
            ctx = _make_ctx(self.state_dir, self.workdir)
            with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(cfg)}, clear=False):
                self.assertIsNone(backend.start_refusal(ctx))
                online_flag["online"] = False
                exec_targets.invalidate_probe_cache()
                refusal = backend.start_refusal(ctx)
                self.assertIsNotNone(refusal)
                assert refusal is not None
                self.assertEqual(refusal[0], "workdir_missing")
                self.assertIn("离线", refusal[1])
        finally:
            server.shutdown()
            server.server_close()

    def test_remote_claude_disables_rewind_and_explains_reason_in_card_and_check(self) -> None:
        backend = claude_bridge.ClaudeBackend()
        ctx = _make_ctx(self.state_dir, self.workdir)
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False):
            self.assertFalse(backend.capabilities(ctx).rewind)
            self.assertNotIn(claude_rewind.FILE_CHECKPOINTS_ENV, backend.child_env(ctx))
            self.assertIn("不支持回退一步", backend.prompt_runtime_note(ctx))

            fake_app = mock.Mock(backend=backend)
            with self.assertRaises(ValueError) as caught:
                app_rewind.check_rewind(mock.Mock(), fake_app, ctx, "oc_chat", 1)
            self.assertIn("远端执行（build-box）的话题不支持回退一步", str(caught.exception))
            self.assertIn("文件快照仅追踪本机改动", str(caught.exception))

        choices = {
            "claude:claude-sonnet-4": {
                "harness": "claude",
                "title": "Claude Code",
                "display_name": "Claude Sonnet 4",
                "label": "Claude Sonnet 4",
                "supported_reasoning_levels": [{"effort": "high"}],
            },
            "agy:gemini-4": {
                "harness": "agy",
                "title": "Antigravity",
                "display_name": "Gemini 4",
                "label": "Gemini 4",
                "supported_reasoning_levels": [{"effort": "high"}],
            },
        }
        claude_remote_card = json.dumps(
            launch_config.launch_form_card(
                "tok1", model="claude:claude-sonnet-4", choices=choices, effort="high",
                workspace="build-box", names=["build-box"], run_mode="direct",
                remote={"build-box": "build-box"},
            ),
            ensure_ascii=False,
        )
        self.assertIn("不支持回退一步（文件快照仅追踪本机改动）", claude_remote_card)

        agy_remote_card = json.dumps(
            launch_config.launch_form_card(
                "tok2", model="agy:gemini-4", choices=choices, effort="high",
                workspace="build-box", names=["build-box"], run_mode="direct",
                remote={"build-box": "build-box"},
            ),
            ensure_ascii=False,
        )
        self.assertNotIn("不支持回退一步", agy_remote_card)

        claude_local_card = json.dumps(
            launch_config.launch_form_card(
                "tok3", model="claude:claude-sonnet-4", choices=choices, effort="high",
                workspace="local-ws", names=["local-ws"], run_mode="direct",
                remote={},
            ),
            ensure_ascii=False,
        )
        self.assertNotIn("不支持回退一步", claude_local_card)

    def test_check_execution_target_allows_agy_and_claude_rejects_codex_and_worktree(self) -> None:
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False):
            app_launch.check_execution_target(str(self.workdir), "agy", "direct")
            app_launch.check_execution_target(str(self.workdir), "claude", "direct")
            app_launch.check_execution_target(str(self.workdir), "codex", "direct")
            with self.assertRaises(ValueError) as e_pi:
                app_launch.check_execution_target(str(self.workdir), "pi", "direct")
            self.assertIn("Antigravity / Claude Code / Codex", str(e_pi.exception))
            with self.assertRaises(ValueError) as e_wt:
                app_launch.check_execution_target(str(self.workdir), "claude", "worktree")
            self.assertIn("原目录", str(e_wt.exception))

    def test_compact_only_and_handoff_use_read_only_remote_isolation(self) -> None:
        from covey.backends.claude import handoff as claude_handoff

        backend = claude_bridge.ClaudeBackend()
        ctx = _make_ctx(self.state_dir, self.workdir)
        seen_argvs: list[list[str]] = []

        class _FakeProc:
            def __init__(self, argv, ctx_, env_, cancel=None, observe=None):
                seen_argvs.append(list(argv))

            def initialize(self):
                return None

            def send(self, row):
                return None

            def receive(self):
                return {"type": "result", "subtype": "success", "is_error": False, "result": "ok", "parent_tool_use_id": None}

            def close(self):
                return True

        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False):
            with mock.patch.object(claude_handoff, "ClaudeProcess", _FakeProc):
                text, outcome = claude_handoff.summarize(backend, ctx, "11111111-1111-4111-8111-111111111111", "sum", {"PATH": "/usr/bin"})
            self.assertEqual((text, outcome), ("ok", "写好了"))
            self.assertEqual(len(seen_argvs), 1)
            self.assertIn("--strict-mcp-config", seen_argvs[0])
            self.assertEqual(_flag_value(seen_argvs[0], "--tools"), "Read")
            self.assertNotIn("--agents", seen_argvs[0])

            req = RunRequest(
                context=ctx,
                prompt="",
                session_id="11111111-1111-4111-8111-111111111111",
                inputs=RunInputs(threading.Event(), run_id="", checkpoint_path=""),
            )
            with mock.patch.object(claude_runtime, "ClaudeProcess", _FakeProc), \
                 mock.patch.object(claude_runtime, "compact_before_turn", side_effect=lambda req_, env_, spawn, *a: (spawn(), True)[1]):
                self.assertTrue(claude_runtime.compact_only(backend, req, {"PATH": "/usr/bin"}))
            self.assertEqual(len(seen_argvs), 2)
            self.assertEqual(_flag_value(seen_argvs[1], "--tools"), "Read")
            self.assertIn("--strict-mcp-config", seen_argvs[1])

    def test_launch_model_picker_fit_device_keeps_claude_on_remote_workspace(self) -> None:
        from covey.app.model_picker import LaunchModelPicker
        from covey.core.state import write_json
        from covey.core.workspaces import config_path

        write_json(config_path(self.state_dir), {
            "default": "build-box",
            "workspaces": {"build-box": str(self.workdir), "local": str(self.local_workdir)},
        })
        ctx = _make_ctx(self.state_dir, self.workdir)
        models = {
            "agy:g4": {"harness": "agy", "display_name": "G4"},
            "claude:s4": {"harness": "claude", "display_name": "S4"},
            "codex:o5": {"harness": "codex", "display_name": "O5"},
            "pi:p1": {"harness": "pi", "display_name": "P1"},
        }
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(self.cfg_file)}, clear=False):
            rec_claude = {"models": models, "selected_model": "claude:s4", "selected_effort": "high"}
            LaunchModelPicker.fit_device(ctx, rec_claude, "build-box")
            self.assertEqual(rec_claude["selected_model"], "claude:s4")

            rec_codex = {"models": models, "selected_model": "codex:o5", "selected_effort": "high"}
            LaunchModelPicker.fit_device(ctx, rec_codex, "build-box")
            self.assertEqual(rec_codex["selected_model"], "codex:o5")

            rec_pi = {"models": models, "selected_model": "pi:p1", "selected_effort": "high"}
            LaunchModelPicker.fit_device(ctx, rec_pi, "build-box")
            self.assertIn(rec_pi["selected_model"], ("agy:g4", "claude:s4", "codex:o5"))


class ClaudeRemoteGuardHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.turn_file = self.root / "topic" / "claude-turn.md"
        self.turn_file.parent.mkdir(parents=True)
        self.turn_file.write_text("ctx", encoding="utf-8")
        self.checkpoint = self.root / "checkpoints" / "cp.json"
        self.checkpoint.parent.mkdir(parents=True)
        self.checkpoint.write_text("{}", encoding="utf-8")
        self.pull_dir = self.root / "remote-pull" / "t1"
        self.pull_dir.mkdir(parents=True)
        self.media_dir = self.root / "topic" / "incoming_media"
        self.media_dir.mkdir(parents=True)
        self.cfg_rw = {
            "node": "build-box",
            "read_only": False,
            "allow_mcp_servers": ["win_exec"],
            "allow_read_dirs": [str(self.pull_dir), str(self.media_dir)],
            "allow_read_files": [str(self.turn_file), str(self.checkpoint)],
            "allow_write_files": [str(self.checkpoint)],
        }
        self.cfg_ro = {
            **self.cfg_rw,
            "read_only": True,
            "allow_write_files": [],
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_fail_closed_on_malformed_or_missing_config(self) -> None:
        sample = {"tool_name": "mcp__win_exec__win_info", "tool_input": {}}
        for bad_cfg in (
            None,
            {},
            {"node": "n", "read_only": False, "allow_mcp_servers": []},
            {"node": "n", "read_only": False, "allow_mcp_servers": "win_exec"},
            {"node": "n", "allow_mcp_servers": ["win_exec"]},  # missing read_only
            {"node": "n", "read_only": "false", "allow_mcp_servers": ["win_exec"]},  # non-bool
            {"node": "n", "read_only": 0, "allow_mcp_servers": ["win_exec"]},  # int instead of bool
            {"node": "n", "read_only": False, "allow_mcp_servers": ["win_exec"], "allow_read_files": "/etc/hosts"},
        ):
            self.assertNotEqual(remote_guard_hook.refusal(sample, bad_cfg), "", f"must fail closed for {bad_cfg!r}")

    def test_rw_and_ro_tool_decisions(self) -> None:
        # Allowed in RW
        self.assertEqual(remote_guard_hook.refusal({"tool_name": "mcp__win_exec__win_read", "tool_input": {"path": "a.py"}}, self.cfg_rw), "")
        self.assertEqual(remote_guard_hook.refusal({"tool_name": "mcp__win_exec__win_write", "tool_input": {"path": "a.py"}}, self.cfg_rw), "")
        self.assertEqual(remote_guard_hook.refusal({"tool_name": "mcp__win_exec__win_exec", "tool_input": {"command": "uname"}}, self.cfg_rw), "")
        self.assertEqual(remote_guard_hook.refusal({"tool_name": "Read", "tool_input": {"file_path": str(self.turn_file)}}, self.cfg_rw), "")
        self.assertEqual(remote_guard_hook.refusal({"tool_name": "Read", "tool_input": {"file_path": str(self.pull_dir / "shot.png")}}, self.cfg_rw), "")
        self.assertEqual(remote_guard_hook.refusal({"tool_name": "Write", "tool_input": {"file_path": str(self.checkpoint)}}, self.cfg_rw), "")
        self.assertEqual(remote_guard_hook.refusal({"tool_name": "AskUserQuestion", "tool_input": {}}, self.cfg_rw), "")

        # Denied in RW: local host tools, unauthorized paths, traversal, unauthorized MCP
        for bad_call in (
            {"tool_name": "Bash", "tool_input": {"command": "id"}},
            {"tool_name": "Edit", "tool_input": {"file_path": str(self.checkpoint)}},
            {"tool_name": "MultiEdit", "tool_input": {"file_path": str(self.checkpoint)}},
            {"tool_name": "NotebookEdit", "tool_input": {"notebook_path": str(self.checkpoint)}},
            {"tool_name": "Glob", "tool_input": {"pattern": "*"}},
            {"tool_name": "Grep", "tool_input": {"pattern": "x"}},
            {"tool_name": "Agent", "tool_input": {"prompt": "hi"}},
            {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com"}},
            {"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}},
            {"tool_name": "Read", "tool_input": {"file_path": str(self.pull_dir / ".." / ".." / "secret.txt")}},
            {"tool_name": "Write", "tool_input": {"file_path": str(self.root / "other.txt")}},
            {"tool_name": "mcp__other__tool", "tool_input": {}},
            {"tool_name": "mcp__win_exec__unknown_tool", "tool_input": {}},
        ):
            self.assertNotEqual(remote_guard_hook.refusal(bad_call, self.cfg_rw), "", f"must deny {bad_call!r}")

        # Denied in RO: remote writes/exec, local Write, AskUserQuestion
        self.assertEqual(remote_guard_hook.refusal({"tool_name": "mcp__win_exec__win_read", "tool_input": {"path": "a.py"}}, self.cfg_ro), "")
        self.assertEqual(remote_guard_hook.refusal({"tool_name": "Read", "tool_input": {"file_path": str(self.turn_file)}}, self.cfg_ro), "")
        for ro_denied in (
            {"tool_name": "mcp__win_exec__win_write", "tool_input": {}},
            {"tool_name": "mcp__win_exec__win_edit", "tool_input": {}},
            {"tool_name": "mcp__win_exec__win_exec", "tool_input": {"command": "ls"}},
            {"tool_name": "Write", "tool_input": {"file_path": str(self.checkpoint)}},
            {"tool_name": "AskUserQuestion", "tool_input": {}},
        ):
            self.assertNotEqual(remote_guard_hook.refusal(ro_denied, self.cfg_ro), "", f"must deny in RO: {ro_denied!r}")

    def test_subprocess_isolated_hook_exit_codes(self) -> None:
        cfg_path = self.root / "guard.json"
        cfg_path.write_text(json.dumps(self.cfg_rw), encoding="utf-8")
        hook_script = str(Path(remote_guard_hook.__file__).resolve())

        def run_hook(payload_text: str, path_arg: str | None = None) -> subprocess.CompletedProcess:
            cmd = [sys.executable, "-I", "-B", hook_script]
            if path_arg is not None:
                cmd.append(path_arg)
            return subprocess.run(cmd, input=payload_text, text=True, capture_output=True, check=False)

        ok = run_hook(json.dumps({"tool_name": "mcp__win_exec__win_info", "tool_input": {}}), str(cfg_path))
        self.assertEqual(ok.returncode, 0, ok.stderr)

        denied = run_hook(json.dumps({"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}}), str(cfg_path))
        self.assertEqual(denied.returncode, 2)
        self.assertIn("禁止读取本机非白名单文件", denied.stderr)

        no_cfg = run_hook(json.dumps({"tool_name": "mcp__win_exec__win_info", "tool_input": {}}), None)
        self.assertEqual(no_cfg.returncode, 2)

        bad_json = run_hook("{not-json", str(cfg_path))
        self.assertEqual(bad_json.returncode, 2)


class ReworkRegressionTests(unittest.TestCase):
    """Targeted regression tests for T293 P1/P2 findings."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.placeholder = self.root / "remote-target"
        self.placeholder.mkdir()
        self.key_file = self.root / "secret.key"
        self.key_file.write_text("k-test", encoding="utf-8")
        self.config_path = self.root / "exec_targets.json"
        self.topic_dir = self.root / "topic"
        self.topic_dir.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_cfg(self, entry_extra: dict) -> dict[str, str]:
        cfg = {
            "targets": {
                "demo": {
                    "workdir": str(self.placeholder),
                    "node": "demo-node",
                    "relay_url": "http://127.0.0.1:1",
                    "key_file": str(self.key_file),
                    "remote_root": "/srv/demo",
                    **entry_extra,
                }
            }
        }
        self.config_path.write_text(json.dumps(cfg), encoding="utf-8")
        return {"COVEY_EXEC_TARGETS": str(self.config_path)}

    def _ctx(self) -> BridgeContext:
        return _make_ctx(self.root, self.placeholder)

    def test_p1_invalid_or_empty_harnesses_fail_closed(self) -> None:
        for bad_harnesses in ("agy", [], [123], [""], ["pi"], ["dsh", "unknown"]):
            env = self._write_cfg({"harnesses": bad_harnesses})
            with mock.patch.dict(os.environ, env, clear=False):
                loaded = exec_targets.load_result()
                target = loaded.targets["demo"]
                self.assertNotEqual(target.config_error, "", f"must set config_error for {bad_harnesses!r}")
                self.assertEqual(exec_targets.supported_harnesses(target), ())
                resolved, err = exec_targets.resolve(self.placeholder)
                self.assertIsNotNone(resolved)
                self.assertNotEqual(err, "")
                with self.assertRaises(ValueError):
                    app_launch.check_execution_target(self.placeholder, "claude", "direct")
                with self.assertRaises(ValueError):
                    app_launch.check_execution_target(self.placeholder, "agy", "direct")

    def test_p1_claude_and_agy_backends_reject_unsupported_declared_harness(self) -> None:
        from covey.backends.agy import bridge as agy_bridge

        # 1) Target declares only ["agy"] -> ClaudeBackend must refuse start AND RemoteTurnFiles must raise
        env_agy_only = self._write_cfg({"harnesses": ["agy"]})
        with mock.patch.dict(os.environ, env_agy_only, clear=False):
            ctx = self._ctx()
            refusal = claude_bridge.ClaudeBackend().start_refusal(ctx)
            self.assertIsNotNone(refusal)
            self.assertEqual(refusal[0], "workdir_missing")
            self.assertIn("仅允许使用 Antigravity", refusal[1])
            self.assertIn("Claude Code", refusal[1])
            target, err = exec_targets.resolve(self.placeholder)
            self.assertEqual(err, "")
            with self.assertRaises(claude_argv.RemoteConfigError):
                with claude_argv.RemoteTurnFiles(ctx, target, read_only=False):
                    pass

        # 2) Target declares only ["claude"] -> AntigravityBackend must refuse start AND Homes.remote_env must raise
        env_claude_only = self._write_cfg({"harnesses": ["claude"]})
        with mock.patch.dict(os.environ, env_claude_only, clear=False):
            ctx = self._ctx()
            refusal = agy_bridge.AntigravityBackend().start_refusal(ctx)
            self.assertIsNotNone(refusal)
            self.assertEqual(refusal[0], "workdir_missing")
            self.assertIn("仅允许使用 Claude Code", refusal[1])
            self.assertIn("Antigravity", refusal[1])
            target, err = exec_targets.resolve(self.placeholder)
            self.assertEqual(err, "")
            homes = agy_bridge.Homes(ctx)
            with self.assertRaises(RuntimeError):
                homes.remote_env({"HOME": str(self.root)}, target)

    def test_p1_model_picker_fit_device_does_not_fall_through_on_empty_exec_harnesses(self) -> None:
        from covey.app.model_picker import LaunchModelPicker

        record = {
            "models": {
                "codex:gpt": {"harness": "codex"},
                "claude:opus": {"harness": "claude"},
            },
            "selected_model": "codex:gpt",
            "selected_effort": "high",
        }
        ctx = self._ctx()
        with mock.patch("covey.app.model_picker.load_config", return_value={"workspaces": {"demo": str(self.placeholder)}}), \
             mock.patch("covey.app.model_picker.execution_harnesses", return_value={"demo": ()}), \
             mock.patch("covey.app.model_picker.device_harnesses", return_value={"demo": ("claude",)}):
            LaunchModelPicker.fit_device(ctx, record, "demo")
        # Empty execution_harnesses must NOT fall through to device_harnesses
        self.assertEqual(record["selected_model"], "codex:gpt")

    def test_p1_handoff_closes_process_before_remote_temp_cleanup(self) -> None:
        import contextlib
        from covey.backends.claude import handoff as claude_handoff

        for raise_in_send in (False, True):
            events: list[str] = []

            @contextlib.contextmanager
            def fake_remote_turn_files(_ctx, *, read_only=False):
                self.assertTrue(read_only)
                try:
                    yield None, None
                finally:
                    events.append("remote_cleanup")

            class FakeProcess:
                def __init__(self, *_a, **_kw):
                    pass

                def initialize(self):
                    pass

                def send(self, *_a, **_kw):
                    if raise_in_send:
                        raise RuntimeError("boom")

                def receive(self):
                    return {"type": "result", "subtype": "success", "is_error": False, "result": "summary-text"}

                def close(self):
                    events.append("process_close")

            backend = claude_bridge.ClaudeBackend()
            ctx = self._ctx()
            with mock.patch.object(claude_handoff, "remote_turn_files", fake_remote_turn_files), \
                 mock.patch.object(claude_handoff, "ClaudeProcess", FakeProcess), \
                 mock.patch.object(claude_handoff, "drop_fork"):
                text, outcome = claude_handoff.summarize(backend, ctx, "sid-1", "prompt", {})
            if raise_in_send:
                self.assertEqual(text, "")
                self.assertIn("RuntimeError", outcome)
            else:
                self.assertEqual(text, "summary-text")
                self.assertEqual(outcome, "写好了")
            self.assertEqual(events, ["process_close", "remote_cleanup"], f"raise_in_send={raise_in_send}")

    def test_p2_remote_settings_enable_hooks_and_write_0600_no_double_close(self) -> None:
        env = self._write_cfg({"harnesses": ["claude"]})
        with mock.patch.dict(os.environ, env, clear=False):
            backend = claude_bridge.ClaudeBackend()
            ctx = self._ctx()
            target, err = exec_targets.resolve(self.placeholder)
            self.assertEqual(err, "")
            with claude_argv.RemoteTurnFiles(ctx, target, read_only=False) as rf:
                argv = claude_argv.stream_argv(backend, ctx, remote_files=rf)
                idx = argv.index("--settings")
                settings = json.loads(argv[idx + 1])
                self.assertIs(settings.get("disableAllHooks"), False)

        # Verify _write_mode_0600 does not double-close fd when write() raises after os.fdopen()
        close_calls: list[int] = []
        real_close = os.close

        class FailingFile:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def write(self, _text):
                raise OSError("disk full")

        def spy_close(fd):
            close_calls.append(fd)
            return real_close(fd)

        dest = self.root / "secret.json"
        opened_fd: list[int] = []
        real_open = os.open

        def spy_open(*args, **kwargs):
            fd = real_open(*args, **kwargs)
            opened_fd.append(fd)
            return fd

        try:
            with mock.patch("covey.backends.claude.argv.os.open", side_effect=spy_open), \
                 mock.patch("covey.backends.claude.argv.os.fdopen", return_value=FailingFile()), \
                 mock.patch("covey.backends.claude.argv.os.close", side_effect=spy_close):
                with self.assertRaises(OSError):
                    claude_argv._write_mode_0600(dest, "{}")
            self.assertEqual(close_calls, [])
        finally:
            for fd in opened_fd:
                try:
                    real_close(fd)
                except OSError:
                    pass

    def test_p2_feishu_switch_filters_remote_harnesses_and_notes_no_rewind(self) -> None:
        from types import SimpleNamespace
        from covey.app.harness_switch import HarnessSwitch, other_harness_key
        from covey.cards import switch_form

        choices = {
            "codex:gpt": {"harness": "codex", "title": "Codex", "provider": "", "provider_title": "自带",
                          "label": "Codex · gpt", "levels": ["high"], "default": "high"},
            "claude:opus": {"harness": "claude", "title": "Claude Code", "provider": "", "provider_title": "自带",
                            "label": "Claude · opus", "levels": ["high"], "default": "high"},
            "agy:gemini": {"harness": "agy", "title": "Antigravity", "provider": "", "provider_title": "自带",
                           "label": "AGY · gemini", "levels": ["high"], "default": "high"},
        }
        sel = SimpleNamespace(redacting=False, choices=choices)
        topics = SimpleNamespace(runtime=SimpleNamespace())
        with mock.patch("covey.app.availability.usable", return_value=True):
            # Without allowed_harnesses: picks codex first
            self.assertEqual(other_harness_key(topics, self.root, sel, {"harness_id": "agy"}), "codex:gpt")
            # With remote allowed_harnesses=["agy", "claude"]: skips codex and picks claude
            self.assertEqual(
                other_harness_key(topics, self.root, sel, {"harness_id": "agy"}, allowed_harnesses=["agy", "claude"]),
                "claude:opus",
            )
            # With empty allowed_harnesses=[]: fail-closed returns ""
            self.assertEqual(
                other_harness_key(topics, self.root, sel, {"harness_id": "agy"}, allowed_harnesses=[]),
                "",
            )

        base_form = {
            "token": "tok123456",
            "config_revision": 1,
            "models": choices,
            "selected_model": "claude:opus",
            "selected_effort": "high",
            "selected_work_mode": "",
            "selected_workspace": "demo",
            "selected_run_mode": "direct",
            "selected_redaction": "off",
            "workspaces": ["local-ws", "demo"],
            "workspace": "demo",
            "remote": {"demo": "demo-node"},
            "remote_harnesses": {"demo": ["agy", "claude"]},
            "current": {
                "key": "claude:opus",
                "label": "Claude · opus",
                "effort": "high",
                "budget": "high",
                "work_mode": "",
                "workspace": "demo",
                "run_mode": "direct",
                "redaction": False,
            },
        }
        offered = switch_form.offered(base_form)
        self.assertEqual(set(offered), {"claude:opus", "agy:gemini"})
        self.assertNotIn("codex:gpt", offered)

        # Empty remote_harnesses -> fail-closed {}
        empty_form = {**base_form, "remote_harnesses": {"demo": []}}
        self.assertEqual(switch_form.offered(empty_form), {})

        # Remote workspace omits run_mode row and labels remote workspace; card includes REMOTE_REWIND_NOTE
        settings = switch_form.switch_settings(base_form)
        keys = [s.key for s in settings]
        self.assertNotIn("run_mode", keys)
        card_json = json.dumps(switch_form.build_switch_card(base_form), ensure_ascii=False)
        self.assertIn(switch_form.REMOTE_REWIND_NOTE, card_json)

        # Switching workspace to remote forces selected_run_mode = "direct"
        rec = {**base_form, "selected_workspace": "local-ws", "selected_run_mode": "worktree"}
        self.assertTrue(HarnessSwitch.record_choice(rec, switch_form.WORKSPACE, "demo"))
        self.assertEqual(rec["selected_run_mode"], "direct")

    def test_p2_butler_plan_start_enforces_execution_target_gate(self) -> None:
        from types import SimpleNamespace
        from covey.app import butler_topics
        from covey.core.butler_settings import TopicDefaults

        env = self._write_cfg({"harnesses": ["agy", "claude"]})
        ws_cfg = {"workspaces": {"demo": str(self.placeholder)}, "default": "demo", "recent": {}}
        fake_env = SimpleNamespace(
            state_dir=self.root,
            profile="test-bot",
            topics=SimpleNamespace(apps={}),
            chat=lambda: "oc_test",
        )
        base_ctx = SimpleNamespace(default_workdir=self.root, work_mode="")

        def fake_resolve(harness_name: str):
            app = SimpleNamespace(spec=SimpleNamespace(title=harness_name), backend=SimpleNamespace())
            return {
                "harness": harness_name,
                "model": "m1",
                "model_key": f"{harness_name}:m1",
                "effort": "",
                "app": app,
                "base": base_ctx,
            }

        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(butler_topics, "load_config", return_value=ws_cfg), \
             mock.patch.object(butler_topics, "backend_capabilities", return_value=SimpleNamespace(redaction=False)):
            # Codex on remote workspace -> rejected with Chinese reason string
            settings = SimpleNamespace(topic_defaults=TopicDefaults(workspace="demo", run_mode="direct"))
            with mock.patch.object(butler_topics, "resolve", return_value=fake_resolve("codex")):
                res = butler_topics.plan_start(fake_env, {"workspace": "demo"}, settings)
            self.assertIsInstance(res, str)
            self.assertIn("demo-node", res)

            # Claude + worktree on remote workspace -> rejected
            settings_wt = SimpleNamespace(topic_defaults=TopicDefaults(workspace="demo", run_mode="worktree"))
            with mock.patch.object(butler_topics, "resolve", return_value=fake_resolve("claude")):
                res_wt = butler_topics.plan_start(fake_env, {"workspace": "demo"}, settings_wt)
            self.assertIsInstance(res_wt, str)
            self.assertIn("原目录", res_wt)

            # Claude + direct on remote workspace -> allowed
            with mock.patch.object(butler_topics, "resolve", return_value=fake_resolve("claude")):
                res_ok = butler_topics.plan_start(fake_env, {"workspace": "demo"}, settings)
            self.assertIsInstance(res_ok, dict)
            self.assertEqual(res_ok["harness"], "claude")
            self.assertEqual(res_ok["run_mode"], "direct")


if __name__ == "__main__":
    unittest.main()
