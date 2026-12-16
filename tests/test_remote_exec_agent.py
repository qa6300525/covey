"""Tests for scripts/remote_exec_agent.py (multi-root aliases, macOS zsh/PATH, process-group kill, concurrency)."""
from __future__ import annotations

import http.server
import importlib.util
import json
import os
import plistlib
import queue
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
AGENT_PATH = REPO / "scripts" / "remote_exec_agent.py"
TEMPLATES_DIR = REPO / "scripts" / "remote_exec_templates"


def _load_agent_module():
    spec = importlib.util.spec_from_file_location("covey_remote_exec_agent", AGENT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


agent = _load_agent_module()


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class RemoteExecAgentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.root_a = self.root / "proj-alpha"
        self.root_b = self.root / "proj-beta"
        self.outside = self.root / "outside-secret"
        self.root_a.mkdir()
        self.root_b.mkdir()
        self.outside.mkdir()
        (self.root_a / "hello.txt").write_text("alpha line 1\nalpha line 2\n", encoding="utf-8")
        (self.root_b / "notes.md").write_text("beta note\n", encoding="utf-8")
        (self.outside / "secret.txt").write_text("do not read\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_roots_file_aliases_resolution_and_win_info(self) -> None:
        roots_file = self.root / "roots.json"
        roots_file.write_text(json.dumps({
            "default": "beta",
            "roots": [
                {"alias": "alpha", "path": str(self.root_a), "note": "Primary code"},
                {"alias": "beta", "path": str(self.root_b), "note": "Secondary docs"},
            ],
        }), encoding="utf-8")

        entries, default_hint = agent.load_roots_config(str(roots_file), [f"alpha={self.root_a}"])
        self.assertEqual(default_hint, "beta")
        self.assertEqual([e.alias for e in entries], ["alpha", "beta"])

        ex = agent.WorkspaceExecutor(entries, default_root=default_hint, read_workers=4)
        self.assertEqual(ex.default_root, self.root_b)
        self.assertEqual(ex.resolve_path("notes.md", must_exist=True), self.root_b / "notes.md")
        self.assertEqual(ex.resolve_path("@alpha/hello.txt", must_exist=True), self.root_a / "hello.txt")
        self.assertEqual(ex.resolve_path("alpha:hello.txt", must_exist=True), self.root_a / "hello.txt")
        self.assertEqual(ex.resolve_path(str(self.root_a / "hello.txt"), must_exist=True), self.root_a / "hello.txt")

        with self.assertRaises(ValueError):
            ex.resolve_path(str(self.outside / "secret.txt"))
        with self.assertRaises(ValueError):
            ex.resolve_path("@alpha/../outside-secret/secret.txt")

        info = ex.dispatch("win_info", {})
        self.assertEqual(info["default_root"], str(self.root_b))
        self.assertEqual(info["root_aliases"], {"alpha": str(self.root_a), "beta": str(self.root_b)})
        self.assertEqual(len(info["root_entries"]), 2)
        self.assertEqual(info["concurrency"]["read_workers"], 4)
        self.assertEqual(info["concurrency"]["write_lock_granularity"], "root")

    def test_duplicate_alias_in_roots_file_rejected(self) -> None:
        roots_file = self.root / "bad-roots.json"
        roots_file.write_text(json.dumps({
            "roots": [
                {"alias": "dup", "path": str(self.root_a)},
                {"alias": "dup", "path": str(self.root_b)},
            ],
        }), encoding="utf-8")
        with self.assertRaises(ValueError):
            agent.load_roots_config(str(roots_file))

    def test_macos_zsh_homebrew_path_and_linux_shell_selection(self) -> None:
        mac_env = agent.build_exec_env({"HOME": "/Users/user", "PATH": "/usr/bin:/bin"}, system_name="Darwin")
        parts = mac_env["PATH"].split(os.pathsep)
        self.assertEqual(parts[0], "/opt/homebrew/bin")
        self.assertIn("/opt/homebrew/sbin", parts)
        self.assertIn("/usr/local/bin", parts)
        self.assertIn("/Users/user/.local/bin", parts)

        linux_env = agent.build_exec_env({"HOME": "/home/user", "PATH": "/usr/bin:/bin"}, system_name="Linux")
        lparts = linux_env["PATH"].split(os.pathsep)
        self.assertEqual(lparts[0], "/home/user/.local/bin")
        self.assertNotIn("/opt/homebrew/bin", lparts)

        with mock.patch.object(Path, "is_file", autospec=True, side_effect=lambda self_p: str(self_p) in ("/bin/zsh", "/bin/bash")):
            self.assertEqual(
                agent.WorkspaceExecutor._resolve_shell_argv("echo hi", "auto", mac_env, "Darwin"),
                ["/bin/zsh", "-c", "echo hi"],
            )
            self.assertEqual(
                agent.WorkspaceExecutor._resolve_shell_argv("echo hi", "auto", linux_env, "Linux"),
                ["/bin/bash", "-c", "echo hi"],
            )
            self.assertEqual(
                agent.WorkspaceExecutor._resolve_shell_argv("echo hi", "zsh", linux_env, "Linux"),
                ["/bin/zsh", "-c", "echo hi"],
            )

    def test_exec_timeout_kills_entire_process_group(self) -> None:
        if os.name == "nt":
            self.skipTest("POSIX process group test")
        pid_file = self.root_a / "child.pid"
        ex = agent.WorkspaceExecutor([str(self.root_a)])
        # Spawn a child sleep process and record its PID, then wait; timeout=1s must kill child too.
        py_code = f"import os,time,pathlib; pathlib.Path({json.dumps(str(pid_file))}).write_text(str(os.getpid())); time.sleep(30)"
        cmd = f"{sys.executable} -c '{py_code}' & wait"
        res = ex.dispatch("win_exec", {"command": cmd, "cwd": str(self.root_a), "timeout_sec": 1})
        self.assertTrue(res["timed_out"])
        if pid_file.is_file():
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())
            time.sleep(0.15)
            with self.assertRaises(ProcessLookupError):
                os.kill(child_pid, 0)

    def test_per_root_write_lock_serializes_same_root_and_parallelizes_distinct_roots(self) -> None:
        ex = agent.WorkspaceExecutor([f"a={self.root_a}", f"b={self.root_b}"])
        active_by_root: dict[str, int] = {"a": 0, "b": 0}
        max_by_root: dict[str, int] = {"a": 0, "b": 0}
        active_total = 0
        max_total = 0
        guard = threading.Lock()
        both_running = threading.Barrier(2, timeout=3.0)

        def fake_dispatch(tool: str, args: dict):
            nonlocal active_total, max_total
            tag = "a" if str(args.get("cwd", "")).startswith("@a") else "b"
            with guard:
                active_by_root[tag] += 1
                max_by_root[tag] = max(max_by_root[tag], active_by_root[tag])
                active_total += 1
                max_total = max(max_total, active_total)
            try:
                if args.get("barrier"):
                    both_running.wait()
                else:
                    time.sleep(0.12)
                return {"ok": True, "tag": tag}
            finally:
                with guard:
                    active_by_root[tag] -= 1
                    active_total -= 1

        with mock.patch.object(ex, "dispatch", side_effect=fake_dispatch):
            # 1) Same root -> strictly serialized
            threads = [
                threading.Thread(target=ex.execute_locked, args=("win_exec", {"cwd": "@a", "command": "noop"}))
                for _ in range(3)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
            self.assertEqual(max_by_root["a"], 1)

            # 2) Distinct roots -> run in parallel (barrier proves simultaneous execution)
            t1 = threading.Thread(target=ex.execute_locked, args=("win_exec", {"cwd": "@a", "command": "noop", "barrier": True}))
            t2 = threading.Thread(target=ex.execute_locked, args=("win_exec", {"cwd": "@b", "command": "noop", "barrier": True}))
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)
            self.assertGreaterEqual(max_total, 2)

    def test_read_pool_eliminates_head_of_line_blocking_during_slow_exec(self) -> None:
        ex = agent.WorkspaceExecutor([f"a={self.root_a}", f"b={self.root_b}"], read_workers=4)
        pending: queue.Queue[dict] = queue.Queue()
        results: dict[str, tuple[float, dict]] = {}
        results_lock = threading.Lock()
        all_done = threading.Event()
        expected_ids = {"exec-slow", "ro-1", "ro-2", "ro-3", "ro-4"}

        # Queue 1 slow write/exec first, immediately followed by 4 read-only calls.
        pending.put({
            "call_id": "exec-slow",
            "tool": "win_exec",
            "args": {"cwd": "@a", "command": f"{sys.executable} -c 'import time; time.sleep(0.6)'", "timeout_sec": 10},
        })
        for i in range(1, 5):
            pending.put({
                "call_id": f"ro-{i}",
                "tool": "win_read",
                "args": {"path": "@a/hello.txt"},
            })

        class RelayHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args) -> None:
                pass

            def _send_json(self, code: int, obj: dict) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if "/sync/exec/poll" in self.path:
                    try:
                        call = pending.get(timeout=0.1)
                        self._send_json(200, {"ok": True, "call": call})
                    except queue.Empty:
                        self._send_json(200, {"ok": True, "call": None})
                    return
                self._send_json(404, {"ok": False})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if "/sync/exec/heartbeat" in self.path:
                    self._send_json(200, {"ok": True})
                    return
                if "/sync/exec/result" in self.path:
                    cid = str(body.get("call_id") or "")
                    with results_lock:
                        results[cid] = (time.monotonic(), body)
                        if expected_ids.issubset(results.keys()):
                            all_done.set()
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"ok": False})

        srv = _ThreadedHTTPServer(("127.0.0.1", 0), RelayHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        stop = threading.Event()
        agent_thread = threading.Thread(
            target=agent.run_agent,
            args=(f"http://127.0.0.1:{port}/openapi/node/mac", "fake-key", "mac", ex),
            kwargs={"poll_wait_ms": 200, "read_workers": 4, "stop_event": stop},
            daemon=True,
        )
        agent_thread.start()
        try:
            self.assertTrue(all_done.wait(timeout=10.0), f"timed out waiting for calls; got {list(results.keys())}")
            stop.set()
            agent_thread.join(timeout=5.0)
            for cid in expected_ids:
                self.assertTrue(results[cid][1]["ok"], f"{cid} failed: {results[cid][1]}")
            exec_done_at = results["exec-slow"][0]
            # Every read-only call MUST finish before the 0.6s slow win_exec finishes (proving zero HoL blocking).
            for i in range(1, 5):
                ro_done_at = results[f"ro-{i}"][0]
                self.assertLess(ro_done_at, exec_done_at, f"ro-{i} was blocked behind exec-slow")
        finally:
            stop.set()
            srv.shutdown()
            srv.server_close()

    def test_launch_templates_are_valid(self) -> None:
        plist_data = plistlib.loads((TEMPLATES_DIR / "com.covey.remote-agent.plist.template").read_bytes())
        self.assertEqual(plist_data["Label"], "com.covey.remote-agent")
        self.assertIn("--roots-file", plist_data["ProgramArguments"])

        roots_sample = json.loads((TEMPLATES_DIR / "roots.example.json").read_text(encoding="utf-8"))
        self.assertIn("roots", roots_sample)

        sh_path = TEMPLATES_DIR / "run-remote-agent.sh.template"
        proc = subprocess.run(["bash", "-n", str(sh_path)], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_hardened_sensitive_paths_and_win_open_security(self) -> None:
        ex = agent.WorkspaceExecutor([f"alpha={self.root_a}"], open_cache_dir=self.root / "open-cache")
        for rel in (".env", ".env.prod", "secrets.json", "auth.json", "cert.pem", "priv.key"):
            fp = self.root_a / rel
            fp.write_text("secret", encoding="utf-8")
            with self.assertRaises(PermissionError):
                ex.dispatch("win_pull_file", {"path": str(fp)})
            with self.assertRaises(PermissionError):
                ex.dispatch("win_open", {"path": str(fp)})

        gnupg = self.root_a / ".gnupg" / "secring.gpg"
        gnupg.parent.mkdir(parents=True)
        gnupg.write_text("gpg", encoding="utf-8")
        with self.assertRaises(PermissionError):
            ex.dispatch("win_open", {"path": str(gnupg)})

        cmd_file = self.root_a / "bad.command"
        cmd_file.write_text("#!/bin/sh\necho boom\n", encoding="utf-8")
        with self.assertRaises(PermissionError):
            ex.dispatch("win_open", {"path": str(cmd_file), "reveal": False})

        with self.assertRaises(ValueError):
            ex.dispatch("win_open", {"path": str(self.outside / "secret.txt")})

        miss = ex.dispatch("win_open", {"path": str(self.root_a / "nope.html"), "allow_missing": True})
        self.assertFalse(miss["opened"])
        self.assertEqual(miss["reason"], "not_found")

        mismatch = ex.dispatch("win_open", {
            "path": str(self.root_a / "hello.txt"),
            "require_sha256": "0" * 64,
        })
        self.assertFalse(mismatch["opened"])
        self.assertEqual(mismatch["reason"], "hash_mismatch")

        with (
            mock.patch("platform.system", return_value="Darwin"),
            mock.patch("subprocess.Popen") as popen_mock,
        ):
            ok = ex.dispatch("win_open", {"path": str(self.root_a / "hello.txt"), "reveal": True})
            self.assertTrue(ok["opened"])
            popen_mock.assert_called_once_with(
                ["open", "-R", str(self.root_a / "hello.txt")],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def test_win_push_file_chunked_cache_isolation_and_open(self) -> None:
        import base64 as _b64

        cache_dir = self.root / "open-cache"
        ex = agent.WorkspaceExecutor([f"alpha={self.root_a}"], open_cache_dir=cache_dir)
        payload = b"<!doctype html><html><body>" + (b"x" * 2048) + b"</body></html>"
        cache_key = "a" * 24

        with self.assertRaises(ValueError):
            ex.dispatch("win_push_file", {
                "cache_key": "../escape",
                "filename": "a.html",
                "offset": 0,
                "total_size": 1,
                "data_b64": "YQ==",
                "eof": True,
            })
        with self.assertRaises(PermissionError):
            ex.dispatch("win_push_file", {
                "cache_key": cache_key,
                "filename": ".env.local",
                "offset": 0,
                "total_size": 1,
                "data_b64": "YQ==",
                "eof": True,
            })
        with self.assertRaises(PermissionError):
            ex.dispatch("win_push_file", {
                "cache_key": cache_key,
                "filename": "evil.command",
                "offset": 0,
                "total_size": 1,
                "data_b64": "YQ==",
                "eof": True,
                "open_after": True,
                "reveal": False,
            })

        part1 = payload[:1024]
        part2 = payload[1024:]
        r1 = ex.dispatch("win_push_file", {
            "cache_key": cache_key,
            "filename": "报告_v2.html",
            "offset": 0,
            "total_size": len(payload),
            "data_b64": _b64.b64encode(part1).decode("ascii"),
            "eof": False,
        })
        self.assertFalse(r1["eof"])
        self.assertEqual(r1["next_offset"], 1024)

        with self.assertRaises(ValueError):
            ex.dispatch("win_push_file", {
                "cache_key": cache_key,
                "filename": "报告_v2.html",
                "offset": 512,
                "total_size": len(payload),
                "data_b64": _b64.b64encode(part2).decode("ascii"),
                "eof": True,
            })

        with (
            mock.patch("platform.system", return_value="Darwin"),
            mock.patch("subprocess.Popen") as popen_mock,
        ):
            r2 = ex.dispatch("win_push_file", {
                "cache_key": cache_key,
                "filename": "报告_v2.html",
                "offset": 1024,
                "total_size": len(payload),
                "data_b64": _b64.b64encode(part2).decode("ascii"),
                "eof": True,
                "open_after": True,
                "reveal": False,
            })
        self.assertTrue(r2["eof"])
        self.assertTrue(r2["opened"])
        dest = Path(r2["cached_path"])
        self.assertEqual(dest.name, "报告_v2.html")
        self.assertEqual(dest.read_bytes(), payload)
        popen_mock.assert_called_once_with(
            ["open", str(dest)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


if __name__ == "__main__":
    unittest.main()
