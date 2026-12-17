"""Regression tests for Antigravity (agy) lazy MCP mount detection, stderr diagnostics, and safe auto-retry."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from covey.backends.agy import bridge as agy_bridge
from covey.backends.agy import home as agy_home
from covey.core.harness import BridgeContext, RunCallbacks, RunInputs, RunRequest


SID = "8314409b-7a5a-4901-aa62-a6f614ce3bbc"


def _make_ctx(state_dir: Path, workdir: Path, *, backend_cmd: list[str], options: dict, topic_id: str = "") -> BridgeContext:
    return BridgeContext(
        profile="unit",
        workspace_name="unit",
        default_workdir=workdir,
        workdir=workdir,
        state_dir=state_dir,
        history_path=state_dir / "history.json",
        session_path=state_dir / "session.json",
        sessions_dir=state_dir / "sessions",
        model="",
        effort="",
        timeout=30,
        backend_cmd=backend_cmd,
        skip_permissions=True,
        options=options,
        topic_id=topic_id,
    )


def _make_conv_db(path: Path, gen_rows: list[tuple[int, bytes]], step_rows: list[tuple[int, int, bytes | None]] = ()):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    try:
        con.execute("CREATE TABLE IF NOT EXISTS gen_metadata (idx INTEGER PRIMARY KEY, data BLOB, size INTEGER)")
        con.execute("CREATE TABLE IF NOT EXISTS steps (idx INTEGER PRIMARY KEY, status INTEGER, error_details BLOB)")
        for idx, data in gen_rows:
            con.execute("INSERT OR REPLACE INTO gen_metadata (idx, data, size) VALUES (?, ?, ?)", (idx, data, len(data)))
        for idx, status, err in step_rows:
            con.execute("INSERT OR REPLACE INTO steps (idx, status, error_details) VALUES (?, ?, ?)", (idx, status, err))
        con.commit()
    finally:
        con.close()


def _fake_agy_script(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    os.chmod(path, 0o700)
    return path


class PrivateHomeMcpIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_topic_store_owns_mcp_migrates_symlink_and_cleans_injected_schemas_only(self):
        real_cli = self.root / ".gemini" / "antigravity-cli"
        (real_cli / "mcp" / "bridge").mkdir(parents=True)
        (real_cli / "mcp" / "bridge" / "shared.json").write_text('{"name":"shared"}', encoding="utf-8")
        real_cfg = self.root / ".gemini" / "config"
        real_cfg.mkdir(parents=True)
        (real_cfg / "mcp_config.json").write_text(
            json.dumps({"mcpServers": {"owner_srv": {"command": "/bin/true"}}}),
            encoding="utf-8",
        )

        # Pre-populate a legacy topic store where mcp was a symlink to real_cli/mcp
        topic_store = agy_home.store("topic-lead-1", self.root)
        topic_store.mkdir(parents=True)
        os.symlink(real_cli / "mcp", topic_store / "mcp")

        cfg = {"mcpServers": {"bridge": {"command": sys.executable, "args": ["-c", "pass"], "env": {}}}}
        home = agy_home.PrivateHome(self.root / "state", self.root, cfg, {}, key="topic-lead-1", name_home=self.root)
        with home as private:
            own_mcp = private / ".gemini" / "antigravity-cli" / "mcp"
            self.assertTrue(own_mcp.is_dir())
            self.assertFalse((topic_store / "mcp").is_symlink())
            self.assertEqual(home.required_servers, ("bridge",))
            self.assertGreater(home.mcp_started_at, 0.0)
            # Shared owner schema under real home was never deleted
            self.assertTrue((real_cli / "mcp" / "bridge" / "shared.json").is_file())
            # Simulate schemas left behind by turn 1 (both bridge and an owner server)
            (own_mcp / "bridge").mkdir(parents=True, exist_ok=True)
            (own_mcp / "bridge" / "workspaces_list.json").write_text('{"name":"workspaces_list"}', encoding="utf-8")
            (own_mcp / "owner_srv").mkdir(parents=True, exist_ok=True)
            (own_mcp / "owner_srv" / "custom.json").write_text('{"name":"custom"}', encoding="utf-8")

        # Turn 2: stale bridge schema directory is cleaned before launch, owner_srv is kept
        home2 = agy_home.PrivateHome(self.root / "state", self.root, cfg, {}, key="topic-lead-1", name_home=self.root)
        with home2 as private2:
            own_mcp2 = private2 / ".gemini" / "antigravity-cli" / "mcp"
            self.assertFalse((own_mcp2 / "bridge").exists())
            self.assertTrue((own_mcp2 / "owner_srv" / "custom.json").is_file())
            self.assertEqual(home2.required_servers, ("bridge",))

    def test_unlocked_private_home_does_not_clean_topic_mcp_schemas(self):
        cfg = {"mcpServers": {"bridge": {"command": sys.executable, "args": ["-c", "pass"], "env": {}}}}
        home1 = agy_home.PrivateHome(self.root / "state", self.root, cfg, {}, key="topic-lock-1", name_home=self.root)
        with home1 as private1:
            self.assertIsNotNone(home1.lock)
            bridge_dir = private1 / ".gemini" / "antigravity-cli" / "mcp" / "bridge"
            bridge_dir.mkdir(parents=True, exist_ok=True)
            live_schema = bridge_dir / "topic_read.json"
            live_schema.write_text('{"name":"topic_read"}', encoding="utf-8")

            # Second concurrent PrivateHome cannot claim the topic lock (lock is None); must NOT wipe live schemas
            home2 = agy_home.PrivateHome(self.root / "state", self.root, cfg, {}, key="topic-lock-1", name_home=self.root)
            with home2:
                self.assertIsNone(home2.lock)
                self.assertTrue(live_schema.is_file())


class LazyMcpDetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_inspect_prompt_mcp_detects_missing_block_and_lazy_servers(self):
        db = self.root / ".gemini" / "antigravity-cli" / "conversations" / f"{SID}.db"
        # Reproduces #7527: full prompt snapshot present (<identity> + <user_information>), but NO <mcp_servers>
        no_mcp = b"<identity>Antigravity</identity><user_information>linux</user_information>"
        _make_conv_db(db, [(0, b"small-summary"), (5, no_mcp)])

        info = agy_bridge.inspect_prompt_mcp(self.root, SID, required_servers=("bridge",))
        self.assertTrue(info["checked"])
        self.assertIs(info["has_block"], False)
        self.assertEqual(info["missing_servers"], ["bridge"])

        # left_out also flags all listed tools when <mcp_servers> is absent from a full snapshot
        self.assertEqual(agy_bridge.left_out(self.root, SID, {"bridge": ["topic_read"]}), {"bridge": ["topic_read"]})

        # Mounted lazy MCP block: # bridge -> Lazy: -> workspaces_list
        with_bridge = (
            b"<identity>Antigravity</identity>"
            b"<mcp_servers>\n# bridge\nLazy:\nworkspaces_list\ntopic_read\n</mcp_servers>"
        )
        _make_conv_db(db, [(6, with_bridge)])
        info_ok = agy_bridge.inspect_prompt_mcp(self.root, SID, required_servers=("bridge",), min_gen_idx=5)
        self.assertTrue(info_ok["checked"])
        self.assertIs(info_ok["has_block"], True)
        self.assertEqual(info_ok["missing_servers"], [])

        # Missing win_exec when only bridge is present
        info_win = agy_bridge.inspect_prompt_mcp(self.root, SID, required_servers=("bridge", "win_exec"), min_gen_idx=5)
        self.assertEqual(info_win["missing_servers"], ["win_exec"])

        # min_gen_idx filters out older turns' snapshots (prevents stale DB read)
        info_stale = agy_bridge.inspect_prompt_mcp(self.root, SID, required_servers=("bridge",), min_gen_idx=6)
        self.assertFalse(info_stale["checked"])
        self.assertEqual(info_stale["missing_servers"], [])

    def test_distinguishes_stale_schema_files_and_detects_db_runtime_errors(self):
        db = self.root / ".gemini" / "antigravity-cli" / "conversations" / f"{SID}.db"
        _make_conv_db(
            db,
            [],
            step_rows=[
                (19, 4, b'\x120unknown tool: "call_mcp_tool" \xe2\x80\x94 check spelling'),
                (22, 7, b'\x12,server bridge is not allowed in this context'),
                (23, 4, b'\x12?unknown tool: "mcp__bridge__workspaces_list"'),
            ],
        )
        errs = agy_bridge.db_mcp_step_errors(self.root, SID, step_indices={19, 22, 23}, resumed=True)
        self.assertTrue(any('unknown tool: "call_mcp_tool"' in e for e in errs))
        self.assertTrue(any("server bridge is not allowed" in e for e in errs))
        # Resumed turn with empty step_indices never reads historical steps
        self.assertEqual(agy_bridge.db_mcp_step_errors(self.root, SID, step_indices=set(), resumed=True), [])

        # Stale schema file older than turn start is NOT fresh
        mcp_dir = self.root / ".gemini" / "antigravity-cli" / "mcp" / "bridge"
        mcp_dir.mkdir(parents=True)
        schema = mcp_dir / "workspaces_list.json"
        schema.write_text('{"name":"workspaces_list"}', encoding="utf-8")
        now = time.time()
        os.utime(schema, (now - 120, now - 120))
        self.assertFalse(agy_bridge.schema_dir_fresh(self.root, "bridge", started_at=now))

        # Fresh schema file written during turn IS fresh
        os.utime(schema, (now + 0.5, now + 0.5))
        self.assertTrue(agy_bridge.schema_dir_fresh(self.root, "bridge", started_at=now))

    def test_homes_check_restored_for_lazy_mcp(self):
        cfg = {"mcpServers": {"bridge": {"command": sys.executable, "args": ["-c", "pass"], "env": {}}}}
        ctx = _make_ctx(self.root / "state", self.root, backend_cmd=["agy"], options={"mcp_config": cfg}, topic_id="topic-lazy-check")
        homes = agy_bridge.Homes(ctx)
        try:
            with patch("covey.backends.agy.bridge.Path.home", return_value=self.root):
                turn_env = homes.env({"HOME": str(self.root), "PATH": os.environ.get("PATH", "")})
            db = Path(turn_env["HOME"]) / ".gemini" / "antigravity-cli" / "conversations" / f"{SID}.db"
            _make_conv_db(db, [(0, b"<identity>agy</identity><user_information>linux</user_information>")])
            with self.assertLogs(agy_bridge.__name__, level="WARNING") as logs:
                homes.check(SID)
            self.assertTrue(any("required MCP server bridge" in line for line in logs.output))
        finally:
            homes.close()

    def test_cli_log_mcp_lines_prefers_pid_in_log_dir_and_falls_back_to_cli_log(self):
        cli_dir = self.root / ".gemini" / "antigravity-cli"
        log_dir = cli_dir / "log"
        log_dir.mkdir(parents=True)
        now = time.time()

        # 1. Stale log before turn start is ignored
        stale = log_dir / "cli-20261217_010000.log"
        stale.write_text(
            "I1217 01:00:00.000 1 server.go:3502] Starting language server process with pid 4242\n"
            "W1217 01:00:10.000 1 cache.go:272] Cache(fetchAdminControls): failed: TLS handshake timeout\n",
            encoding="utf-8",
        )
        os.utime(stale, (now - 120, now - 120))
        self.assertEqual(agy_bridge.cli_log_mcp_lines(self.root, now, pid=4242), [])

        # 2. Current PID log vs newer concurrent PID log: must pick exact PID, never cross-read other PID
        ours = log_dir / "cli-20261217_120723.log"
        ours.write_text(
            "I1217 12:07:23.122 52 server.go:3502] Starting language server process with pid 4158718\n"
            'W1217 12:07:33.194 260 cache.go:272] Cache(loadCodeAssistResponse): Post "https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist": net/http: TLS handshake timeout Bearer sk-secret-9999999\n'
            "W1217 12:07:33.195 264 cache.go:272] Cache(fetchAdminControls): Singleflight refresh failed: TLS handshake timeout\n",
            encoding="utf-8",
        )
        other = log_dir / "cli-20261217_120724.log"
        other.write_text(
            "I1217 12:07:24.000 52 server.go:3502] Starting language server process with pid 9999999\n"
            "W1217 12:07:25.000 1 mcp_manager.go:3102] MCP server connection closed unexpectedly for other_srv: signal: terminated\n",
            encoding="utf-8",
        )
        os.utime(ours, (now + 0.2, now + 0.2))
        os.utime(other, (now + 1.0, now + 1.0))  # newer than ours!

        picked = agy_bridge.cli_log_mcp_lines(self.root, now, pid=4158718)
        self.assertTrue(any("loadCodeAssist" in l and "TLS handshake timeout" in l for l in picked))
        self.assertTrue(any("fetchAdminControls" in l for l in picked))
        self.assertFalse(any("other_srv" in l for l in picked))
        self.assertFalse(any("sk-secret-9999999" in l for l in picked))

        # 3. Unknown PID (no matching PID log) does NOT cross-read a log explicitly owned by another PID
        self.assertEqual(agy_bridge.cli_log_mcp_lines(self.root, now, pid=7777777), [])

        # 4. Fallback to cli.log when log/ has no matching cli-*.log
        ours.unlink()
        other.unlink()
        fallback = cli_dir / "cli.log"
        fallback.write_text(
            "W1217 12:07:33.195 264 cache.go:272] Cache(fetchAdminControls): Singleflight refresh failed: timeout\n",
            encoding="utf-8",
        )
        os.utime(fallback, (now + 0.5, now + 0.5))
        fb_lines = agy_bridge.cli_log_mcp_lines(self.root, now, pid=4158718)
        self.assertEqual(len(fb_lines), 1)
        self.assertIn("fetchAdminControls", fb_lines[0])


class SafeMcpAutoRetryAndDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.work = self.root / "work"
        self.work.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _run_backend(self, fake_agy: Path, *, options: dict, topic_id: str = "topic-mcp-retry",
                     session_id: str | None = None, cancel_event: threading.Event | None = None):
        events: list[tuple[str, dict]] = []
        sessions: list[str] = []
        cancel = cancel_event or threading.Event()
        ctx = _make_ctx(self.state, self.work, backend_cmd=[sys.executable, str(fake_agy)],
                        options=options, topic_id=topic_id)
        req = RunRequest(
            context=ctx,
            prompt="帮我查下可用工作区",
            session_id=session_id,
            inputs=RunInputs(run_id="run-1", cancel_event=cancel),
            callbacks=RunCallbacks(
                event=lambda kind, data, _ctrl=None: events.append((kind, data)),
                session=lambda sid: sessions.append(sid),
            ),
        )
        with patch.object(agy_bridge, "MCP_RETRY_DELAY", 0.01), \
             patch.object(agy_bridge, "native_home", return_value=self.root), \
             patch("covey.backends.agy.bridge.Path.home", return_value=self.root):
            backend = agy_bridge.AntigravityBackend()
            with patch.object(backend, "environment", return_value={"HOME": str(self.root), "PATH": os.environ.get("PATH", "")}):
                result = backend.run(req)
        return result, events, sessions

    def test_bridge_missing_no_side_effects_retries_once_and_preserves_redacted_stderr(self):
        counter_file = self.root / "calls.json"
        fake_agy = _fake_agy_script(self.root / "fake_agy.py", f"""
import json, os, sqlite3, sys
from pathlib import Path

counter_path = Path({str(counter_file)!r})
calls = json.loads(counter_path.read_text()) if counter_path.exists() else []
stdin_text = sys.stdin.read()
calls.append({{"argv": sys.argv[1:], "stdin": stdin_text, "home": os.environ.get("HOME", "")}})
counter_path.write_text(json.dumps(calls))
attempt = len(calls)

home = Path(os.environ["HOME"])
db = home / ".gemini" / "antigravity-cli" / "conversations" / "{SID}.db"
db.parent.mkdir(parents=True, exist_ok=True)
con = sqlite3.connect(str(db))
con.execute("CREATE TABLE IF NOT EXISTS gen_metadata (idx INTEGER PRIMARY KEY, data BLOB, size INTEGER)")
con.execute("CREATE TABLE IF NOT EXISTS steps (idx INTEGER PRIMARY KEY, status INTEGER, error_details BLOB)")

print(json.dumps({{"event": "init", "conversation_id": "{SID}"}}), flush=True)
if attempt == 1:
    # Reproduce #7527: missing <mcp_servers>, read_file + failed call_mcp_tool + failed list_resources + secret in stderr
    snap = b"<identity>agy</identity><user_information>linux</user_information>"
    con.execute("INSERT OR REPLACE INTO gen_metadata VALUES (0, ?, ?)", (snap, len(snap)))
    con.execute("INSERT OR REPLACE INTO steps VALUES (2, 4, ?)", (b'unknown tool: "call_mcp_tool"',))
    con.execute("INSERT OR REPLACE INTO steps VALUES (3, 7, ?)", (b'server bridge is not allowed in this context',))
    con.commit()
    con.close()
    sys.stderr.write('W1217 Cache(loadCodeAssistResponse): Post "https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist": net/http: TLS handshake timeout Bearer sk-secret-token-1234567890\\n')
    sys.stderr.write('https://accounts.google.com/o/oauth2/auth?client_id=secret\\n')
    sys.stderr.flush()
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 0, "step_type": "user_input", "state": "DONE"}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 1, "step_type": "tool", "tool_name": "read_file", "state": "DONE", "tool_info": {{"parameters": {{"Path": "/tmp/a.json"}}}}}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 2, "step_type": "tool", "tool_name": "call_mcp_tool", "state": "INVALID", "tool_info": {{"error": "unknown tool: \\"call_mcp_tool\\""}}}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 3, "step_type": "tool", "tool_name": "list_resources", "state": "ERROR", "tool_info": {{"error": "server bridge is not allowed in this context"}}}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"conversation_id": "{SID}", "status": "SUCCESS", "response": "本轮受阻，Bridge MCP 未挂载"}}}}), flush=True)
else:
    # Attempt 2: bridge mounted properly!
    snap = b"<identity>agy</identity><mcp_servers>\\n# bridge\\nLazy:\\nworkspaces_list\\n</mcp_servers>"
    con.execute("INSERT OR REPLACE INTO gen_metadata VALUES (1, ?, ?)", (snap, len(snap)))
    con.commit()
    con.close()
    mcp_dir = home / ".gemini" / "antigravity-cli" / "mcp" / "bridge"
    mcp_dir.mkdir(parents=True, exist_ok=True)
    (mcp_dir / "workspaces_list.json").write_text('{{"name":"workspaces_list"}}')
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 4, "step_type": "user_input", "state": "DONE"}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 5, "step_type": "tool", "tool_name": "call_mcp_tool", "state": "DONE", "tool_info": {{"parameters": {{"ServerName": "bridge", "ToolName": "workspaces_list"}}}}}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"conversation_id": "{SID}", "status": "SUCCESS", "response": "已查到工作区 covey"}}}}), flush=True)
""")
        mcp_cfg = {"mcpServers": {"bridge": {"command": sys.executable, "args": ["-c", "pass"], "env": {}}}}
        result, events, sessions = self._run_backend(fake_agy, options={"mcp_config": mcp_cfg})

        self.assertEqual(result.outcome.status, "completed")
        self.assertEqual(result.text, "已查到工作区 covey")
        self.assertEqual(result.session_id, SID)
        # Session observer called once (session_guard invariant preserved)
        self.assertEqual(sessions, [SID])

        calls = json.loads(counter_file.read_text())
        self.assertEqual(len(calls), 2)
        # Attempt 2 resumes the exact same conversation and tells model MCP was reconnected
        self.assertIn("--conversation", calls[1]["argv"])
        self.assertIn(SID, calls[1]["argv"])
        self.assertIn("bridge", calls[1]["stdin"])

        # Attempt 1 redacted stderr preserved in backend_failure (oauth2 stripped, Bearer secret redacted)
        failures = [d for k, d in events if k == "backend_failure"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["code"], "mcp_unmounted")
        self.assertEqual(failures[0]["stage"], "mcp_check")
        self.assertEqual(failures[0]["exit_code"], 0)
        joined_stderr = "\n".join(failures[0]["stderr"])
        self.assertIn("TLS handshake timeout", joined_stderr)
        self.assertNotIn("sk-secret-token-1234567890", joined_stderr)
        self.assertNotIn("oauth2", joined_stderr)

        # Progress note emitted for retry
        notes = [d["text"] for k, d in events if k == "progress_note"]
        self.assertTrue(any("漏挂必需 MCP" in n and "bridge" in n for n in notes))

    def test_resumed_session_with_system_message_restart_notice_retries_and_recovers(self):
        """Full reproduction of #7527: resumed conversation receives agy's server-restart system_message after
        user_input, misses <mcp_servers> (with loadCodeAssist TLS timeout only in log/cli-*.log, stderr empty),
        must NOT treat system_message as a side effect, retries once in the same conversation and recovers."""
        # Seed pre-existing turn 1 conversation DB inside the topic store (as #7524 left for #7527)
        topic_id = "topic-resumed-7527"
        topic_store = agy_home.store(topic_id, self.root)
        prev_db = topic_store / "conversations" / f"{SID}.db"
        prev_snap = b"<identity>agy</identity><mcp_servers>\n# bridge\nLazy:\ntopic_read\n</mcp_servers>"
        _make_conv_db(prev_db, [(0, prev_snap)], step_rows=[(0, 3, None)])

        counter_file = self.root / "calls_resumed_7527.json"
        fake_agy = _fake_agy_script(self.root / "fake_agy_7527.py", f"""
import json, os, sqlite3, sys
from pathlib import Path

counter_path = Path({str(counter_file)!r})
calls = json.loads(counter_path.read_text()) if counter_path.exists() else []
calls.append({{"argv": sys.argv[1:], "stdin": sys.stdin.read(), "pid": os.getpid()}})
counter_path.write_text(json.dumps(calls))
attempt = len(calls)

home = Path(os.environ["HOME"])
cli_dir = home / ".gemini" / "antigravity-cli"
db = cli_dir / "conversations" / "{SID}.db"
con = sqlite3.connect(str(db))
print(json.dumps({{"event": "init", "conversation_id": "{SID}"}}), flush=True)
if attempt == 1:
    # Write native log/cli-*.log with PID + loadCodeAssist TLS handshake timeout (stderr stays empty!)
    log_dir = cli_dir / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "cli-20261217_120723.log").write_text(
        f"I1217 12:07:23.122 52 server.go:3502] Starting language server process with pid {{os.getpid()}}\\n"
        'W1217 12:07:33.194 260 cache.go:272] Cache(loadCodeAssistResponse): Post "https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist": net/http: TLS handshake timeout\\n'
        "W1217 12:07:33.195 264 cache.go:272] Cache(fetchAdminControls): Singleflight refresh failed: TLS handshake timeout\\n",
        encoding="utf-8",
    )
    snap = b"<identity>agy</identity><user_information>linux</user_information>"
    con.execute("INSERT OR REPLACE INTO gen_metadata VALUES (5, ?, ?)", (snap, len(snap)))
    con.execute("INSERT OR REPLACE INTO steps VALUES (19, 4, ?)", (b'unknown tool: "call_mcp_tool"',))
    con.execute("INSERT OR REPLACE INTO steps VALUES (22, 7, ?)", (b'server bridge is not allowed in this context',))
    con.commit()
    con.close()
    # Resumed turn emits user_input -> system_message (server restart notice) -> read_file -> failed MCP calls
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 12, "step_type": "user_input", "state": "DONE"}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 13, "step_type": "system_message", "state": "DONE"}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 15, "step_type": "tool", "tool_name": "read_file", "state": "DONE", "tool_info": {{"parameters": {{"Path": "/tmp/schema.json"}}}}}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 19, "step_type": "tool", "tool_name": "call_mcp_tool", "state": "INVALID", "tool_info": {{"error": ""}}}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 22, "step_type": "tool", "tool_name": "list_resources", "state": "ERROR", "tool_info": {{"error": ""}}}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"conversation_id": "{SID}", "status": "SUCCESS", "response": "本轮受阻，Bridge MCP 未挂载"}}}}), flush=True)
else:
    snap = b"<identity>agy</identity><mcp_servers>\\n# bridge\\nLazy:\\nworkspaces_list\\nproject_topic_start\\n</mcp_servers>"
    con.execute("INSERT OR REPLACE INTO gen_metadata VALUES (9, ?, ?)", (snap, len(snap)))
    con.commit()
    con.close()
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 26, "step_type": "user_input", "state": "DONE"}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 27, "step_type": "system_message", "state": "DONE"}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 28, "step_type": "tool", "tool_name": "call_mcp_tool", "state": "DONE", "tool_info": {{"parameters": {{"ServerName": "bridge", "ToolName": "workspaces_list"}}}}}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"conversation_id": "{SID}", "status": "SUCCESS", "response": "已为你开启 Mac 会话"}}}}), flush=True)
""")
        mcp_cfg = {"mcpServers": {"bridge": {"command": sys.executable, "args": ["-c", "pass"], "env": {}}}}
        result, events, sessions = self._run_backend(fake_agy, options={"mcp_config": mcp_cfg},
                                                     topic_id=topic_id, session_id=SID)
        calls = json.loads(counter_file.read_text())
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.outcome.status, "completed")
        self.assertEqual(result.text, "已为你开启 Mac 会话")
        self.assertEqual(sessions, [SID])

        # Diagnostic captured loadCodeAssist / fetchAdminControls from log/cli-*.log even with empty stderr
        failures = [d for k, d in events if k == "backend_failure"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["code"], "mcp_unmounted")
        joined = "\n".join(failures[0]["stderr"])
        self.assertIn("loadCodeAssist", joined)
        self.assertIn("fetchAdminControls", joined)

    def test_retry_respects_cap_of_one(self):
        counter_file = self.root / "calls_cap.json"
        fake_agy = _fake_agy_script(self.root / "fake_agy_cap.py", f"""
import json, os, sqlite3, sys
from pathlib import Path

counter_path = Path({str(counter_file)!r})
calls = json.loads(counter_path.read_text()) if counter_path.exists() else []
calls.append(len(calls) + 1)
counter_path.write_text(json.dumps(calls))
home = Path(os.environ["HOME"])
db = home / ".gemini" / "antigravity-cli" / "conversations" / "{SID}.db"
db.parent.mkdir(parents=True, exist_ok=True)
con = sqlite3.connect(str(db))
con.execute("CREATE TABLE IF NOT EXISTS gen_metadata (idx INTEGER PRIMARY KEY, data BLOB, size INTEGER)")
snap = b"<identity>agy</identity><user_information>linux</user_information>"
con.execute("INSERT OR REPLACE INTO gen_metadata VALUES (?, ?, ?)", (len(calls), snap, len(snap)))
con.commit()
con.close()
sys.stderr.write("mcp_manager.go: MCP server bridge failed to start\\n")
print(json.dumps({{"event": "init", "conversation_id": "{SID}"}}), flush=True)
print(json.dumps({{"event": "step_update", "step_update": {{"step_index": len(calls), "step_type": "user_input", "state": "DONE"}}}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": "{SID}", "status": "SUCCESS", "response": f"still missing {{len(calls)}}"}}}}), flush=True)
""")
        mcp_cfg = {"mcpServers": {"bridge": {"command": sys.executable, "args": ["-c", "pass"], "env": {}}}}
        result, events, _sessions = self._run_backend(fake_agy, options={"mcp_config": mcp_cfg})
        calls = json.loads(counter_file.read_text())
        self.assertEqual(len(calls), 2)  # 1 initial + MAX_MCP_RETRIES (1)
        self.assertEqual(result.outcome.status, "completed")
        self.assertEqual(result.text, "still missing 2")
        # Both attempts logged diagnostics
        failures = [d for k, d in events if k == "backend_failure"]
        self.assertEqual(len(failures), 2)
        self.assertTrue(all(f["code"] == "mcp_unmounted" for f in failures))

    def test_side_effect_blocks_auto_retry_but_keeps_diagnostics(self):
        counter_file = self.root / "calls_se.json"
        fake_agy = _fake_agy_script(self.root / "fake_agy_se.py", f"""
import json, os, sqlite3, sys
from pathlib import Path

counter_path = Path({str(counter_file)!r})
calls = json.loads(counter_path.read_text()) if counter_path.exists() else []
calls.append(1)
counter_path.write_text(json.dumps(calls))
home = Path(os.environ["HOME"])
db = home / ".gemini" / "antigravity-cli" / "conversations" / "{SID}.db"
db.parent.mkdir(parents=True, exist_ok=True)
con = sqlite3.connect(str(db))
con.execute("CREATE TABLE IF NOT EXISTS gen_metadata (idx INTEGER PRIMARY KEY, data BLOB, size INTEGER)")
snap = b"<identity>agy</identity><user_information>linux</user_information>"
con.execute("INSERT OR REPLACE INTO gen_metadata VALUES (0, ?, ?)", (snap, len(snap)))
con.commit()
con.close()
sys.stderr.write("MCP server bridge handshake timeout\\n")
print(json.dumps({{"event": "init", "conversation_id": "{SID}"}}), flush=True)
print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 0, "step_type": "user_input", "state": "DONE"}}}}), flush=True)
print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 1, "step_type": "tool", "tool_name": "write_file", "state": "DONE", "tool_info": {{"parameters": {{"Path": "/tmp/x"}}}}}}}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": "{SID}", "status": "SUCCESS", "response": "wrote file then saw missing mcp"}}}}), flush=True)
""")
        mcp_cfg = {"mcpServers": {"bridge": {"command": sys.executable, "args": ["-c", "pass"], "env": {}}}}
        result, events, _sessions = self._run_backend(fake_agy, options={"mcp_config": mcp_cfg})
        calls = json.loads(counter_file.read_text())
        self.assertEqual(len(calls), 1)  # NO retry because write_file had side effect
        self.assertEqual(result.outcome.status, "completed")
        failures = [d for k, d in events if k == "backend_failure"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["code"], "mcp_unmounted")
        self.assertTrue(any("handshake timeout" in l for l in failures[0]["stderr"]))

    def test_win_exec_missing_retries_once_and_succeeds(self):
        counter_file = self.root / "calls_win.json"
        fake_agy = _fake_agy_script(self.root / "fake_agy_win.py", f"""
import json, os, sys
from pathlib import Path

counter_path = Path({str(counter_file)!r})
calls = json.loads(counter_path.read_text()) if counter_path.exists() else []
calls.append(len(calls) + 1)
counter_path.write_text(json.dumps(calls))
attempt = len(calls)

print(json.dumps({{"event": "init", "conversation_id": "{SID}"}}), flush=True)
print(json.dumps({{"event": "step_update", "step_update": {{"step_index": attempt * 10, "step_type": "user_input", "state": "DONE"}}}}), flush=True)
if attempt == 1:
    sys.stderr.write("MCP server win_exec connection closed unexpectedly\\n")
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": attempt * 10 + 1, "step_type": "tool", "tool_name": "list_resources", "state": "ERROR", "tool_info": {{"error": "server win_exec is not allowed in this context"}}}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"conversation_id": "{SID}", "status": "SUCCESS", "response": "win_exec 不可用"}}}}), flush=True)
else:
    print(json.dumps({{"event": "step_update", "step_update": {{"step_index": attempt * 10 + 1, "step_type": "tool", "tool_name": "call_mcp_tool", "state": "DONE", "tool_info": {{"parameters": {{"ServerName": "win_exec", "ToolName": "win_info"}}}}}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"conversation_id": "{SID}", "status": "SUCCESS", "response": "远端节点状态正常"}}}}), flush=True)
""")
        # Inject win_exec through mcp_config (same critical server handling as remote_env)
        mcp_cfg = {"mcpServers": {"win_exec": {"command": sys.executable, "args": ["-c", "pass"], "env": {}}}}
        result, events, _sessions = self._run_backend(fake_agy, options={"mcp_config": mcp_cfg})
        self.assertEqual(len(json.loads(counter_file.read_text())), 2)
        self.assertEqual(result.outcome.status, "completed")
        self.assertEqual(result.text, "远端节点状态正常")
        notes = [d["text"] for k, d in events if k == "progress_note"]
        self.assertTrue(any("win_exec" in n for n in notes))

    def test_completed_turn_with_mcp_stderr_warning_does_not_drop_stderr(self):
        fake_agy = _fake_agy_script(self.root / "fake_agy_warn.py", f"""
import json, sys
sys.stderr.write("W1217 mcp_manager.go:3102] MCP server connection closed unexpectedly for optional_srv: signal: terminated token=abc1234567890\\n")
print(json.dumps({{"event": "init", "conversation_id": "{SID}"}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": "{SID}", "status": "SUCCESS", "response": "done"}}}}), flush=True)
""")
        result, events, _sessions = self._run_backend(fake_agy, options={})
        self.assertEqual(result.outcome.status, "completed")
        self.assertEqual(result.text, "done")
        failures = [d for k, d in events if k == "backend_failure"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["code"], "mcp_stderr_warning")
        self.assertEqual(failures[0]["stage"], "mcp_check")
        joined = "\n".join(failures[0]["stderr"])
        self.assertIn("connection closed unexpectedly", joined)
        self.assertNotIn("abc1234567890", joined)

    def test_cancel_event_stops_mcp_retry_before_second_spawn(self):
        counter_file = self.root / "calls_cancel.json"
        cancel = threading.Event()
        fake_agy = _fake_agy_script(self.root / "fake_agy_cancel.py", f"""
import json, sys
from pathlib import Path
counter_path = Path({str(counter_file)!r})
calls = json.loads(counter_path.read_text()) if counter_path.exists() else []
calls.append(1)
counter_path.write_text(json.dumps(calls))
print(json.dumps({{"event": "init", "conversation_id": "{SID}"}}), flush=True)
print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 0, "step_type": "user_input", "state": "DONE"}}}}), flush=True)
print(json.dumps({{"event": "step_update", "step_update": {{"step_index": 1, "step_type": "tool", "tool_name": "call_mcp_tool", "state": "INVALID", "tool_info": {{"error": "unknown tool: \\"call_mcp_tool\\""}}}}}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": "{SID}", "status": "SUCCESS", "response": "missing"}}}}), flush=True)
""")
        mcp_cfg = {"mcpServers": {"bridge": {"command": sys.executable, "args": ["-c", "pass"], "env": {}}}}

        orig_wait = cancel.wait

        def cancel_during_delay(timeout=None):
            cancel.set()
            return orig_wait(0)

        with patch.object(cancel, "wait", side_effect=cancel_during_delay):
            result, _events, _sessions = self._run_backend(fake_agy, options={"mcp_config": mcp_cfg}, cancel_event=cancel)
        self.assertEqual(len(json.loads(counter_file.read_text())), 1)
        self.assertEqual(result.outcome.status, "cancelled")

    def test_subagent_and_successful_mcp_call_block_retry(self):
        # 1. Subagent step marks side effects
        rows_sub = agy_bridge.StreamRows(None, None, None)
        rows_sub._track_root_mcp_and_effects({"step_index": 1, "step_type": "subagent", "state": "DONE"})
        self.assertTrue(rows_sub.has_side_effects())

        # 2. Successful call_mcp_tool marks side effects and records mounted server
        rows_ok = agy_bridge.StreamRows(None, None, None)
        rows_ok._track_root_mcp_and_effects({
            "step_index": 1,
            "step_type": "tool",
            "tool_name": "call_mcp_tool",
            "state": "ACTIVE",
            "tool_info": {"parameters": {"ServerName": "bridge", "ToolName": "topic_read"}},
        })
        self.assertTrue(rows_ok.has_side_effects())  # fail-closed while in-flight
        rows_ok._track_root_mcp_and_effects({
            "step_index": 1,
            "step_type": "tool",
            "tool_name": "call_mcp_tool",
            "state": "DONE",
            "tool_info": {"parameters": {"ServerName": "bridge", "ToolName": "topic_read"}},
        })
        self.assertTrue(rows_ok.has_side_effects())
        self.assertIn("bridge", rows_ok.mcp_called_ok)

        # 3. Failed call_mcp_tool (INVALID) clears in-flight and has ZERO side effects
        rows_fail = agy_bridge.StreamRows(None, None, None)
        rows_fail._track_root_mcp_and_effects({
            "step_index": 1,
            "step_type": "tool",
            "tool_name": "call_mcp_tool",
            "state": "ACTIVE",
        })
        rows_fail._track_root_mcp_and_effects({
            "step_index": 1,
            "step_type": "tool",
            "tool_name": "call_mcp_tool",
            "state": "INVALID",
            "tool_info": {"error": 'unknown tool: "call_mcp_tool"'},
        })
        self.assertFalse(rows_fail.has_side_effects())
        self.assertTrue(any("call_mcp_tool" in e for e in rows_fail.mcp_errors))

    def test_stale_schema_files_do_not_mask_stderr_mount_failure(self):
        # Shared/stale schema file older than started_at must NOT prevent stderr failure detection
        missing_stale = agy_bridge.missing_servers_from_errors(
            required_servers=("bridge",),
            runtime_errors=(),
            stderr_errors=("W1217 mcp_manager.go:3102] MCP server connection closed unexpectedly for bridge: signal: terminated",),
            schema_fresh={"bridge": False},
        )
        self.assertEqual(missing_stale, ["bridge"])

        # Fresh schema written during THIS turn means server mounted (do not falsely flag from transient stderr)
        missing_fresh = agy_bridge.missing_servers_from_errors(
            required_servers=("bridge",),
            runtime_errors=(),
            stderr_errors=("W1217 mcp_manager.go:3102] MCP server connection closed unexpectedly for bridge: signal: terminated",),
            schema_fresh={"bridge": True},
        )
        self.assertEqual(missing_fresh, [])


if __name__ == "__main__":
    unittest.main()
