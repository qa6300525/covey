"""W51 Wave 2 W2-A (IMP-012): remote execution error classification, copy, failure_detail and auto_retry tests."""
from __future__ import annotations

import http.server
import json
import socketserver
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from covey.app import auto_retry, turn_settle, web_turns
from covey.backends.agy import bridge as agy_bridge
from covey.backends.claude import bridge as claude_bridge
from covey.backends.codex import bridge as codex_bridge
from covey.core import exec_targets, failure, remote_mcp_bridge
from covey.core.harness import BridgeContext, RunResult
from covey.core.result import (
    DETAILS,
    ERROR_CODES,
    FAILURES,
    INCOMPLETE_STATUS,
    RECOVERY,
    STATUS_MESSAGES,
    ExecutionOutcome,
)


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _ctx(root: Path, topic_id: str = "t-imp012") -> BridgeContext:
    state_dir = root / "state"
    topic_dir = state_dir / "topics" / topic_id
    topic_dir.mkdir(parents=True, exist_ok=True)
    return BridgeContext(
        profile="covey",
        default_workdir=root,
        workdir=root,
        state_dir=state_dir,
        sessions_dir=state_dir / "sessions",
        model="",
        effort="",
        timeout=60,
        backend_cmd=["agy"],
        skip_permissions=True,
        topic_id=topic_id,
        workspace_name="mac",
        history_path=topic_dir / "history.jsonl",
        session_path=topic_dir / "session_id",
        options={},
    )


def _target(root: Path, relay_url: str = "https://relay.example.invalid") -> exec_targets.ExecTarget:
    kf = root / "relay.key"
    kf.write_text("dummy-test-key\n", encoding="utf-8")
    return exec_targets.ExecTarget(
        name="mac",
        workdir=root,
        node="mac",
        relay_url=relay_url,
        key_file=kf,
        remote_root="/Users/test/repo",
        direct_relay="on",
    )


class RemoteProbeClassificationTests(unittest.TestCase):
    def test_probe_classifies_offline_and_unregistered_as_remote_offline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = _target(root)
            exec_targets.invalidate_probe_cache(target)

            class _Resp:
                def __init__(self, payload: dict) -> None:
                    self._raw = json.dumps(payload).encode("utf-8")

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self) -> bytes:
                    return self._raw

            with mock.patch("urllib.request.build_opener") as m_open:
                m_open.return_value.open.return_value = _Resp(
                    {"ok": True, "nodes": [{"node": "mac", "online": False, "age_sec": 180}]}
                )
                ok, reason, code = exec_targets.probe_online_detail(target, retry_delays=())
                self.assertFalse(ok)
                self.assertEqual(code, "remote_offline")
                self.assertIn("离线", reason)
                self.assertIn("3 分钟前", reason)

                m_open.return_value.open.return_value = _Resp({"ok": True, "nodes": []})
                ok2, reason2, code2 = exec_targets.probe_online_detail(target, retry_delays=())
                self.assertFalse(ok2)
                self.assertEqual(code2, "remote_offline")
                self.assertIn("尚未上线", reason2)

    def test_probe_429_retries_transiently_and_classifies_as_remote_relay_rate_limited(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = _target(root)
            exec_targets.invalidate_probe_cache(target)

            class _Resp:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self) -> bytes:
                    return json.dumps({"ok": True, "nodes": [{"node": "mac", "online": True, "age_sec": 1}]}).encode("utf-8")

            err_429 = urllib.error.HTTPError(target.relay_url, 429, "Too Many Requests", {"Retry-After": "9"}, None)
            sleeps: list[float] = []

            # 1) Single transient 429 followed by 200 succeeds after backoff capped by MAX_PROBE_RETRY_WAIT.
            with mock.patch("urllib.request.build_opener") as m_open, \
                 mock.patch.object(exec_targets.time, "sleep", side_effect=sleeps.append):
                m_open.return_value.open.side_effect = [err_429, _Resp()]
                ok, reason, code = exec_targets.probe_online_detail(target, retry_delays=(0.5,))
                self.assertTrue(ok)
                self.assertEqual(reason, "")
                self.assertEqual(code, "")
                self.assertEqual(sleeps, [exec_targets.MAX_PROBE_RETRY_WAIT])

            # 2) Persistent 429 fails as remote_relay_rate_limited (never workdir_missing).
            exec_targets.invalidate_probe_cache(target)
            with mock.patch("urllib.request.build_opener") as m_open:
                m_open.return_value.open.side_effect = urllib.error.HTTPError(
                    target.relay_url, 429, "Too Many Requests", {}, None
                )
                ok, reason, code = exec_targets.probe_online_detail(target, retry_delays=())
                self.assertFalse(ok)
                self.assertEqual(code, "remote_relay_rate_limited")
                self.assertIn("HTTP 429", reason)
                self.assertIn("限流", reason)

    def test_probe_timeout_reports_clear_timeout_detail_and_transient_code(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = _target(root)
            exec_targets.invalidate_probe_cache(target)

            with mock.patch("urllib.request.build_opener") as m_open:
                m_open.return_value.open.side_effect = TimeoutError("read timed out")
                ok, reason, code = exec_targets.probe_online_detail(target, retry_delays=())
                self.assertFalse(ok)
                self.assertEqual(code, "remote_relay_transient")
                self.assertIn("超时", reason)

                m_open.return_value.open.side_effect = urllib.error.URLError(TimeoutError("connect timed out"))
                ok2, reason2, code2 = exec_targets.probe_online_detail(target, retry_delays=())
                self.assertFalse(ok2)
                self.assertEqual(code2, "remote_relay_transient")
                self.assertIn("超时", reason2)

            self.assertEqual(exec_targets.classify_probe_error("远端执行端 mac 当前离线"), "remote_offline")
            self.assertEqual(exec_targets.classify_probe_error("中转服务触发限流（HTTP 429）"), "remote_relay_rate_limited")
            self.assertEqual(exec_targets.classify_probe_error("连接中转服务超时（timed out）"), "remote_relay_transient")
            self.assertEqual(exec_targets.classify_probe_error("密钥文件无法读取"), "workdir_missing")

    def test_three_backends_start_refusal_align_offline_429_timeout_and_empty_code_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = _target(root)
            ctx = _ctx(root)
            cases = [
                ((False, "远端执行端 mac 当前离线", "remote_offline"), "remote_offline"),
                ((False, "远端执行端 mac 中转触发限流 HTTP 429", "remote_relay_rate_limited"), "remote_relay_rate_limited"),
                ((False, "连接远端执行端 mac 中转超时", "remote_relay_transient"), "remote_relay_transient"),
                # Empty code returned by stubbed probe must never fall back to workdir_missing.
                ((False, "远端执行端 mac 当前离线", ""), "remote_offline"),
            ]
            for probe_ret, expected_code in cases:
                with self.subTest(expected_code=expected_code, raw_code=probe_ret[2]):
                    with mock.patch.object(exec_targets, "probe_online_detail", return_value=probe_ret):
                        with mock.patch("covey.backends.agy.bridge.remote_resolution", return_value=(target, "")):
                            self.assertEqual(agy_bridge.AntigravityBackend().start_refusal(ctx)[0], expected_code)
                        with mock.patch("covey.backends.claude.bridge.remote_resolution", return_value=(target, "")):
                            self.assertEqual(claude_bridge.ClaudeBackend().start_refusal(ctx)[0], expected_code)
                        with mock.patch("covey.backends.codex.remote_exec.remote_resolution", return_value=(target, "")), \
                             mock.patch("covey.backends.codex.remote_exec.check_cli_gate", return_value=""):
                            self.assertEqual(codex_bridge.CodexBackend().start_refusal(ctx)[0], expected_code)


class ResultCopyFailureAndAutoRetryTests(unittest.TestCase):
    def test_result_tables_keep_legacy_codes_and_cover_workdir_missing_and_remote_codes(self) -> None:
        # Rule 10: ERROR_CODES is strictly additive.
        for code in ("workdir_missing", "remote_relay_transient", "remote_offline", "remote_relay_rate_limited"):
            self.assertIn(code, ERROR_CODES)
            self.assertIn(code, STATUS_MESSAGES)
            self.assertNotEqual(STATUS_MESSAGES[code], INCOMPLETE_STATUS)
            self.assertNotIn("原生会话不可续接", STATUS_MESSAGES[code])
            self.assertIn(code, RECOVERY)
            self.assertNotIn("原生会话不可续接", RECOVERY[code])
            self.assertIn(code, DETAILS)
            self.assertIn(code, FAILURES)
            self.assertIn("{label}", FAILURES[code])

        # Verify turn_settle settles these outcomes without falling back to INCOMPLETE_STATUS.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctx = _ctx(root)
            cp = root / "checkpoint.json"
            for code in ("workdir_missing", "remote_offline", "remote_relay_transient", "remote_relay_rate_limited"):
                with self.subTest(code=code):
                    outcome = ExecutionOutcome(
                        "failed", code, cleanup_confirmed=True, protection_confirmed=True, session_untouched=True
                    )
                    detail = f"detail for {code}"
                    run_result = RunResult(outcome.summary(detail), None, True, None, outcome, failure_detail=detail)
                    turn = turn_settle.TurnResult()
                    job = SimpleNamespace(
                        message_id="m1", job_id=1, topic_id="t-imp012", chat_id="oc_test",
                        checkpoint_path=str(cp), cancel_event=threading.Event(),
                        cancel_requested_by="", interrupted=False,
                        result_backend="agy", harness_id="agy", model="",
                        session_id=None, native_session_claims=(),
                        native_question_deferred=False,
                        paused_question_delivery=None,
                        butler=False, lead=False, steward=False,
                    )
                    sessions = SimpleNamespace(
                        protect_session=lambda *a, **kw: None,
                        keeps=lambda *a, **kw: False,
                        finalize_session_from_worker=lambda *a, **kw: True,
                    )
                    runtime = SimpleNamespace(log=lambda *a, **kw: None)
                    turn_settle.settle_turn(
                        turn, run_result, ctx, job,
                        sessions=sessions, session_id=None, revision=1, runtime=runtime, prefix="test",
                    )
                    self.assertEqual(turn.status, "failed")
                    self.assertEqual(turn.status_message, STATUS_MESSAGES[code])
                    self.assertNotIn("原生会话不可续接", turn.status_message)
                    self.assertEqual(turn.failure_detail, detail)

    def test_failure_view_and_web_turns_surface_failure_detail_and_legacy_status_lookup(self) -> None:
        now = time.time()
        # 1) All four codes are allowed in SAID_TOO and surface failure_detail on card & web.
        for code in ("workdir_missing", "remote_offline", "remote_relay_transient", "remote_relay_rate_limited"):
            self.assertIn(code, failure.SAID_TOO)

        rec_429 = {
            "job_id": 12,
            "topic_id": "t1",
            "status": "failed",
            "execution_status": "failed",
            "failure_code": "remote_relay_rate_limited",
            "status_message": STATUS_MESSAGES["remote_relay_rate_limited"],
            "failure_detail": "远端执行端 mac 的中转服务触发限流（HTTP 429），这一轮没有开始。",
            "auto_retry_state": "pending",
            "auto_retry_kind": "remote_relay_rate_limited",
            "auto_retry_attempt": 1,
            "auto_retry_at": now + 30,
        }
        view_429 = failure.failure_view(rec_429, now=now)
        self.assertIsNotNone(view_429)
        self.assertIn("限流（HTTP 429）", view_429["title"])
        self.assertIn("自动重试（第 1/2 次）", view_429["title"])
        self.assertEqual(view_429["actions"], ["retry", "diagnose"])
        self.assertIn("远端执行端 mac 的中转服务触发限流（HTTP 429）", view_429["detail"])
        web_429 = web_turns.failure_of(rec_429)
        self.assertIsNotNone(web_429)
        self.assertEqual(web_429["auto_retry"]["kind"], "remote_relay_rate_limited")
        self.assertEqual(web_429["auto_retry"]["total"], 2)

        # 2) Legacy record without failure_code still classifies from STATUS_MESSAGES.
        for code in ("workdir_missing", "remote_offline", "remote_relay_rate_limited"):
            legacy = {
                "job_id": 13,
                "topic_id": "t1",
                "status": "failed",
                "execution_status": "failed",
                "status_message": STATUS_MESSAGES[code],
            }
            self.assertEqual(failure.failure_code(legacy), code)

    def test_auto_retry_never_retries_remote_offline_but_retries_transient_and_429(self) -> None:
        self.assertNotIn("remote_offline", auto_retry.KINDS)
        self.assertNotIn("workdir_missing", auto_retry.KINDS)
        self.assertIn(auto_retry.REMOTE_RELAY_TRANSIENT, auto_retry.KINDS)
        self.assertIn(auto_retry.REMOTE_RELAY_RATE_LIMITED, auto_retry.KINDS)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctx = _ctx(root)
            harness = SimpleNamespace(
                backend=SimpleNamespace(),
                spec=SimpleNamespace(name="agy"),
                name="agy",
            )
            job = SimpleNamespace(
                message_id="m1",
                job_id=21,
                topic_id="t-imp012",
                cancel_event=threading.Event(),
                timeout=0,
                tool_trace=SimpleNamespace(total=0),
                verified_result_key="",
                auto_fallback=None,
                model="",
                effort="",
                turn_source=None,
            )

            def _plan_for(code: str):
                outcome = ExecutionOutcome(
                    "failed", code, cleanup_confirmed=True, protection_confirmed=True, session_untouched=True
                )
                turn = SimpleNamespace(outcome=outcome, verified_delivery=None, limit=None)
                return auto_retry.plan(harness, ctx, job, turn, now=1000.0)

            self.assertIsNone(_plan_for("remote_offline"))
            self.assertIsNone(_plan_for("workdir_missing"))

            planned_transient = _plan_for("remote_relay_transient")
            self.assertIsNotNone(planned_transient)
            self.assertEqual(planned_transient.kind, auto_retry.REMOTE_RELAY_TRANSIENT)
            self.assertEqual(planned_transient.attempt, 1)

            planned_429 = _plan_for("remote_relay_rate_limited")
            self.assertIsNotNone(planned_429)
            self.assertEqual(planned_429.kind, auto_retry.REMOTE_RELAY_RATE_LIMITED)
            self.assertEqual(planned_429.attempt, 1)
            self.assertGreaterEqual(planned_429.due_at, 1030.0)


class RemoteMcpBridge429AndTimeoutTests(unittest.TestCase):
    def test_remote_mcp_bridge_429_and_timeout_respect_rule6(self) -> None:
        hits: dict[str, int] = {}
        mode = {"kind": "429_once"}

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args) -> None:
                pass

            def _send(self, code: int, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                tool = str(data.get("tool") or "")
                hits[tool] = hits.get(tool, 0) + 1
                if mode["kind"] == "429_once":
                    if tool == "win_read" and hits[tool] >= 2:
                        self._send(200, {"call_id": "cid-429-ok"})
                        return
                    self._send(429, {"error": "rate limited"}, {"Retry-After": "1"})
                    return
                if mode["kind"] == "429_always":
                    self._send(429, {"error": "too many requests"})
                    return
                self._send(200, {"call_id": "cid-ok"})

            def do_GET(self) -> None:
                self._send(200, {"status": "done", "result": {"ok": True}})

        srv = _ThreadedHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        with tempfile.TemporaryDirectory() as td:
            bridge = remote_mcp_bridge.RelayBridge(f"http://127.0.0.1:{port}/openapi", "fake-key", "mac", Path(td))
            try:
                with mock.patch.object(remote_mcp_bridge.time, "sleep"):
                    # 1) Read-only tool retries HTTP 429 and succeeds.
                    mode["kind"] = "429_once"
                    self.assertTrue(bridge.invoke_remote("win_read", {"path": "a.py"})["ok"])
                    self.assertEqual(hits["win_read"], 2)

                    # 2) Write tool strictly never auto-retries on HTTP 429 (Rule 6) and gives clear Chinese copy.
                    hits.clear()
                    mode["kind"] = "429_always"
                    with self.assertRaises(RuntimeError) as wctx:
                        bridge.invoke_remote("win_write", {"path": "a.py", "content": "x"})
                    self.assertNotIsInstance(wctx.exception, remote_mcp_bridge.UncertainWriteError)
                    self.assertIn("中转限流（HTTP 429）", str(wctx.exception))
                    self.assertEqual(hits["win_write"], 1)

                    # 3) Persistent 429 on read tool also raises clear Chinese copy after retries.
                    with self.assertRaises(RuntimeError) as rctx:
                        bridge.invoke_remote("win_read", {"path": "a.py"})
                    self.assertIn("中转限流（HTTP 429）", str(rctx.exception))
                    self.assertEqual(hits["win_read"], 3)

                # 4) Socket timeout produces explicit timeout wording; write raises UncertainWriteError.
                fake_conn = mock.Mock()
                fake_conn.sock = None
                fake_conn.connect.side_effect = TimeoutError("handshake timed out")
                with mock.patch.object(bridge.pool, "_checkout", return_value=(fake_conn, False)), \
                     mock.patch.object(remote_mcp_bridge.time, "sleep"):
                    with self.assertRaises(TimeoutError) as t_read:
                        bridge.pool.request_json("GET", f"http://127.0.0.1:{port}/openapi/sync/exec/nodes", "k", retries=0, idempotent=True)
                    self.assertIn("中转请求超时", str(t_read.exception))

                    with self.assertRaises(remote_mcp_bridge.UncertainWriteError) as t_write:
                        bridge.pool.request_json("POST", f"http://127.0.0.1:{port}/openapi/sync/exec/call", "k", {}, retries=0, idempotent=False)
                    self.assertIn("中转请求超时", str(t_write.exception))
                    self.assertIn("已禁止自动重试", str(t_write.exception))
            finally:
                bridge.close()
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
