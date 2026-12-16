"""Tests for cross-host file preview, adaptive image compression, HTML preview packaging, and remote Mac open."""
from __future__ import annotations

import base64
import gzip
import hashlib
import http.server
import importlib.util
import io
import json
import os
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import web_local_ops
from covey.core import cross_paths

REPO = Path(__file__).resolve().parent.parent
AGENT_PATH = REPO / "scripts" / "remote_exec_agent.py"


def _load_agent_module():
    spec = importlib.util.spec_from_file_location("covey_remote_exec_agent_for_web_ops", AGENT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


agent_mod = _load_agent_module()


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _FakeExecRelay:
    """In-memory /sync/exec/* HTTP relay backed directly by a real WorkspaceExecutor instance."""

    def __init__(self, node: str, executor, *, online: bool = True, reject_tools: set[str] | None = None) -> None:
        self.node = node
        self.executor = executor
        self.online = online
        self.reject_tools = set(reject_tools or ())
        self.calls: list[tuple[str, dict]] = []
        self._results: dict[str, dict] = {}
        self._seq = 0
        self._lock = threading.Lock()
        relay = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _send_json(self, code: int, data: dict) -> None:
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path.startswith("/openapi/sync/exec/nodes"):
                    self._send_json(200, {
                        "ok": True,
                        "nodes": [{
                            "node": relay.node,
                            "online": relay.online,
                            "age_sec": 1.0 if relay.online else 999.0,
                            "info": {"os": "Darwin"},
                        }],
                    })
                    return
                if self.path.startswith("/openapi/sync/exec/result"):
                    from urllib.parse import parse_qs, urlsplit
                    qs = parse_qs(urlsplit(self.path).query)
                    cid = (qs.get("call_id") or [""])[0]
                    with relay._lock:
                        rec = relay._results.get(cid)
                    if not rec:
                        self._send_json(200, {"ok": False, "status": "expired", "error": "missing"})
                    else:
                        self._send_json(200, rec)
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if self.path == "/openapi/sync/exec/call":
                    tool = str(body.get("tool") or "")
                    args = body.get("args") if isinstance(body.get("args"), dict) else {}
                    with relay._lock:
                        relay._seq += 1
                        cid = f"{relay._seq:024x}"
                        relay.calls.append((tool, args))
                    try:
                        if tool in relay.reject_tools:
                            raise ValueError(f"不支持的远端工具：{tool}")
                        res = relay.executor.execute_locked(tool, args)
                        rec = {"ok": True, "call_id": cid, "status": "done", "call_ok": True, "result": res, "error": ""}
                    except Exception as exc:
                        rec = {
                            "ok": True,
                            "call_id": cid,
                            "status": "error",
                            "call_ok": False,
                            "result": None,
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    with relay._lock:
                        relay._results[cid] = rec
                    self._send_json(200, {"ok": True, "call_id": cid})
                    return
                if self.path == "/openapi/sync/exec/cancel":
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"error": "not found"})

        self._srv = _ThreadedHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._srv.server_address[1]}/openapi"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()
        self._thread.join(timeout=3)


def _fake_ops(owner_id: str = "ou_owner"):
    return SimpleNamespace(
        runtime=SimpleNamespace(
            owner_open_id=owner_id,
            access=SimpleNamespace(is_owner=lambda uid: uid == owner_id),
        )
    )


def _make_large_png_bytes(width: int = 1600, height: int = 1000) -> bytes:
    """Create a noisy PNG larger than 700 KiB so Pillow adaptive WebP compression is exercised."""
    from PIL import Image

    raw = os.urandom(width * height * 3)
    img = Image.frombytes("RGB", (width, height), raw)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class WebLocalOpsCrossHostTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.local_home = self.root / "local-home"
        self.mac_home = self.root / "mac-home"
        self.open_cache = self.root / "mac-open-cache"
        self.local_repo = self.local_home / "repos" / "urm"
        self.mac_repo = self.mac_home / "Documents" / "urm"
        self.mac_only_dir = self.mac_home / "Documents" / "mac-only"
        self.placeholder = self.local_home / "covey-data" / "remote-workspaces" / "mac-only"
        self.local_only_dir = self.local_home / "rubrics-only"
        for d in (self.local_repo, self.mac_repo, self.mac_only_dir, self.placeholder, self.local_only_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.key_file = self.root / "relay.key"
        self.key_file.write_text("fake-test-relay-key", encoding="utf-8")

        self.executor = agent_mod.WorkspaceExecutor(
            [f"urm={self.mac_repo}", f"maconly={self.mac_only_dir}"],
            default_root="urm",
            open_cache_dir=self.open_cache,
        )
        self.relay = _FakeExecRelay("mac", self.executor)

        self.path_map_file = self.root / "path-map.json"
        self.path_map_file.write_text(json.dumps({
            "version": 1,
            "mac": {"home_dir": str(self.mac_home), "node_name": "mac"},
            "rubrics": {"home_dir": str(self.local_home), "node_name": "rubrics"},
            "path_pairs": [
                {"mac": str(self.mac_repo), "rubrics": str(self.local_repo)},
                {"mac": str(self.mac_only_dir), "rubrics": str(self.placeholder)},
            ],
        }, ensure_ascii=False), encoding="utf-8")

        self.exec_targets_file = self.root / "exec_targets.json"
        self.exec_targets_file.write_text(json.dumps({
            "mac": {
                "node": "mac",
                "workdir": str(self.local_home / "covey-data" / "remote-workspaces" / "mac"),
                "relay_url": self.relay.base_url,
                "key_file": str(self.key_file),
            },
            "mac-only": {
                "node": "mac",
                "workdir": str(self.placeholder),
                "remote_root": str(self.mac_only_dir),
                "relay_url": self.relay.base_url,
                "key_file": str(self.key_file),
            },
        }, ensure_ascii=False), encoding="utf-8")

        self.env_patch = {
            "COVEY_PATH_MAP": str(self.path_map_file),
            "COVEY_EXEC_TARGETS": str(self.exec_targets_file),
            "COVEY_DATA_HOME": str(self.local_home / "covey-data"),
        }

    def tearDown(self) -> None:
        self.relay.close()
        self.tmp.cleanup()

    def test_single_host_default_rejects_outside_home(self) -> None:
        with (
            mock.patch.dict(os.environ, {"COVEY_PATH_MAP": "0", "COVEY_EXEC_TARGETS": "0"}, clear=False),
            mock.patch.object(Path, "home", return_value=self.local_home),
        ):
            with self.assertRaisesRegex(ValueError, "仅允许访问用户主目录或临时目录下的文件"):
                web_local_ops.file_preview(_fake_ops(), {"path": "/Users/someone/secret.txt"})

    def test_security_blocks_sensitive_files_locally_and_remotely(self) -> None:
        ssh_dir = self.local_home / ".ssh"
        ssh_dir.mkdir(parents=True)
        (ssh_dir / "id_ed25519").write_text("PRIVATE", encoding="utf-8")
        (self.local_repo / ".env.local").write_text("SECRET=1", encoding="utf-8")
        (self.mac_repo / "credentials.json").write_text("{}", encoding="utf-8")
        (self.mac_repo / "server.pem").write_text("CERT", encoding="utf-8")
        secrets_dir = self.local_home / "covey-data" / "secrets"
        secrets_dir.mkdir(parents=True)
        (secrets_dir / "notes.txt").write_text("secret-token", encoding="utf-8")

        with (
            mock.patch.dict(os.environ, self.env_patch, clear=False),
            mock.patch.object(Path, "home", return_value=self.local_home),
            mock.patch("platform.system", return_value="Linux"),
        ):
            for bad in (
                str(ssh_dir / "id_ed25519"),
                str(self.local_repo / ".env.local"),
                str(self.mac_repo / "credentials.json"),
                str(self.mac_repo / "server.pem"),
                str(secrets_dir / "notes.txt"),
            ):
                with self.assertRaisesRegex(ValueError, "安全原因"):
                    web_local_ops.file_preview(_fake_ops(), {"path": bad})
                with self.assertRaisesRegex(ValueError, "安全原因"):
                    web_local_ops.file_open(_fake_ops(), {"path": bad})
        self.assertEqual(self.relay.calls, [])

    def test_cross_mapped_mac_path_reads_local_first_without_relay(self) -> None:
        local_chart = self.local_repo / "chart.txt"
        local_chart.write_text("hello mapped rubrics\n", encoding="utf-8")
        mac_path = str(self.mac_repo / "chart.txt")

        with (
            mock.patch.dict(os.environ, self.env_patch, clear=False),
            mock.patch.object(Path, "home", return_value=self.local_home),
            mock.patch("platform.system", return_value="Linux"),
        ):
            raw = web_local_ops.file_preview(_fake_ops(), {"path": mac_path})
        data = json.loads(raw)
        self.assertEqual(data["kind"], "text")
        self.assertEqual(data["content"], "hello mapped rubrics\n")
        self.assertEqual(data["source_path"], mac_path)
        self.assertEqual(self.relay.calls, [])

    def test_mac_only_file_and_dir_preview_via_remote_executor(self) -> None:
        mac_note = self.mac_repo / "only_on_mac.md"
        mac_note.write_text("# Only on Mac\nhello", encoding="utf-8")
        mac_sub = self.mac_only_dir / "docs"
        mac_sub.mkdir()
        (mac_sub / "a.txt").write_text("inside mac only", encoding="utf-8")

        with (
            mock.patch.dict(os.environ, self.env_patch, clear=False),
            mock.patch.object(Path, "home", return_value=self.local_home),
            mock.patch("platform.system", return_value="Linux"),
        ):
            # 1) Direct Mac path missing locally -> pulled from Mac executor.
            res1 = json.loads(web_local_ops.file_preview(_fake_ops(), {"path": str(mac_note)}))
            self.assertEqual(res1["kind"], "text")
            self.assertEqual(res1["source_node"], "mac")
            self.assertIn("Only on Mac", res1["content"])

            # 2) Placeholder workdir path missing locally -> mapped to Mac remote_root -> pulled.
            res2 = json.loads(web_local_ops.file_preview(_fake_ops(), {"path": str(self.placeholder / "docs" / "a.txt")}))
            self.assertEqual(res2["kind"], "text")
            self.assertEqual(res2["source_node"], "mac")
            self.assertEqual(res2["content"], "inside mac only")

            # 3) Remote directory listing fallback (both direct Mac path AND local empty placeholder workdir!).
            res3 = json.loads(web_local_ops.file_preview(_fake_ops(), {"path": str(mac_sub)}))
            self.assertEqual(res3["kind"], "dir")
            self.assertEqual(res3["source_node"], "mac")
            self.assertEqual([e["name"] for e in res3["entries"]], ["a.txt"])

            res4 = json.loads(web_local_ops.file_preview(_fake_ops(), {"path": str(self.placeholder)}))
            self.assertEqual(res4["kind"], "dir")
            self.assertEqual(res4["source_node"], "mac")
            self.assertIn("docs", [e["name"] for e in res4["entries"]])

            res5 = json.loads(web_local_ops.file_preview(_fake_ops(), {"path": str(self.mac_only_dir)}))
            self.assertEqual(res5["kind"], "dir")
            self.assertEqual(res5["source_node"], "mac")
            self.assertIn("docs", [e["name"] for e in res5["entries"]])

    def test_image_preview_raises_inline_cap_and_compresses_large_png(self) -> None:
        # 600 KiB PNG stays inline lossless (previously rejected at 512 KiB).
        medium_png = self.local_repo / "medium_600k.png"
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (400, 400), color=(20, 120, 200)).save(buf, format="PNG")
        padded = buf.getvalue() + (b"\x00" * (600 * 1024 - len(buf.getvalue())))
        medium_png.write_bytes(padded)

        # >1 MiB noisy PNG is adaptively compressed to WebP under 680 KiB.
        big_bytes = _make_large_png_bytes(1400, 900)
        self.assertGreater(len(big_bytes), 680 * 1024)
        big_png = self.mac_repo / "fig2_root_cause_v3.png"
        big_png.write_bytes(big_bytes)

        with (
            mock.patch.dict(os.environ, self.env_patch, clear=False),
            mock.patch.object(Path, "home", return_value=self.local_home),
            mock.patch("platform.system", return_value="Linux"),
        ):
            med_res = json.loads(web_local_ops.file_preview(_fake_ops(), {"path": str(medium_png)}))
            self.assertEqual(med_res["kind"], "image")
            self.assertEqual(med_res["mime"], "image/png")
            self.assertNotIn("compressed", med_res)

            big_raw = web_local_ops.file_preview(_fake_ops(), {"path": str(big_png)})
            self.assertLessEqual(len(big_raw.encode("utf-8")), web_local_ops.MAX_ACK_JSON_BYTES)
            big_res = json.loads(big_raw)
            self.assertEqual(big_res["kind"], "image")
            self.assertEqual(big_res["source_node"], "mac")
            self.assertEqual(big_res["mime"], "image/webp")
            self.assertTrue(big_res["compressed"])
            self.assertEqual(big_res["original_size"], len(big_bytes))
            self.assertTrue(big_res["data_url"].startswith("data:image/webp;base64,"))

    def test_html_preview_plain_gzip_and_oversized_fallback(self) -> None:
        small_html = self.local_repo / "small.html"
        small_html.write_text("<!doctype html><html><body><h1>Hi</h1></body></html>", encoding="utf-8")

        # ~1.1 MiB repetitive single-file HTML compresses easily under 680 KiB.
        row = "<tr><td>item</td><td>测试报告数据行 1234567890</td></tr>\n"
        large_content = "<!doctype html><html><body><table>\n" + (row * 22000) + "</table></body></html>"
        large_html = self.local_repo / "report_large.html"
        large_html.write_text(large_content, encoding="utf-8")
        self.assertGreater(large_html.stat().st_size, web_local_ops.MAX_HTML_PLAIN_BYTES)

        # >4 MiB HTML falls back to 200 KiB text with clear reason.
        huge_html = self.local_repo / "huge.html"
        huge_html.write_bytes(b"<html><body>" + (b"A" * (4 * 1024 * 1024 + 4096)) + b"</body></html>")

        with (
            mock.patch.dict(os.environ, self.env_patch, clear=False),
            mock.patch.object(Path, "home", return_value=self.local_home),
            mock.patch("platform.system", return_value="Linux"),
        ):
            r_small = json.loads(web_local_ops.file_preview(_fake_ops(), {"path": str(small_html), "accept_gzip": True}))
            self.assertEqual(r_small["kind"], "html")
            self.assertFalse(r_small["truncated"])
            self.assertIn("<h1>Hi</h1>", r_small["content"])

            r_large_raw = web_local_ops.file_preview(_fake_ops(), {"path": str(large_html), "accept_gzip": True})
            self.assertLessEqual(len(r_large_raw.encode("utf-8")), web_local_ops.MAX_ACK_JSON_BYTES)
            r_large = json.loads(r_large_raw)
            self.assertEqual(r_large["kind"], "html")
            self.assertEqual(r_large["encoding"], "gzip+base64")
            decoded = gzip.decompress(base64.b64decode(r_large["content_b64"])).decode("utf-8")
            self.assertEqual(decoded, large_content)

            r_huge = json.loads(web_local_ops.file_preview(_fake_ops(), {"path": str(huge_html), "accept_gzip": True}))
            self.assertEqual(r_huge["kind"], "text")
            self.assertTrue(r_huge["truncated"])
            self.assertIn("超出网页单次安全渲染传输上限", r_huge["render_blocked_reason"])

    def test_linux_file_open_routes_to_mac_direct_and_cache_sync(self) -> None:
        # Case A: identical file exists on both rubrics and Mac -> direct win_open without push.
        same_bytes = b"same content on both hosts"
        (self.local_repo / "same.html").write_bytes(same_bytes)
        (self.mac_repo / "same.html").write_bytes(same_bytes)

        # Case B: rubrics has newer version than Mac -> hash_mismatch -> push to Mac cache & open.
        (self.local_repo / "updated.html").write_text("<html>new rubrics v2</html>", encoding="utf-8")
        (self.mac_repo / "updated.html").write_text("<html>old mac v1</html>", encoding="utf-8")

        # Case C: rubrics-only file (no Mac mapping) -> push directly to Mac cache & open.
        rubrics_only = self.local_only_dir / "中文报告.html"
        rubrics_only.write_text("<html>only on rubrics</html>", encoding="utf-8")

        # Case D: dangerous script refused for direct open, allowed for reveal.
        danger_sh = self.local_only_dir / "run.command"
        danger_sh.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")

        launched: list[tuple[Path, bool]] = []

        def fake_launch(target: Path, *, reveal: bool) -> None:
            launched.append((target, reveal))

        with (
            mock.patch.dict(os.environ, self.env_patch, clear=False),
            mock.patch.object(Path, "home", return_value=self.local_home),
            mock.patch("platform.system", return_value="Linux"),
            mock.patch.object(agent_mod.WorkspaceExecutor, "_launch_local_open", staticmethod(fake_launch)),
        ):
            msg_a = web_local_ops.file_open(_fake_ops(), {"path": str(self.local_repo / "same.html"), "reveal": False})
            self.assertIn("已在 mac 打开 same.html", msg_a)
            self.assertEqual(launched[-1], (self.mac_repo / "same.html", False))
            self.assertEqual([c[0] for c in self.relay.calls], ["win_open"])

            self.relay.calls.clear()
            msg_b = web_local_ops.file_open(_fake_ops(), {"path": str(self.local_repo / "updated.html"), "reveal": False})
            self.assertIn("已同步至 mac 缓存并打开 updated.html", msg_b)
            self.assertEqual([c[0] for c in self.relay.calls], ["win_open", "win_push_file"])
            cached_b, reveal_b = launched[-1]
            self.assertEqual(cached_b.name, "updated.html")
            self.assertFalse(reveal_b)
            self.assertEqual(cached_b.read_text(encoding="utf-8"), "<html>new rubrics v2</html>")
            self.assertTrue(str(cached_b).startswith(str(self.open_cache)))

            self.relay.calls.clear()
            msg_c = web_local_ops.file_open(_fake_ops(), {"path": str(rubrics_only), "reveal": True})
            self.assertIn("已同步至 mac 缓存并在访达显示 中文报告.html", msg_c)
            self.assertEqual([c[0] for c in self.relay.calls], ["win_push_file"])
            cached_c, reveal_c = launched[-1]
            self.assertEqual(cached_c.name, "中文报告.html")
            self.assertTrue(reveal_c)

            with self.assertRaisesRegex(ValueError, "安全原因"):
                web_local_ops.file_open(_fake_ops(), {"path": str(danger_sh), "reveal": False})
            msg_d = web_local_ops.file_open(_fake_ops(), {"path": str(danger_sh), "reveal": True})
            self.assertIn("访达显示 run.command", msg_d)

    def test_linux_file_open_handles_old_agent_without_win_open(self) -> None:
        self.relay.reject_tools.add("win_open")
        (self.mac_repo / "a.png").write_bytes(b"PNG")
        with (
            mock.patch.dict(os.environ, self.env_patch, clear=False),
            mock.patch.object(Path, "home", return_value=self.local_home),
            mock.patch("platform.system", return_value="Linux"),
        ):
            with self.assertRaisesRegex(ValueError, "版本过旧"):
                web_local_ops.file_open(_fake_ops(), {"path": str(self.mac_repo / "a.png")})

    def test_darwin_primary_cutover_back_opens_locally_and_maps_rubrics_path(self) -> None:
        mac_file = self.mac_repo / "cutback.pdf"
        mac_file.write_bytes(b"%PDF-1.4")
        rubrics_path = str(self.local_repo / "cutback.pdf")

        with (
            mock.patch.dict(os.environ, self.env_patch, clear=False),
            mock.patch.object(Path, "home", return_value=self.mac_home),
            mock.patch("platform.system", return_value="Darwin"),
            mock.patch("subprocess.Popen") as popen_mock,
        ):
            msg = web_local_ops.file_open(_fake_ops(), {"path": rubrics_path, "reveal": True})
        self.assertIn("已在访达显示 cutback.pdf", msg)
        popen_mock.assert_called_once_with(
            ["open", "-R", str(mac_file)],
            stdout=web_local_ops.subprocess.DEVNULL,
            stderr=web_local_ops.subprocess.DEVNULL,
        )
        self.assertEqual(self.relay.calls, [])


if __name__ == "__main__":
    unittest.main()
