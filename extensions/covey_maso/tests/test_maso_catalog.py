import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

from covey.core.harness import RunRequest
from covey.core.reply_state import ReplyError
from covey_maso.bridge import MasoBackend


class MasoCatalogTest(unittest.TestCase):
    def test_menu_selection_reaches_create_session(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                requests.append(self.path)
                self.send_response(200)
                self.end_headers()
                rows = [{"key": "select-key", "display_name": "Model A", "model_name": "upstream-code",
                         "compatible": True, "deprecated": None},
                        {"key": "retired", "compatible": True, "deprecated": True},
                        {"key": "future-version", "compatible": False}]
                self.wfile.write(json.dumps(rows).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, body))
                self.send_response(503)
                self.end_headers()

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        backend = MasoBackend()
        ctx = SimpleNamespace(model="default", options={"maso_port": server.server_port}, workdir=Path.cwd())
        catalog = backend.model_catalog(ctx)
        self.assertEqual({key: row["display_name"] for key, row in catalog.items()},
                         {"default": "MASO 默认模型", "select-key": "Model A"})
        for model in catalog:
            ctx.model = model
            with self.assertRaisesRegex(ReplyError, "503"):
                backend.run(RunRequest(ctx, "hello"))
        self.assertEqual(requests[0], "/api/models")
        self.assertEqual([path for path, _ in requests[1:]], ["/api/sessions"] * 2)
        self.assertNotIn("model", requests[1][1])
        self.assertEqual(requests[2][1]["model"], "select-key")
