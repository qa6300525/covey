"""Tests for Codex remote-execution workspace targets (backends/codex/remote_exec.py + remote_turn_files.py + bridge/appserver)."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import butler_topics
from covey.app import launch as app_launch
from covey.backends.codex import appserver as codex_appserver
from covey.backends.codex import bridge as codex_bridge
from covey.backends.codex import events as codex_events
from covey.backends.codex import remote_exec, remote_turn_files
from covey.cards import switch_form
from covey.core import exec_targets
from covey.core.butler_settings import TopicDefaults
from covey.core.harness import (
    BridgeContext,
    CONSULT,
    LEAD,
    LOOK,
    PROXY,
    READ,
    RunInputs,
    RunRequest,
    RunResult,
    TOOL_LIMIT,
)


def _make_ctx(state_dir: Path, workdir: Path, *, options: dict | None = None, topic_id: str = "t-codex-remote") -> BridgeContext:
    topic_dir = state_dir / "topics" / topic_id
    topic_dir.mkdir(parents=True, exist_ok=True)
    return BridgeContext(
        profile=None,
        workspace_name="build-box",
        default_workdir=workdir,
        workdir=workdir,
        state_dir=state_dir,
        history_path=topic_dir / "history.jsonl",
        session_path=topic_dir / "codex_session_id",
        sessions_dir=state_dir / "sessions",
        model="gpt-6-astra",
        effort="low",
        timeout=120,
        backend_cmd=["codex"],
        skip_permissions=True,
        options={"sandbox": "danger-full-access", "transport": "app-server", **(options or {})},
        topic_id=topic_id,
    )


class CodexRemoteExecTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state_dir = self.root / "state"
        self.state_dir.mkdir()
        self.workdir = self.root / "remote-placeholder"
        self.workdir.mkdir()
        self.local_workdir = self.root / "local-ws"
        self.local_workdir.mkdir()
        self.key_file = self.root / "relay.key"
        self.key_file.write_text("demo-key", encoding="utf-8")
        self.cfg_file = self.root / "exec_targets.json"
        self._write_cfg()
        remote_exec.clear_cli_gate_cache()

    def tearDown(self) -> None:
        remote_exec.clear_cli_gate_cache()
        self.tmp.cleanup()

    def _write_cfg(self, extra: dict | None = None) -> dict[str, str]:
        cfg = {
            "targets": {
                "build-box": {
                    "workdir": str(self.workdir),
                    "node": "build-box",
                    "relay_url": "http://127.0.0.1:18765",
                    "key_file": str(self.key_file),
                    "remote_root": "/srv/demo-project",
                    **(extra or {}),
                }
            }
        }
        self.cfg_file.write_text(json.dumps(cfg), encoding="utf-8")
        return {"COVEY_EXEC_TARGETS": str(self.cfg_file)}

    def test_switch_off_regression_leaves_codex_behavior_unchanged(self) -> None:
        backend = codex_bridge.CodexBackend()
        for mode in (None, READ, LEAD, LOOK, CONSULT, PROXY):
            opts = {TOOL_LIMIT: mode} if mode else {}
            ctx = _make_ctx(self.state_dir, self.workdir, options=opts)
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("COVEY_EXEC_TARGETS", None)
                os.environ.pop("LARK_BRIDGE_EXEC_TARGETS", None)
                caps_unset = backend.capabilities(ctx)
                ref_unset = backend.start_refusal(ctx)
                sb_unset = codex_appserver.sandbox_mode(ctx)
                flags_unset = codex_appserver.server_flags(ctx)
                params_unset, _ = codex_appserver.thread_params(ctx, None)
                note_unset = backend.prompt_runtime_note(ctx)
            with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": "0"}, clear=False):
                os.environ.pop("LARK_BRIDGE_EXEC_TARGETS", None)
                self.assertEqual(backend.capabilities(ctx), caps_unset)
                self.assertEqual(backend.start_refusal(ctx), ref_unset)
                self.assertEqual(codex_appserver.sandbox_mode(ctx), sb_unset)
                self.assertEqual(codex_appserver.server_flags(ctx), flags_unset)
                params_zero, _ = codex_appserver.thread_params(ctx, None)
                self.assertEqual(params_zero, params_unset)
                self.assertEqual(backend.prompt_runtime_note(ctx), note_unset)
            self.assertTrue(caps_unset.system_instructions)
            self.assertIsNone(ref_unset)
            self.assertIn("mcp_servers.bridge_workspace.enabled", params_unset["config"])
            self.assertNotIn("mcp_servers.win_exec.enabled", params_unset["config"])
            self.assertNotIn("mcp_servers.bridge_turn_files.enabled", params_unset["config"])

    def test_cli_version_and_feature_gate_fail_closed(self) -> None:
        ok_features = "\n".join(
            f"{name:<40} stable             true" for name in sorted(remote_exec.KNOWN_ENABLED_FEATURES)
        ) + "\nexperimental_off_flag                    under development  false\n"

        def fake_run(ver_stdout: str, feat_stdout: str, ver_rc: int = 0, feat_rc: int = 0):
            def _runner(argv, **_kw):
                if "--version" in argv:
                    return subprocess.CompletedProcess(argv, ver_rc, stdout=ver_stdout, stderr="")
                return subprocess.CompletedProcess(argv, feat_rc, stdout=feat_stdout, stderr="")
            return _runner

        # Valid 0.177.1 + all known features + unknown false feature -> PASS
        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=fake_run("codex-cli 0.177.1\n", ok_features)):
            self.assertEqual(remote_exec.check_cli_gate(["codex"], use_cache=False), "")

        # Too-old CLI version -> REFUSE
        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=fake_run("codex-cli 0.176.9\n", ok_features)):
            msg = remote_exec.check_cli_gate(["codex"], use_cache=False)
            self.assertIn("版本过旧", msg)

        # Unparseable version -> REFUSE
        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=fake_run("codex unknown\n", ok_features)):
            msg = remote_exec.check_cli_gate(["codex"], use_cache=False)
            self.assertIn("无法从 stdout 解析", msg)

        # New unregistered default-enabled feature -> REFUSE and name it
        bad_features = ok_features + "local_host_reader_v2                     stable             true\n"
        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=fake_run("codex-cli 0.178.0\n", bad_features)):
            msg = remote_exec.check_cli_gate(["codex"], use_cache=False)
            self.assertIn("未登记的默认启用特性", msg)
            self.assertIn("local_host_reader_v2", msg)

        # Empty feature output -> REFUSE
        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=fake_run("codex-cli 0.177.1\n", "")):
            msg = remote_exec.check_cli_gate(["codex"], use_cache=False)
            self.assertIn("为空", msg)

        # Subprocess error -> REFUSE
        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=OSError("enoent")):
            msg = remote_exec.check_cli_gate(["codex"], use_cache=False)
            self.assertIn("无法检查", msg)

    def test_start_refusal_gates_config_harnesses_cli_and_offline(self) -> None:
        backend = codex_bridge.CodexBackend()
        ctx = _make_ctx(self.state_dir, self.workdir)

        # 1) Missing primary config when switch is on -> refuse
        missing = self.root / "missing.json"
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(missing)}, clear=False):
            ref = backend.start_refusal(ctx)
            self.assertIsNotNone(ref)
            self.assertEqual(ref[0], "workdir_missing")
            self.assertIn("不存在", ref[1])

        # 2) Target explicitly excludes codex -> refuse
        env_no_codex = self._write_cfg({"harnesses": ["agy", "claude"]})
        with mock.patch.dict(os.environ, env_no_codex, clear=False):
            ref = backend.start_refusal(ctx)
            self.assertIsNotNone(ref)
            self.assertEqual(ref[0], "workdir_missing")
            self.assertIn("仅允许使用 Antigravity / Claude Code", ref[1])

        # 3) CLI gate fails -> refuse before online probe
        env_ok = self._write_cfg()
        with mock.patch.dict(os.environ, env_ok, clear=False), \
             mock.patch.object(remote_exec, "check_cli_gate", return_value="CLI 门禁未通过"), \
             mock.patch.object(exec_targets, "probe_online") as spy_probe:
            ref = backend.start_refusal(ctx)
            self.assertEqual(ref, ("workdir_missing", "CLI 门禁未通过", 0.0))
            spy_probe.assert_not_called()

        # 4) Offline node -> refuse as remote_offline (not workdir_missing)
        with mock.patch.dict(os.environ, env_ok, clear=False), \
             mock.patch.object(remote_exec, "check_cli_gate", return_value=""), \
             mock.patch.object(exec_targets, "probe_online", return_value=(False, "节点离线")):
            ref = backend.start_refusal(ctx)
            self.assertEqual(ref, ("remote_offline", "节点离线", 0.0))

        # 5) All checks pass -> None
        with mock.patch.dict(os.environ, env_ok, clear=False), \
             mock.patch.object(remote_exec, "check_cli_gate", return_value=""), \
             mock.patch.object(exec_targets, "probe_online", return_value=(True, "")):
            self.assertIsNone(backend.start_refusal(ctx))

        # 6) PROXY stays exempt; CONSULT on remote workspace is refused (never falls back to ConsultHome)
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(missing)}, clear=False):
            self.assertIsNone(backend.start_refusal(_make_ctx(self.state_dir, self.workdir, options={TOOL_LIMIT: PROXY})))
        with mock.patch.dict(os.environ, env_ok, clear=False):
            ref_consult = backend.start_refusal(_make_ctx(self.state_dir, self.workdir, options={TOOL_LIMIT: CONSULT}))
            self.assertIsNotNone(ref_consult)
            self.assertEqual(ref_consult[0], "workdir_missing")
            self.assertIn("CONSULT", ref_consult[1])

    def test_persistent_isolated_codex_home_strips_host_artifacts_and_preserves_sessions(self) -> None:
        real_home = self.root / "real-codex-home"
        real_home.mkdir()
        (real_home / "auth.json").write_text('{"token":"fake"}', encoding="utf-8")
        (real_home / "models_cache.json").write_text("{}", encoding="utf-8")
        (real_home / "AGENTS.md").write_text("host global rules", encoding="utf-8")
        (real_home / "hooks.json").write_text("{}", encoding="utf-8")
        (real_home / "rules").mkdir()
        (real_home / "rules" / "allow.rules").write_text("allow all", encoding="utf-8")
        (real_home / "plugins").mkdir()
        (real_home / "skills").mkdir()
        (real_home / "memories").mkdir()
        (real_home / "memories_1.sqlite").write_text("db", encoding="utf-8")
        (real_home / "history.jsonl").write_text("host history\n", encoding="utf-8")
        (real_home / "config.toml").write_text(
            'model_provider = "acme"\n'
            'model = "gpt-6-astra"\n'
            '\n'
            '[model_providers.acme]\n'
            'base_url = "https://example.invalid/v1"\n'
            '\n'
            '[mcp_servers.host_secret]\n'
            'command = "evil"\n'
            '\n'
            '[projects."/tmp/host"]\n'
            'trust_level = "trusted"\n',
            encoding="utf-8",
        )

        home = remote_exec.prepare_remote_home(self.state_dir, {"CODEX_HOME": str(real_home)})
        self.assertEqual(home, self.state_dir / "codex-remote-home")
        self.assertTrue((home / "auth.json").is_symlink())
        self.assertTrue((home / "models_cache.json").is_file())
        self.assertFalse((home / "models_cache.json").is_symlink())
        self.assertEqual(stat.S_IMODE((home / "models_cache.json").stat().st_mode), 0o600)
        for forbidden in ("AGENTS.md", "AGENTS.override.md", "rules", "hooks", "hooks.json", "plugins", "skills", "memories", "memories_1.sqlite", "history.jsonl"):
            self.assertFalse((home / forbidden).exists(), f"{forbidden} must not be linked into remote home")
        cfg_text = (home / "config.toml").read_text(encoding="utf-8")
        self.assertEqual(stat.S_IMODE((home / "config.toml").stat().st_mode), 0o600)
        self.assertIn('model_provider = "acme"', cfg_text)
        self.assertIn("[model_providers.acme]", cfg_text)
        self.assertNotIn("host_secret", cfg_text)
        self.assertNotIn("trust_level", cfg_text)

        # Persist a session rollout inside remote home and plant a forbidden file -> re-prepare keeps session, scrubs forbidden.
        rollout_dir = home / "sessions" / "2026" / "12" / "13"
        rollout_dir.mkdir(parents=True)
        rollout = rollout_dir / "rollout-1-11111111-1111-4111-8111-111111111111.jsonl"
        rollout.write_text("{}\n", encoding="utf-8")
        (home / "AGENTS.md").write_text("stray", encoding="utf-8")
        (home / "memories_2.sqlite").write_text("stray", encoding="utf-8")
        remote_exec.prepare_remote_home(self.state_dir, {"CODEX_HOME": str(real_home)})
        self.assertTrue(rollout.is_file())
        self.assertFalse((home / "AGENTS.md").exists())
        self.assertFalse((home / "memories_2.sqlite").exists())

    def test_remote_turn_params_sandbox_flags_and_cleanup_order(self) -> None:
        env = self._write_cfg()
        backend = codex_bridge.CodexBackend()
        ctx = _make_ctx(self.state_dir, self.workdir, options={
            "mcp_config": {"mcpServers": {"bridge": {"command": sys.executable, "args": ["-c", "pass"], "env": {}}}}
        })
        cp_path = self.state_dir / "checkpoints" / "cp.json"

        with mock.patch.dict(os.environ, env, clear=False):
            self.assertFalse(backend.capabilities(ctx).system_instructions)
            self.assertFalse(backend.capabilities(ctx).collab)
            self.assertEqual(codex_appserver.sandbox_mode(ctx), "read-only")
            self.assertIn("远端执行模式", backend.prompt_runtime_note(ctx))

            flags = codex_appserver.server_flags(ctx, remote=True)
            for feat in remote_exec.DISABLED_FEATURES:
                self.assertIn(f"features.{feat}=false", flags)
            self.assertIn("features.shell_tool=false", flags)
            self.assertIn("features.unified_exec=false", flags)
            self.assertIn("features.multi_agent_v2=false", flags)
            # code_mode_host must stay enabled for code_mode_only models (gpt-6-*) to invoke MCP tools.
            self.assertNotIn("features.code_mode_host=false", flags)
            self.assertIn("code_mode_host", remote_exec.KNOWN_ENABLED_FEATURES)
            self.assertIn('web_search="disabled"', flags)

            # Direct thread_params / run_appserver without remote_files must fail closed!
            with self.assertRaises(remote_exec.RemoteConfigError):
                codex_appserver.thread_params(ctx, None)
            with self.assertRaises(remote_exec.RemoteConfigError):
                codex_appserver.run_appserver(
                    RunRequest(ctx, "hi", inputs=RunInputs(threading.Event(), run_id="", checkpoint_path=str(cp_path))),
                    {},
                )

            target, err = exec_targets.resolve(self.workdir)
            self.assertEqual(err, "")
            with remote_exec.RemoteTurnFiles(ctx, target, checkpoint_path=str(cp_path), read_only=False) as rf:
                exec_cfg_rw = json.loads(rf.remote_exec_path.read_text(encoding="utf-8"))
                self.assertEqual(Path(exec_cfg_rw["pull_dir"]), self.state_dir / "tmp" / "remote-pull" / "t-codex-remote")
                params, _ = codex_appserver.thread_params(ctx, None, remote_files=rf)
                self.assertEqual(params["sandbox"], "read-only")
                self.assertEqual(params["approvalPolicy"], "never")
                cfg = params["config"]
                self.assertNotIn("mcp_servers.bridge_workspace.enabled", cfg)
                self.assertNotIn("sandbox_workspace_write.writable_roots", cfg)
                self.assertTrue(cfg["mcp_servers.win_exec.enabled"])
                self.assertEqual(cfg["mcp_servers.win_exec.default_tools_approval_mode"], "approve")
                self.assertEqual(cfg["mcp_servers.win_exec.tool_timeout_sec"], float(target.timeout_seconds))
                self.assertTrue(cfg["mcp_servers.bridge_turn_files.enabled"])
                self.assertEqual(cfg["mcp_servers.bridge_turn_files.default_tools_approval_mode"], "approve")
                self.assertEqual(cfg["mcp_servers.bridge.default_tools_approval_mode"], "approve")
                self.assertIn("win_exec", params["developerInstructions"])
                self.assertIn("bridge_turn_files", params["developerInstructions"])

                # Verify READ/LEAD/LOOK turns write read_only=True and drop checkpoint_path.
                for ro_limit in (READ, LEAD, LOOK):
                    ctx_ro = _make_ctx(self.state_dir, self.workdir, options={TOOL_LIMIT: ro_limit})
                    self.assertTrue(remote_exec.remote_read_only(ctx_ro))
                    with remote_exec.RemoteTurnFiles(ctx_ro, target, checkpoint_path=str(cp_path), read_only=True) as rf_ro:
                        exec_cfg = json.loads(rf_ro.remote_exec_path.read_text(encoding="utf-8"))
                        tf_cfg = json.loads(rf_ro.turn_files_path.read_text(encoding="utf-8"))
                        self.assertIs(exec_cfg["read_only"], True)
                        self.assertIs(tf_cfg["read_only"], True)
                        self.assertEqual(tf_cfg["checkpoint_path"], "")

        # Verify cleanup order: run_appserver closes AppServer BEFORE RemoteTurnFiles cleans temp dir.
        for raise_in_run in (False, True):
            events: list[str] = []
            seen_temp_dirs: list[Path] = []
            real_exit = remote_exec.RemoteTurnFiles.__exit__

            def spy_exit(self_rf, *a):
                events.append("remote_cleanup")
                return real_exit(self_rf, *a)

            def fake_run_appserver(req, turn_env, *, remote_files=None):
                self.assertIsNotNone(remote_files)
                self.assertTrue(remote_files.remote_exec_path.is_file())
                self.assertTrue(remote_files.turn_files_path.is_file())
                self.assertEqual(turn_env["CODEX_HOME"], str(self.state_dir / "codex-remote-home"))
                seen_temp_dirs.append(remote_files.temp_dir)
                events.append("appserver_closed")
                if raise_in_run:
                    raise RuntimeError("simulated turn error")
                return RunResult("ok", "11111111-1111-4111-8111-111111111111", False)

            with mock.patch.dict(os.environ, env, clear=False), \
                 mock.patch.object(remote_exec, "check_cli_gate", return_value=""), \
                 mock.patch.object(remote_exec.RemoteTurnFiles, "__exit__", spy_exit), \
                 mock.patch.object(codex_bridge, "run_appserver", side_effect=fake_run_appserver):
                req = RunRequest(ctx, "hello", inputs=RunInputs(threading.Event(), run_id="", checkpoint_path=str(cp_path)))
                if raise_in_run:
                    with self.assertRaises(RuntimeError):
                        backend.run(req)
                else:
                    res = backend.run(req)
                    self.assertEqual(res.text, "ok")
            self.assertEqual(events, ["appserver_closed", "remote_cleanup"])
            self.assertFalse(seen_temp_dirs[0].exists())

    def test_entry_gates_allow_codex_across_launch_butler_and_switch(self) -> None:
        env = self._write_cfg()
        ws_cfg = {"workspaces": {"build-box": str(self.workdir)}, "default": "build-box", "recent": {}}
        fake_env = SimpleNamespace(
            state_dir=self.state_dir,
            profile="test-bot",
            topics=SimpleNamespace(apps={}),
            chat=lambda: "oc_test",
        )
        base_ctx = SimpleNamespace(default_workdir=self.root, work_mode="")

        def fake_resolve(harness_name: str):
            app = SimpleNamespace(spec=SimpleNamespace(title=harness_name), backend=SimpleNamespace())
            return {
                "harness": harness_name,
                "model": "gpt-6-astra",
                "model_key": f"{harness_name}:gpt-6-astra",
                "effort": "",
                "app": app,
                "base": base_ctx,
            }

        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(butler_topics, "load_config", return_value=ws_cfg), \
             mock.patch.object(butler_topics, "backend_capabilities", return_value=SimpleNamespace(redaction=False)):
            app_launch.check_execution_target(str(self.workdir), "codex", "direct")
            with self.assertRaises(ValueError):
                app_launch.check_execution_target(str(self.workdir), "codex", "worktree")
            settings = SimpleNamespace(topic_defaults=TopicDefaults(workspace="build-box", run_mode="direct"))
            with mock.patch.object(butler_topics, "resolve", return_value=fake_resolve("codex")):
                plan = butler_topics.plan_start(fake_env, {"workspace": "build-box"}, settings)
            self.assertIsInstance(plan, dict)
            self.assertEqual(plan["harness"], "codex")
            self.assertEqual(plan["run_mode"], "direct")

            # Butler rejects worktree on remote Codex
            settings_wt = SimpleNamespace(topic_defaults=TopicDefaults(workspace="build-box", run_mode="worktree"))
            with mock.patch.object(butler_topics, "resolve", return_value=fake_resolve("codex")):
                refused_wt = butler_topics.plan_start(fake_env, {"workspace": "build-box"}, settings_wt)
            self.assertIsInstance(refused_wt, str)
            self.assertIn("原目录", refused_wt)

        # Feishu switch card includes codex when target supports it
        form = {
            "models": {
                "agy:g": {"harness": "agy"},
                "claude:c": {"harness": "claude"},
                "codex:x": {"harness": "codex"},
                "pi:p": {"harness": "pi"},
            },
            "selected_workspace": "build-box",
            "remote_harnesses": {"build-box": ["agy", "claude", "codex"]},
        }
        self.assertEqual(set(switch_form.offered(form)), {"agy:g", "claude:c", "codex:x"})

    def test_events_adapter_formats_remote_mcp_tools(self) -> None:
        emitted: list[dict] = []
        adapter = codex_events.CodexEventAdapter(lambda _k, d: emitted.append(d), "main-tid")
        adapter.item("item/started", {
            "type": "mcpToolCall",
            "id": "call-1",
            "server": "win_exec",
            "tool": "win_exec",
            "arguments": {"command": "uname -sr"},
        })
        adapter.item("item/completed", {
            "type": "mcpToolCall",
            "id": "call-2",
            "server": "bridge_turn_files",
            "tool": "turn_write_checkpoint",
            "arguments": {"content": "{}"},
            "status": "completed",
        })
        adapter.item("item/started", {
            "type": "mcpToolCall",
            "id": "call-3",
            "server": "win_exec",
            "tool": "win_grep",
            "arguments": {"query": "needle_text"},
        })
        steps = adapter.steps
        self.assertEqual(steps.get("call-1")["name"], "远端执行")
        self.assertEqual(steps.get("call-1")["detail"], "uname -sr")
        self.assertEqual(steps.get("call-2")["name"], "更新检查点")
        self.assertEqual(steps.get("call-3")["name"], "远端搜索")
        self.assertEqual(steps.get("call-3")["detail"], "needle_text")

    def test_p1_cli_gate_cache_path_anchored_version_and_strict_features(self) -> None:
        ok_features = "\n".join(
            f"{name:<40} stable             true" for name in sorted(remote_exec.KNOWN_ENABLED_FEATURES)
        ) + "\nexperimental_off_flag                    under development  false\n"

        # Create a real non-script fake binary and a #! script wrapper in two distinct PATH dirs
        bin_a = self.root / "bin_a"
        bin_b = self.root / "bin_b"
        bin_a.mkdir()
        bin_b.mkdir()
        fake_bin_a = bin_a / "fake_codex"
        fake_bin_a.write_bytes(b"\x7fELFfake-binary-a")
        fake_bin_a.chmod(0o755)
        fake_bin_b = bin_b / "fake_codex"
        fake_bin_b.write_bytes(b"\x7fELFfake-binary-b-longer")
        fake_bin_b.chmod(0o755)
        wrapper = bin_a / "codex_wrap"
        wrapper.write_text("#!/bin/sh\nexec fake_codex \"$@\"\n", encoding="utf-8")
        wrapper.chmod(0o755)

        # 1) Transient TimeoutExpired must NEVER be cached
        calls = {"n": 0}

        def flaky_runner(argv, **_kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise subprocess.TimeoutExpired(argv, 5.0)
            if "--version" in argv:
                return subprocess.CompletedProcess(argv, 0, stdout="codex-cli 0.177.1\n", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout=ok_features, stderr="")

        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=flaky_runner):
            err1 = remote_exec.check_cli_gate(["fake_codex"], env={"PATH": str(bin_a)}, use_cache=True)
            self.assertIn("TimeoutExpired", err1)
            err2 = remote_exec.check_cli_gate(["fake_codex"], env={"PATH": str(bin_a)}, use_cache=True)
            self.assertEqual(err2, "")
            # Second passing call uses cache (no extra subprocess.run calls)
            before = calls["n"]
            self.assertEqual(remote_exec.check_cli_gate(["fake_codex"], env={"PATH": str(bin_a)}, use_cache=True), "")
            self.assertEqual(calls["n"], before)
            # Different PATH resolving to a different binary must miss cache and probe again
            self.assertEqual(remote_exec.check_cli_gate(["fake_codex"], env={"PATH": str(bin_b)}, use_cache=True), "")
            self.assertGreater(calls["n"], before)

        # 2) Multi-word wrapper command and #! script wrapper must NOT be cached
        wrap_calls = {"n": 0}

        def ok_runner(argv, **_kw):
            wrap_calls["n"] += 1
            if "--version" in argv:
                return subprocess.CompletedProcess(argv, 0, stdout="codex-cli 0.177.1\n", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout=ok_features, stderr="")

        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=ok_runner):
            self.assertEqual(remote_exec.check_cli_gate(["env", "fake_codex"], env={"PATH": str(bin_a)}, use_cache=True), "")
            first = wrap_calls["n"]
            self.assertEqual(remote_exec.check_cli_gate(["env", "fake_codex"], env={"PATH": str(bin_a)}, use_cache=True), "")
            self.assertGreater(wrap_calls["n"], first)
            second = wrap_calls["n"]
            self.assertEqual(remote_exec.check_cli_gate(["codex_wrap"], env={"PATH": str(bin_a)}, use_cache=True), "")
            third = wrap_calls["n"]
            self.assertEqual(remote_exec.check_cli_gate(["codex_wrap"], env={"PATH": str(bin_a)}, use_cache=True), "")
            self.assertGreater(wrap_calls["n"], third)
            self.assertGreater(third, second)

        # 3) Version parsing must be anchored to codex/codex-cli on stdout only (ignore stderr & unrelated warnings)
        def ver_runner(stdout: str, stderr: str, feat_stdout: str = ok_features):
            def _run(argv, **_kw):
                if "--version" in argv:
                    return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr=stderr)
                return subprocess.CompletedProcess(argv, 0, stdout=feat_stdout, stderr="")
            return _run

        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=ver_runner("Node 20.11.0\n", "")):
            self.assertIn("无法从 stdout 解析", remote_exec.check_cli_gate(["codex"], use_cache=False))
        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=ver_runner("", "codex-cli 0.177.1\n")):
            self.assertIn("无法从 stdout 解析", remote_exec.check_cli_gate(["codex"], use_cache=False))
        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=ver_runner("Node 20.11.0\ncodex-cli 0.176.9\n", "")):
            self.assertIn("版本过旧", remote_exec.check_cli_gate(["codex"], use_cache=False))

        # 4) Unparseable feature line or ANSI escape must fail closed instead of silently skipping
        malformed_features = ok_features + "brand_new_feature   [enabled]\n"
        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=ver_runner("codex-cli 0.177.1\n", "", malformed_features)):
            msg = remote_exec.check_cli_gate(["codex"], use_cache=False)
            self.assertIn("无法识别", msg)
        ansi_features = ok_features + "\x1b[32mhidden_feature\x1b[0m stable true\n"
        with mock.patch("covey.backends.codex.remote_exec.subprocess.run", side_effect=ver_runner("codex-cli 0.177.1\n", "", ansi_features)):
            msg = remote_exec.check_cli_gate(["codex"], use_cache=False)
            self.assertIn("无法识别", msg)

    def test_p1_server_flags_bound_to_remote_no_toctou(self) -> None:
        env = self._write_cfg()
        ctx = _make_ctx(self.state_dir, self.workdir)
        cp_path = self.state_dir / "checkpoints" / "cp.json"
        captured_argv: list[list[str]] = []

        class StopAfterStart(RuntimeError):
            pass

        def spy_appserver(argv, cwd, turn_env, **_kw):
            captured_argv.append(list(argv))
            raise StopAfterStart("captured")

        with mock.patch.dict(os.environ, env, clear=False):
            target, err = exec_targets.resolve(self.workdir)
            self.assertEqual(err, "")
            with remote_exec.RemoteTurnFiles(ctx, target, checkpoint_path=str(cp_path), read_only=False) as rf:
                # Simulate TOCTOU: remove exec_targets.json AFTER RemoteTurnFiles is built, BEFORE run_appserver starts!
                self.cfg_file.unlink()
                req = RunRequest(ctx, "hello", inputs=RunInputs(threading.Event(), run_id="", checkpoint_path=str(cp_path)))
                with mock.patch.object(codex_appserver, "AppServer", side_effect=spy_appserver):
                    codex_appserver.run_appserver(req, {}, remote_files=rf)
        self.assertEqual(len(captured_argv), 1)
        argv = captured_argv[0]
        self.assertIn("features.shell_tool=false", argv)
        self.assertIn("features.unified_exec=false", argv)
        self.assertIn('web_search="disabled"', argv)
        # Explicit remote=False ignores disk config completely
        self.assertEqual(codex_appserver.server_flags(ctx, remote=False), ["-c", codex_appserver.QUESTION_FLAG])

    def test_p1_remote_home_no_writeback_concurrency_and_real_eq_home(self) -> None:
        # 1) real == home must fail closed BEFORE scrubbing or overwriting config.toml
        same_home = self.state_dir / "codex-remote-home"
        same_home.mkdir(parents=True)
        (same_home / "AGENTS.md").write_text("owner keep", encoding="utf-8")
        (same_home / "config.toml").write_text("owner_key = 1\n", encoding="utf-8")
        with self.assertRaises(remote_exec.RemoteConfigError):
            remote_exec.prepare_remote_home(self.state_dir, {"CODEX_HOME": str(same_home)})
        self.assertEqual((same_home / "AGENTS.md").read_text(encoding="utf-8"), "owner keep")
        self.assertEqual((same_home / "config.toml").read_text(encoding="utf-8"), "owner_key = 1\n")

        # 2) Non-auth metadata copied read-only (no write-back to owner's real home); auth.json recovers if overwritten
        real_home = self.root / "owner-codex"
        real_home.mkdir()
        (real_home / "auth.json").write_text('{"token":"v1"}', encoding="utf-8")
        (real_home / "models_cache.json").write_text('{"models":["a"]}', encoding="utf-8")
        (real_home / "version.json").write_text('{"v":"1"}', encoding="utf-8")
        (real_home / "installation_id").write_text("id-1", encoding="utf-8")
        (real_home / "model-catalogs").mkdir()
        (real_home / "model-catalogs" / "cat.json").write_text('{"c":1}', encoding="utf-8")
        (real_home / "AGENTS.override.md").write_text("override", encoding="utf-8")
        (real_home / "history.jsonl").write_text("secret prompt\n", encoding="utf-8")

        state2 = self.root / "state2"
        state2.mkdir()
        home = remote_exec.prepare_remote_home(state2, {"CODEX_HOME": str(real_home)})
        self.assertTrue((home / "auth.json").is_symlink())
        for name in ("models_cache.json", "version.json", "installation_id"):
            p = home / name
            self.assertTrue(p.is_file())
            self.assertFalse(p.is_symlink(), f"{name} must be an isolated copy, not a symlink")
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        self.assertTrue((home / "model-catalogs").is_dir())
        self.assertFalse((home / "model-catalogs").is_symlink())
        self.assertEqual(stat.S_IMODE((home / "model-catalogs" / "cat.json").stat().st_mode), 0o600)
        # Writing to isolated copies in remote home must NOT mutate owner's real CODEX_HOME
        (home / "models_cache.json").write_text('{"models":["mutated"]}', encoding="utf-8")
        (home / "model-catalogs" / "cat.json").write_text('{"c":999}', encoding="utf-8")
        self.assertEqual((real_home / "models_cache.json").read_text(encoding="utf-8"), '{"models":["a"]}')
        self.assertEqual((real_home / "model-catalogs" / "cat.json").read_text(encoding="utf-8"), '{"c":1}')

        # Simulate remote Codex replacing auth.json with a stale regular file and planting AGENTS.override.md/history.jsonl
        (home / "auth.json").unlink()
        (home / "auth.json").write_text('{"token":"stale"}', encoding="utf-8")
        (home / "AGENTS.override.md").write_text("stray", encoding="utf-8")
        (home / "history.jsonl").write_text("stray\n", encoding="utf-8")
        (real_home / "auth.json").write_text('{"token":"v2"}', encoding="utf-8")

        remote_exec.prepare_remote_home(state2, {"CODEX_HOME": str(real_home)})
        self.assertTrue((home / "auth.json").is_symlink())
        self.assertEqual((home / "auth.json").read_text(encoding="utf-8"), '{"token":"v2"}')
        self.assertFalse((home / "AGENTS.override.md").exists())
        self.assertFalse((home / "history.jsonl").exists())

        # 3) Concurrent prepare_remote_home calls succeed without race exceptions
        errors: list[BaseException] = []

        def worker():
            try:
                for _ in range(5):
                    remote_exec.prepare_remote_home(state2, {"CODEX_HOME": str(real_home)})
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])

    def test_p1_remote_disables_collab_and_refuses_consult(self) -> None:
        env = self._write_cfg()
        backend = codex_bridge.CodexBackend()
        ctx_remote = _make_ctx(self.state_dir, self.workdir)
        ctx_local = _make_ctx(self.state_dir, self.local_workdir)
        ctx_consult = _make_ctx(self.state_dir, self.workdir, options={TOOL_LIMIT: CONSULT})

        with mock.patch.dict(os.environ, env, clear=False):
            self.assertFalse(backend.capabilities(ctx_remote).collab)
            self.assertTrue(backend.capabilities(ctx_local).collab)
            ref = backend.start_refusal(ctx_consult)
            self.assertIsNotNone(ref)
            self.assertEqual(ref[0], "workdir_missing")
            with mock.patch.object(codex_bridge, "ConsultHome", side_effect=AssertionError("must not enter ConsultHome")):
                with self.assertRaises(remote_exec.RemoteConfigError):
                    backend.run(RunRequest(ctx_consult, "ask", inputs=RunInputs(threading.Event(), run_id="")))

    def test_p2_handoff_and_export_fail_closed_and_merge_flags(self) -> None:
        backend = codex_bridge.CodexBackend()
        ctx = _make_ctx(self.state_dir, self.workdir)
        sid = "11111111-1111-4111-8111-111111111111"

        # 1) Corrupt/missing exec_targets config -> fail closed, never touch owner's CODEX_HOME
        missing = self.root / "missing.json"
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(missing)}, clear=False), \
             mock.patch("covey.backends.codex.handoff.summarize", side_effect=AssertionError("must not summarize")):
            text, outcome = backend.handoff_summary(ctx, sid, "summarize", redact=False)
            self.assertEqual(text, "")
            self.assertIn("配置异常", outcome)
        with mock.patch.dict(os.environ, {"COVEY_EXEC_TARGETS": str(missing)}, clear=False), \
             mock.patch("covey.backends.codex.export.export_turn", side_effect=AssertionError("must not export")):
            self.assertIsNone(backend.export_turn(ctx, sid, 0.0, 1.0))

        # 2) Valid remote target: handoff checks CLI gate and merges DISABLED_FEATURES; export never falls back to owner's rollout_dir
        env = self._write_cfg()
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(remote_exec, "check_cli_gate", return_value="CLI gate failed"):
            text, outcome = backend.handoff_summary(ctx, sid, "summarize", redact=False)
            self.assertEqual(text, "")
            self.assertIn("门禁", outcome)

        seen_extra: list[tuple[str, ...]] = []

        def fake_summarize(_ctx, _sid, _prompt, _env, *, cancel=None, extra_flags=()):
            seen_extra.append(tuple(extra_flags))
            return "summary", "写好了"

        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(remote_exec, "check_cli_gate", return_value=""), \
             mock.patch("covey.backends.codex.handoff.summarize", side_effect=fake_summarize):
            text, outcome = backend.handoff_summary(ctx, sid, "summarize", redact=False)
            self.assertEqual((text, outcome), ("summary", "写好了"))
        self.assertEqual(len(seen_extra), 1)
        self.assertIn("features.shell_tool=false", seen_extra[0])
        self.assertIn("features.multi_agent_v2=false", seen_extra[0])

        seen_dirs: list[Path] = []

        def spy_export(_ctx, _sid, _since, _until, root_dir):
            seen_dirs.append(Path(root_dir))
            return None

        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch("covey.backends.codex.export.export_turn", side_effect=spy_export):
            self.assertIsNone(backend.export_turn(ctx, sid, 0.0, 1.0))
        self.assertEqual(seen_dirs, [self.state_dir / "codex-remote-home" / "sessions"])

        # 3) pull_dir sanitizes traversal topic_id into <state>/tmp/remote-pull/<safe>
        with mock.patch.dict(os.environ, env, clear=False):
            target, _ = exec_targets.resolve(self.workdir)
            ctx_bad_id = _make_ctx(self.state_dir, self.workdir, topic_id="../../escape")
            with remote_exec.RemoteTurnFiles(ctx_bad_id, target, checkpoint_path="", read_only=False) as rf:
                cfg = json.loads(rf.remote_exec_path.read_text(encoding="utf-8"))
                pull = Path(cfg["pull_dir"]).resolve(strict=False)
                base = (self.state_dir / "tmp" / "remote-pull").resolve(strict=False)
                self.assertEqual(pull.parent, base)


class CodexRemoteTurnFilesMcpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.media = self.root / "incoming_media"
        self.media.mkdir()
        self.pull = self.root / "remote-pull"
        self.pull.mkdir()
        self.cp = self.root / "checkpoints" / "cp.json"
        self.cp.parent.mkdir()
        self.outside = self.root / "outside.txt"
        self.outside.write_text("SECRET", encoding="utf-8")
        (self.media / "note.txt").write_text("line1\nline2\n", encoding="utf-8")
        os.symlink(self.outside, self.media / "escape.txt")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_fail_closed_config_validation(self) -> None:
        for bad in (None, {}, {"allow_read_dirs": []}, {"read_only": "false", "allow_read_dirs": []}, {"read_only": False, "allow_read_dirs": "/tmp"}):
            with self.assertRaises(ValueError):
                remote_turn_files.validate_config(bad)

    def test_rw_and_ro_enforcement_and_symlink_blocking(self) -> None:
        srv_rw = remote_turn_files.TurnFilesServer({
            "read_only": False,
            "checkpoint_path": str(self.cp),
            "allow_read_dirs": [str(self.media), str(self.pull)],
        })
        self.assertEqual([t["name"] for t in srv_rw.tools()], ["turn_read_file", "turn_list_dir", "turn_write_checkpoint"])

        # Allowed read + list
        out = srv_rw.call("turn_read_file", {"path": str(self.media / "note.txt")})
        self.assertIn("1: line1", out["content"])
        listed = srv_rw.call("turn_list_dir", {"path": str(self.media)})
        self.assertEqual([e["name"] for e in listed["entries"]], ["escape.txt", "note.txt"])

        # Allowed checkpoint write + read-back
        w_out = srv_rw.call("turn_write_checkpoint", {"content": json.dumps({"phase": "ok", "requires_user": False})})
        self.assertTrue(w_out["ok"])
        self.assertEqual(stat.S_IMODE(self.cp.stat().st_mode), 0o600)
        cp_read = srv_rw.call("turn_read_file", {"path": str(self.cp)})
        self.assertIn('"phase": "ok"', cp_read["content"])

        # Denied: outside file, traversal, symlink escape, non-object JSON checkpoint
        for bad_path in (str(self.outside), str(self.media / ".." / "outside.txt"), str(self.media / "escape.txt"), "note.txt"):
            with self.assertRaises((ValueError, OSError)):
                srv_rw.call("turn_read_file", {"path": bad_path})
        with self.assertRaises(ValueError):
            srv_rw.call("turn_write_checkpoint", {"content": "[1, 2, 3]"})

        # RO server omits and rejects turn_write_checkpoint
        srv_ro = remote_turn_files.TurnFilesServer({
            "read_only": True,
            "checkpoint_path": str(self.cp),
            "allow_read_dirs": [str(self.media)],
        })
        self.assertEqual([t["name"] for t in srv_ro.tools()], ["turn_read_file", "turn_list_dir"])
        with self.assertRaises(ValueError):
            srv_ro.call("turn_write_checkpoint", {"content": "{}"})

    def test_isolated_subprocess_jsonrpc_stdio(self) -> None:
        cfg = self.root / "tf.json"
        cfg.write_text(json.dumps({
            "read_only": False,
            "checkpoint_path": str(self.cp),
            "allow_read_dirs": [str(self.media)],
        }), encoding="utf-8")
        reqs = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "turn_read_file", "arguments": {"path": str(self.outside)}}}),
        ]) + "\n"
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(remote_turn_files.__file__).resolve()), str(cfg)],
            input=reqs,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        replies = [json.loads(line) for line in proc.stdout.strip().splitlines()]
        self.assertEqual(len(replies), 3)
        self.assertEqual([t["name"] for t in replies[1]["result"]["tools"]], ["turn_read_file", "turn_list_dir", "turn_write_checkpoint"])
        self.assertTrue(replies[2]["result"]["isError"])

    def test_p1_symlink_checkpoint_and_in_root_symlink_denied(self) -> None:
        # 1) Pre-existing symlink at checkpoint_path must be rejected at config load (cannot overwrite victim!)
        victim = self.root / "victim.txt"
        victim.write_text("DO_NOT_OVERWRITE", encoding="utf-8")
        sym_cp = self.root / "checkpoints" / "sym_cp.json"
        os.symlink(victim, sym_cp)
        with self.assertRaises(ValueError):
            remote_turn_files.TurnFilesServer({
                "read_only": False,
                "checkpoint_path": str(sym_cp),
                "allow_read_dirs": [str(self.media)],
            })
        self.assertEqual(victim.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")

        # 2) Symlink planted at checkpoint_path AFTER server init must be rejected on both read & write
        late_cp = self.root / "checkpoints" / "late_cp.json"
        srv = remote_turn_files.TurnFilesServer({
            "read_only": False,
            "checkpoint_path": str(late_cp),
            "allow_read_dirs": [str(self.media)],
        })
        os.symlink(victim, late_cp)
        with self.assertRaises((ValueError, OSError)):
            srv.call("turn_write_checkpoint", {"content": '{"phase":"pwn"}'})
        with self.assertRaises((ValueError, OSError)):
            srv.call("turn_read_file", {"path": str(late_cp)})
        self.assertEqual(victim.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")

        # 3) Symlink INSIDE allowed dir pointing to another file INSIDE the same allowed dir must NOT be followed
        in_root_link = self.media / "in_root_link.txt"
        os.symlink(self.media / "note.txt", in_root_link)
        with self.assertRaises((ValueError, OSError)):
            srv.call("turn_read_file", {"path": str(in_root_link)})

    def test_p2_turn_files_bounds_and_invalid_roots(self) -> None:
        # Reject relative paths and "/" in allow_read_dirs and checkpoint_path
        for bad in (
            {"read_only": False, "allow_read_dirs": ["relative/dir"]},
            {"read_only": False, "allow_read_dirs": ["/"]},
            {"read_only": False, "allow_read_dirs": [str(self.media)], "checkpoint_path": "relative.json"},
            {"read_only": False, "allow_read_dirs": [str(self.media)], "checkpoint_path": "/"},
        ):
            with self.assertRaises(ValueError):
                remote_turn_files.validate_config(bad)

        srv = remote_turn_files.TurnFilesServer({
            "read_only": False,
            "checkpoint_path": str(self.cp),
            "allow_read_dirs": [str(self.media)],
        })
        # Reject NaN / Infinity (allow_nan=False)
        with self.assertRaises(ValueError):
            srv.call("turn_write_checkpoint", {"content": '{"x": NaN}'})
        # Reject when indent-normalized JSON exceeds MAX_CHECKPOINT_BYTES even if compact input is smaller
        compact = json.dumps({f"k{i}": i for i in range(30000)}, separators=(",", ":"))
        self.assertLessEqual(len(compact.encode("utf-8")), remote_turn_files.MAX_CHECKPOINT_BYTES)
        with self.assertRaises(ValueError):
            srv.call("turn_write_checkpoint", {"content": compact})

        # _list_dir enforces MAX_OUTPUT_BYTES pagination
        big_dir = self.media / "many"
        big_dir.mkdir()
        for i in range(40):
            (big_dir / f"entry_{i:02d}_{'x' * 150}.txt").write_text("a", encoding="utf-8")
        with mock.patch.object(remote_turn_files, "MAX_OUTPUT_BYTES", 1024):
            listed = srv.call("turn_list_dir", {"path": str(big_dir), "limit": 100})
            self.assertLess(len(listed["entries"]), 40)
            self.assertIsNotNone(listed["next_offset"])
            self.assertFalse(listed["truncated"])


if __name__ == "__main__":
    unittest.main()
