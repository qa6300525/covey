import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

from covey.app import model_probe
from covey.core import model_health
from covey_maso.bridge import MasoBackend


class MasoProbeTest(unittest.TestCase):
    def test_probe_model_resolves_default_and_maps_outcomes(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                requests.append(("GET", self.path))
                if self.path == "/api/models/default":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"key": "seed-stable"}).encode())
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                requests.append(("POST", self.path, body))
                if self.path == "/api/providers/seed-stable/test":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"ok": True, "latency_ms": 120, "error": None}).encode())
                elif self.path == "/api/providers/rate-limited/test":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"ok": False, "error": "429 Too Many Requests"}).encode())
                elif self.path == "/api/providers/bad-key/test":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(json.dumps({"detail": "Unauthorized"}).encode())
                elif self.path == "/api/providers/missing/test":
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(json.dumps({"detail": "Provider 'missing' not found."}).encode())
                else:
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "upstream overloaded"}).encode())

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        backend = MasoBackend()
        ctx = SimpleNamespace(options={"maso_port": server.server_port})
        topics = SimpleNamespace(apps={"maso": SimpleNamespace(harness=SimpleNamespace(backend=backend, context=ctx))})

        with tempfile.TemporaryDirectory() as state:
            res_default = model_probe.probe_one(topics, state, "maso", "default", timeout=15)
            self.assertTrue(res_default["ok"])
            self.assertEqual(res_default["error"], "")
            self.assertEqual(model_health.badge(state, "maso", "default")["state"], "healthy")

            res_rl = model_probe.probe_one(topics, state, "maso", "rate-limited", timeout=15)
            self.assertFalse(res_rl["ok"])
            self.assertEqual(res_rl["error"], "rate_limited")

            res_auth = model_probe.probe_one(topics, state, "maso", "bad-key", timeout=15)
            self.assertFalse(res_auth["ok"])
            self.assertEqual(res_auth["error"], "authentication_error")

            res_missing = model_probe.probe_one(topics, state, "maso", "missing", timeout=15)
            self.assertFalse(res_missing["ok"])
            self.assertEqual(res_missing["error"], "root_failed")

            res_503 = model_probe.probe_one(topics, state, "maso", "busy-model", timeout=15)
            self.assertFalse(res_503["ok"])
            self.assertEqual(res_503["error"], "server_fault")

        self.assertEqual(requests[0], ("GET", "/api/models/default"))
        self.assertEqual(requests[1][:2], ("POST", "/api/providers/seed-stable/test"))
        self.assertEqual(requests[1][2], {"timeout_s": 15.0})

    def test_probe_model_reports_server_fault_when_desktop_unreachable(self):
        backend = MasoBackend()
        # Bind and close an ephemeral port to guarantee connection refused
        import socket
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        ctx = SimpleNamespace(options={"maso_port": port})
        ok, err = backend.probe_model(ctx, "seed-stable", timeout=2)
        self.assertFalse(ok)
        self.assertEqual(err, "server_fault")
