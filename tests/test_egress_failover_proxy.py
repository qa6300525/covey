"""Tests for H1 egress_failover_proxy fixes, optional digest quota watermark, and per-backend fallback filtering."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import socket
import socketserver
import ssl
import tempfile
import threading
import types
import unittest
from unittest import mock


def _load_egress_module():
    script = Path(__file__).resolve().parents[1] / "scripts" / "egress_failover_proxy.py"
    spec = importlib.util.spec_from_file_location("egress_failover_proxy", script)
    mod = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class _ScriptedUpstreamProxy(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self.hits = 0
        self.requests: list[bytes] = []
        self._lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _ScriptedUpstreamHandler)

    @property
    def port(self) -> int:
        return int(self.server_address[1])


class _ScriptedUpstreamHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(3.0)
        buf = bytearray()
        try:
            while b"\r\n\r\n" not in buf and len(buf) < 65536:
                chunk = self.request.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
        except OSError:
            return
        req = bytes(buf)
        with self.server._lock:  # type: ignore[attr-defined]
            self.server.hits += 1  # type: ignore[attr-defined]
            self.server.requests.append(req)  # type: ignore[attr-defined]
        self.server.handler_fn(self.request, req)  # type: ignore[attr-defined]


def _echo_connect_handler(sock: socket.socket, req: bytes) -> None:
    if req.startswith(b"CONNECT "):
        sock.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        try:
            data = sock.recv(4096)
            if data:
                sock.sendall(b"ECHO:" + data)
        except OSError:
            pass
    else:
        body = b"OK-HTTP"
        sock.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Length: "
            + str(len(body)).encode("ascii")
            + b"\r\nConnection: close\r\n\r\n"
            + body
        )


def _reject_502_handler(sock: socket.socket, _req: bytes) -> None:
    sock.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")


def _eof_handler(_sock: socket.socket, _req: bytes) -> None:
    return


class _ServerFixture:
    def __init__(self, server):
        self.server = server
        self.thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self.server

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)


def _connect_via_proxy(port: int, payload: bytes = b"ping") -> tuple[bytes, bytes]:
    with socket.create_connection(("127.0.0.1", port), timeout=3.0) as s:
        s.settimeout(3.0)
        s.sendall(b"CONNECT example.test:443 HTTP/1.1\r\nHost: example.test:443\r\n\r\n")
        head = bytearray()
        while b"\r\n\r\n" not in head:
            c = s.recv(4096)
            if not c:
                break
            head.extend(c)
        if b" 200 " not in bytes(head):
            return bytes(head), b""
        s.sendall(payload)
        body = s.recv(4096)
        return bytes(head), body


def _http_get_via_proxy(port: int) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=3.0) as s:
        s.settimeout(3.0)
        s.sendall(b"GET http://example.test/ping HTTP/1.1\r\nHost: example.test\r\n\r\n")
        out = bytearray()
        while True:
            try:
                c = s.recv(4096)
            except OSError:
                break
            if not c:
                break
            out.extend(c)
        return bytes(out)


class EgressFailoverProxyH1Tests(unittest.TestCase):
    def test_single_primary_failure_counts_strictly_once_and_two_failures_open_circuit(self):
        mod = _load_egress_module()
        now = [1000.0]
        primary_mode = ["fail"]

        def primary_handler(sock: socket.socket, req: bytes) -> None:
            if primary_mode[0] == "fail":
                _reject_502_handler(sock, req)
            else:
                _echo_connect_handler(sock, req)

        with tempfile.TemporaryDirectory() as td:
            qfile = Path(td) / "quota.json"
            quota = mod.BackupQuotaLedger(qfile, limit_gib=80.0, warn_gib=60.0)
            with _ServerFixture(_ScriptedUpstreamProxy(primary_handler)) as primary, \
                    _ServerFixture(_ScriptedUpstreamProxy(_echo_connect_handler)) as backup:
                ctrl = mod.FailoverController(
                    f"http://user:primarysecret@127.0.0.1:{primary.port}",
                    f"http://user:backupsecret@127.0.0.1:{backup.port}",
                    quota=quota,
                    fail_threshold=2,
                    cooldown_seconds=60.0,
                    connect_timeout=1.5,
                    probe_target="daily-cloudcode-pa.googleapis.com:443",
                    probe_timeout=2.0,
                    probe_tls=False,
                    clock=lambda: now[0],
                )
                with _ServerFixture(mod.FailoverProxyServer(("127.0.0.1", 0), ctrl)) as proxy:
                    port = proxy.server_address[1]

                    # 1st primary failure: counted strictly ONCE -> circuit stays CLOSED
                    head, body = _connect_via_proxy(port, b"req1")
                    self.assertIn(b"200 Connection Established", head)
                    self.assertEqual(body, b"ECHO:req1")
                    st1 = ctrl.status()
                    self.assertEqual(st1["consecutive_primary_fails"], 1)
                    self.assertEqual(st1["primary_failures_total"], 1)
                    self.assertFalse(st1["circuit_open"])
                    self.assertEqual(st1["circuit_state"], "closed")
                    self.assertEqual(st1["active_route"], "primary")
                    self.assertEqual(st1["failovers_total"], 0)
                    self.assertEqual(primary.hits, 1)
                    self.assertEqual(backup.hits, 1)

                    # 2nd consecutive primary failure: circuit OPENS for 60s
                    head, body = _connect_via_proxy(port, b"req2")
                    self.assertIn(b"200 Connection Established", head)
                    self.assertEqual(body, b"ECHO:req2")
                    st2 = ctrl.status()
                    self.assertEqual(st2["consecutive_primary_fails"], 2)
                    self.assertEqual(st2["primary_failures_total"], 2)
                    self.assertTrue(st2["circuit_open"])
                    self.assertEqual(st2["circuit_state"], "open")
                    self.assertEqual(st2["active_route"], "backup")
                    self.assertEqual(st2["failovers_total"], 1)
                    self.assertEqual(st2["circuit_remaining_s"], 60.0)
                    self.assertEqual(primary.hits, 2)
                    self.assertEqual(backup.hits, 2)

                    # 3rd request during 60s cooldown goes DIRECTLY to backup (primary untouched)
                    now[0] += 15.0
                    self.assertFalse(ctrl.needs_probe())
                    self.assertFalse(ctrl.maybe_probe_primary())
                    head, body = _connect_via_proxy(port, b"req3")
                    self.assertIn(b"200 Connection Established", head)
                    self.assertEqual(body, b"ECHO:req3")
                    self.assertEqual(primary.hits, 2)
                    self.assertEqual(backup.hits, 3)

                    # Still inside cooldown at +59s -> no early probe, no 15s oscillation
                    now[0] += 44.0
                    self.assertFalse(ctrl.needs_probe())
                    self.assertFalse(ctrl.maybe_probe_primary())
                    self.assertEqual(primary.hits, 2)

                    # At +60s cooldown elapsed -> half_open; probe FAILS because primary still rejects CONNECT
                    now[0] += 1.0
                    self.assertTrue(ctrl.needs_probe())
                    self.assertEqual(ctrl.status()["circuit_state"], "half_open")
                    self.assertFalse(ctrl.maybe_probe_primary())
                    self.assertEqual(primary.hits, 3)
                    self.assertIn(b"CONNECT daily-cloudcode-pa.googleapis.com:443 HTTP/1.1", primary.requests[-1])
                    # Failed probe extends cooldown another 60s
                    st_ext = ctrl.status()
                    self.assertTrue(st_ext["circuit_open"])
                    self.assertEqual(st_ext["circuit_state"], "open")
                    self.assertEqual(st_ext["circuit_remaining_s"], 60.0)
                    self.assertEqual(st_ext["probe_failures_total"], 1)

                    # Restore primary and advance another 60s -> real CONNECT probe passes -> auto failback!
                    primary_mode[0] = "ok"
                    now[0] += 60.0
                    self.assertTrue(ctrl.needs_probe())
                    self.assertTrue(ctrl.maybe_probe_primary())
                    st_rec = ctrl.status()
                    self.assertFalse(st_rec["circuit_open"])
                    self.assertEqual(st_rec["circuit_state"], "closed")
                    self.assertEqual(st_rec["active_route"], "primary")
                    self.assertEqual(st_rec["consecutive_primary_fails"], 0)
                    self.assertEqual(st_rec["probe_successes_total"], 1)

                    # Next request goes to primary (backup untouched)
                    head, body = _connect_via_proxy(port, b"req4")
                    self.assertIn(b"200 Connection Established", head)
                    self.assertEqual(body, b"ECHO:req4")
                    self.assertEqual(backup.hits, 3)

                    # Zero credentials in /healthz response
                    raw_status = json.dumps(ctrl.status())
                    self.assertNotIn("primarysecret", raw_status)
                    self.assertNotIn("backupsecret", raw_status)

    def test_probe_primary_runs_tls_handshake_with_server_hostname(self):
        mod = _load_egress_module()
        now = [500.0]

        with tempfile.TemporaryDirectory() as td:
            quota = mod.BackupQuotaLedger(Path(td) / "quota.json", limit_gib=80.0, warn_gib=60.0)
            with _ServerFixture(_ScriptedUpstreamProxy(_echo_connect_handler)) as primary:
                ctrl = mod.FailoverController(
                    f"http://u:pw@127.0.0.1:{primary.port}",
                    "http://u:bpw@127.0.0.1:9",
                    quota=quota,
                    fail_threshold=1,
                    cooldown_seconds=60.0,
                    probe_target="daily-cloudcode-pa.googleapis.com:443",
                    probe_timeout=3.0,
                    probe_tls=True,
                    clock=lambda: now[0],
                )
                ctrl.record_primary_failure()
                self.assertTrue(ctrl.status()["circuit_open"])

                # Simulate TLS handshake failure over an open CONNECT tunnel -> probe MUST fail
                fake_ctx_fail = mock.MagicMock()
                fake_ctx_fail.wrap_socket.side_effect = ssl.SSLError("handshake timeout")
                with mock.patch.object(mod.ssl, "create_default_context", return_value=fake_ctx_fail):
                    self.assertFalse(ctrl.probe_primary())
                self.assertTrue(ctrl.status()["circuit_open"])
                self.assertEqual(ctrl.status()["probe_failures_total"], 1)

                # Simulate TLS handshake success -> verify server_hostname & circuit closes
                seen_host = []

                def _wrap_ok(sock, *, server_hostname=None):
                    seen_host.append(server_hostname)
                    return sock

                fake_ctx_ok = mock.MagicMock()
                fake_ctx_ok.wrap_socket.side_effect = _wrap_ok
                with mock.patch.object(mod.ssl, "create_default_context", return_value=fake_ctx_ok):
                    self.assertTrue(ctrl.probe_primary())
                self.assertEqual(seen_host, ["daily-cloudcode-pa.googleapis.com"])
                self.assertFalse(ctrl.status()["circuit_open"])
                self.assertEqual(ctrl.status()["probe_successes_total"], 1)

    def test_non_connect_http_requires_real_upstream_response_header(self):
        mod = _load_egress_module()
        now = [200.0]

        for label, bad_handler in (("eof", _eof_handler), ("502", _reject_502_handler)):
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                quota = mod.BackupQuotaLedger(Path(td) / "quota.json", limit_gib=80.0, warn_gib=60.0)
                with _ServerFixture(_ScriptedUpstreamProxy(bad_handler)) as primary, \
                        _ServerFixture(_ScriptedUpstreamProxy(_echo_connect_handler)) as backup:
                    ctrl = mod.FailoverController(
                        f"http://127.0.0.1:{primary.port}",
                        f"http://127.0.0.1:{backup.port}",
                        quota=quota,
                        fail_threshold=2,
                        cooldown_seconds=60.0,
                        connect_timeout=1.5,
                        probe_tls=False,
                        clock=lambda: now[0],
                    )
                    with _ServerFixture(mod.FailoverProxyServer(("127.0.0.1", 0), ctrl)) as proxy:
                        port = proxy.server_address[1]
                        resp = _http_get_via_proxy(port)
                        self.assertIn(b"HTTP/1.1 200 OK", resp)
                        self.assertTrue(resp.endswith(b"OK-HTTP"))
                        st = ctrl.status()
                        # Must NOT have called record_primary_ok(); must record strictly 1 failure
                        self.assertEqual(st["consecutive_primary_fails"], 1)
                        self.assertEqual(st["primary_failures_total"], 1)
                        self.assertFalse(st["circuit_open"])

    def test_60gib_warning_and_80gib_hard_cap_persistence_and_month_rollover(self):
        mod = _load_egress_module()
        t_dec = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc).timestamp()
        t_jan = dt.datetime(2027, 1, 1, 0, 1, tzinfo=dt.timezone.utc).timestamp()
        now = [t_dec]

        with tempfile.TemporaryDirectory() as td:
            qfile = Path(td) / "quota.json"
            ledger = mod.BackupQuotaLedger(qfile, limit_gib=80.0, warn_gib=60.0, now_fn=lambda: now[0])
            self.assertTrue(ledger.allowed())
            self.assertFalse(ledger.snapshot()["warn_reached"])

            with self.assertLogs("egress_failover_proxy", level="WARNING") as cm:
                # 59 GiB: no warning yet
                self.assertTrue(ledger.add(59 * mod.GIB))
                self.assertFalse(ledger.snapshot()["warn_reached"])
                # +2 GiB = 61 GiB: crosses 60 GiB warning once & force-flushes
                self.assertTrue(ledger.add(2 * mod.GIB))
                self.assertTrue(ledger.snapshot()["warn_reached"])
                self.assertFalse(ledger.snapshot()["exhausted"])
                # +1 GiB = 62 GiB: does NOT spam warning again
                self.assertTrue(ledger.add(1 * mod.GIB))
                # +18 GiB = 80 GiB: crosses 80 GiB hard cap -> returns False & force-flushes
                self.assertFalse(ledger.add(18 * mod.GIB))
                self.assertTrue(ledger.snapshot()["exhausted"])
                self.assertFalse(ledger.allowed())

            warn_logs = [m for m in cm.output if "warning threshold" in m]
            cap_logs = [m for m in cm.output if "hard cap reached" in m]
            self.assertEqual(len(warn_logs), 1)
            self.assertEqual(len(cap_logs), 1)

            # Verify persisted JSON & 0600 mode & reload fidelity
            self.assertEqual(os.stat(qfile).st_mode & 0o777, 0o600)
            saved = json.loads(qfile.read_text(encoding="utf-8"))
            self.assertEqual(saved["month"], "2026-12")
            self.assertTrue(saved["warn_reached"])
            self.assertTrue(saved["exhausted"])
            reloaded = mod.BackupQuotaLedger(qfile, limit_gib=80.0, warn_gib=60.0, now_fn=lambda: now[0])
            self.assertFalse(reloaded.allowed())
            self.assertTrue(reloaded.snapshot()["warn_reached"])

            # Month rollover resets cleanly
            now[0] = t_jan
            self.assertTrue(reloaded.allowed())
            snap_jan = reloaded.snapshot()
            self.assertEqual(snap_jan["month"], "2027-01")
            self.assertEqual(snap_jan["backup_bytes"], 0)
            self.assertFalse(snap_jan["warn_reached"])
            self.assertFalse(snap_jan["exhausted"])


class DigestEgressQuotaTests(unittest.TestCase):
    def test_default_off_when_env_unset_and_renders_watermarks_when_configured(self):
        from covey.app import digest as app_digest
        from covey.cards import digest as card_digest

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("COVEY_EGRESS_QUOTA_FILE", None)
            self.assertEqual(app_digest.egress_quota_view(), {})
            self.assertEqual(card_digest.daily_lines({}), [])

        now = dt.datetime(2026, 12, 17, 13, 0, tzinfo=dt.timezone.utc).timestamp()
        with tempfile.TemporaryDirectory() as td:
            qfile = Path(td) / "quota.json"
            with mock.patch.dict(os.environ, {"COVEY_EGRESS_QUOTA_FILE": str(qfile)}):
                # Normal usage
                qfile.write_text(json.dumps({
                    "month": "2026-12", "backup_gib": 12.5, "warn_gib": 60.0, "limit_gib": 80.0,
                    "warn_reached": False, "exhausted": False,
                }), encoding="utf-8")
                view = app_digest.egress_quota_view(now)
                lines = card_digest.daily_lines({"egress_quota": view})
                self.assertEqual(lines, ["备线出口本月用量：12.50 / 80 GiB"])

                # >= 60 GiB warning
                qfile.write_text(json.dumps({
                    "month": "2026-12", "backup_gib": 65.25, "warn_gib": 60.0, "limit_gib": 80.0,
                    "warn_reached": True, "exhausted": False,
                }), encoding="utf-8")
                view_w = app_digest.egress_quota_view(now)
                lines_w = card_digest.daily_lines({"egress_quota": view_w})
                self.assertTrue(any("预警" in ln and "65.25 / 80 GiB" in ln for ln in lines_w))

                # >= 80 GiB exhausted
                qfile.write_text(json.dumps({
                    "month": "2026-12", "backup_gib": 80.0, "warn_gib": 60.0, "limit_gib": 80.0,
                    "warn_reached": True, "exhausted": True,
                }), encoding="utf-8")
                view_e = app_digest.egress_quota_view(now)
                lines_e = card_digest.daily_lines({"egress_quota": view_e})
                self.assertTrue(any("已达上限" in ln and "硬熔断回主线" in ln for ln in lines_e))


class PerBackendFallbackFilteringTests(unittest.TestCase):
    def test_butler_model_choice_filters_unlisted_fallbacks_per_backend(self):
        from covey.app import butler_model_choice
        from covey.core import model_health

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            lm = state / "launch-models"
            lm.mkdir(parents=True)
            (lm / "claude.json").write_text(json.dumps({
                "models": {"auto/claude-opus-5-5": {"levels": ["high"], "default": "high"}}
            }), encoding="utf-8")
            (lm / "agy.json").write_text(json.dumps({
                "models": {"gemini-4-neon": {"levels": ["high"], "default": "high"}}
            }), encoding="utf-8")
            (lm / "codex.json").write_text(json.dumps({
                "models": {"gpt-6.3-astra": {"levels": ["medium"], "default": "medium"}}
            }), encoding="utf-8")

            # Mark primary models in cooldown so resolve() enters fallback selection
            model_health.observe(state, "agy", "gemini-4-neon", status="failed", error="model_unavailable", cooldown=True)
            model_health.observe(state, "claude", "auto/claude-opus-5-5", status="failed", error="rate_limited", cooldown=True)

            logs: list[str] = []

            def _make_app(name: str, default_model: str, fb: tuple[str, ...]):
                ctx = types.SimpleNamespace(
                    state_dir=state,
                    default_workdir=state,
                    model=default_model,
                    effort="",
                    options={"fallback_models": fb},
                )
                return types.SimpleNamespace(
                    spec=types.SimpleNamespace(name=name, title=name),
                    harness=types.SimpleNamespace(context=ctx),
                    models=types.SimpleNamespace(configured_context=lambda base: base),
                )

            # Even if choices somehow still contained stale codex:gpt-6-astra, filter_listed_fallbacks must exclude it!
            choices = {
                "agy:gemini-4-neon": {"harness": "agy", "model": "gemini-4-neon", "levels": ["high"], "default": "high"},
                "claude:auto/claude-opus-5-5": {"harness": "claude", "model": "auto/claude-opus-5-5", "levels": ["high"], "default": "high"},
                "codex:gpt-6-astra": {"harness": "codex", "model": "gpt-6-astra", "levels": ["medium"], "default": "medium"},
                "codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra", "levels": ["medium"], "default": "medium"},
            }
            apps = {
                "agy": _make_app("agy", "gemini-4-neon", ("codex:gpt-6-astra", "codex:gpt-6.3-astra")),
                "claude": _make_app("claude", "auto/claude-opus-5-5", ("codex:gpt-6-astra", "codex:gpt-6.3-astra")),
                "codex": _make_app("codex", "gpt-6.3-astra", ("claude:auto/claude-fable-5-2", "agy:gemini-4-neon")),
            }
            topics = types.SimpleNamespace(
                default="agy",
                apps=apps,
                runtime=types.SimpleNamespace(log=logs.append),
            )
            defaults = types.SimpleNamespace(harness="agy", model="gemini-4-neon", effort="")

            with mock.patch.object(butler_model_choice, "available_models", return_value=choices), \
                    mock.patch.object(butler_model_choice, "launch_defaults", return_value=None):
                picked = butler_model_choice.resolve(topics, state, "oc_owner", defaults, {}, probe=False)
                self.assertIsInstance(picked, dict)
                self.assertEqual(picked["harness"], "codex")
                self.assertEqual(picked["model"], "gpt-6.3-astra")
                self.assertTrue(any("codex:gpt-6-astra" in line for line in logs))

                # Also verify claude harness filters its unlisted fallback_models
                logs.clear()
                picked_claude = butler_model_choice.resolve(
                    topics, state, "oc_owner", types.SimpleNamespace(harness="claude", model="auto/claude-opus-5-5", effort=""),
                    {}, probe=False,
                )
                self.assertIsInstance(picked_claude, dict)
                self.assertEqual(picked_claude["harness"], "codex")
                self.assertEqual(picked_claude["model"], "gpt-6.3-astra")
                self.assertTrue(any("codex:gpt-6-astra" in line for line in logs))

                # Also verify codex harness filters unlisted claude:auto/claude-fable-5-2
                model_health.observe(state, "codex", "gpt-6.3-astra", status="failed", error="rate_limited", cooldown=True)
                model_health.observe(state, "agy", "gemini-4-neon", status="ok")
                logs.clear()
                picked_codex = butler_model_choice.resolve(
                    topics, state, "oc_owner", types.SimpleNamespace(harness="codex", model="gpt-6.3-astra", effort=""),
                    {}, probe=False,
                )
                self.assertIsInstance(picked_codex, dict)
                self.assertEqual(picked_codex["harness"], "agy")
                self.assertEqual(picked_codex["model"], "gemini-4-neon")
                self.assertTrue(any("claude:auto/claude-fable-5-2" in line for line in logs))

    def test_runs_same_harness_fallbacks_filters_unlisted_models(self):
        from covey.app.runs import Runs

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            lm = state / "launch-models"
            lm.mkdir(parents=True)
            (lm / "codex.json").write_text(json.dumps({
                "models": {
                    "gpt-6.3-astra": {"levels": ["medium"], "default": "medium"},
                    "gpt-6.2-astra": {"levels": ["medium"], "default": "medium"},
                }
            }), encoding="utf-8")
            logs: list[str] = []
            runs = object.__new__(Runs)
            runs.harness = types.SimpleNamespace(spec=types.SimpleNamespace(name="codex"))
            runs.runtime = types.SimpleNamespace(log=logs.append)
            ctx = types.SimpleNamespace(
                state_dir=state,
                default_workdir=state,
                model="gpt-6.3-astra",
                effort="medium",
                options={"fallback_models": ("codex:gpt-6-astra", "codex:gpt-6.2-astra")},
            )
            cands = runs._same_harness_fallbacks(ctx, {"gpt-6.3-astra"})
            self.assertEqual([m for m, _ in cands], ["gpt-6.2-astra"])
            self.assertTrue(any("codex:gpt-6-astra" in line for line in logs))


if __name__ == "__main__":
    unittest.main()
