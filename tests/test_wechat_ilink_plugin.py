"""Comprehensive unit and real-subprocess E2E tests for the ``wechat-ilink`` plugin and packager.

Covers:
1. Standard v1 manifest validation, channel capability extraction, deterministic ``scripts/pack_plugin.py``
   packaging + 10-field index validation, and ``file://`` market install into ``PluginManager``;
2. AES-128-ECB + PKCS#7 (FIPS-197 vector, pure-Python fallback vs ``cryptography``, 3-path media keys);
3. CJK-friendly Markdown filtering and code-fence-safe 3500-char chunking;
4. ``ref_cache.sqlite`` 1000-row cap, ``[Txx]`` topic extraction, and quote body restoration;
5. Security boundaries (5-point ``*.weixin.qq.com`` URL validation, ``weixin110.qq.com`` external verify,
   HTTP 3xx no-redirect protecting ``Bearer`` tokens, 4 MiB JSON / 16 MiB media limits);
6. Full mock iLink 3.0 protocol driver (8 QR states + 6-digit PIN + ``external_verify``, dynamic
   ``longpolling_timeout_ms`` + ``notifystart``/``notifystop``, ``errcode == -14`` rebind cleanup,
   24h reply window + ``ret == -2`` stop-loss, outbound ``getuploadurl`` + CDN AES upload + strict
   single-element ``item_list`` splitting, inbound media decrypt + voice transcript + stranger cooldown);
7. Real ``python -I`` subprocess E2E wired through ``PluginManager`` + ``AuthFlowManager`` +
   ``SubprocessChannelAdapter`` + ``Access`` + ``TextInteractionRouter`` + ``CardRouting`` helpers.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import urllib.parse
import urllib.request

from covey.app.access import Access
from covey.app.channels.registry import ChannelRegistry
from covey.app.channels.subprocess_adapter import SubprocessChannelAdapter, capabilities_from_manifest
from covey.app.channels.text_router import TextInteractionRouter
from covey.app.clicks.card_routing import CardRouting
from covey.app.plugins.auth_flow import AuthFlowManager
from covey.app.plugins.manager import PluginManager
from covey.core import channel_ids, owner_identity, plugin_manifest, plugin_market, plugin_secrets, plugin_store
from covey.core.channels import AttachmentRef, ChannelTarget, OutboundMessage, SEND_NOT_SENT, SEND_SENT

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_SRC = REPO_ROOT / "plugins" / "wechat-ilink"
PACK_SCRIPT = REPO_ROOT / "scripts" / "pack_plugin.py"

OWNER_WX = "wx_owner_01@im.example"
STRANGER_WX = "wx_stranger_99@im.example"
BOT_WX = "wx_bot_01@im.example"
ALT_OWNER_WX = "wx_owner_02@im.example"
ALT_BOT_WX = "wx_bot_02@im.example"

TOKEN_ALPHA = "wx_fake_token_alpha_001"
TOKEN_BETA = "wx_fake_token_beta_002"
CTX_TOKEN_1 = "wx_ctx_token_001"
CTX_TOKEN_2 = "wx_ctx_token_002"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ILINK_CRYPTO = _load_module("test_wechat_ilink_crypto", PLUGIN_SRC / "ilink_crypto.py")
ILINK_TEXT = _load_module("test_wechat_ilink_text", PLUGIN_SRC / "ilink_text.py")
ILINK_REF = _load_module("test_wechat_ilink_ref_cache", PLUGIN_SRC / "ilink_ref_cache.py")
ILINK_CLIENT = _load_module("test_wechat_ilink_client", PLUGIN_SRC / "ilink_client.py")
ILINK_DRIVER = _load_module("test_wechat_ilink_driver", PLUGIN_SRC / "ilink_driver.py")
PACK_PLUGIN = _load_module("test_pack_plugin_script", PACK_SCRIPT)


@dataclass
class _MockILinkState:
    """In-memory mock Tencent WeChat iLink 3.0 backend shared across HTTP handler threads."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    qr_counter: int = 0
    qr_requests: list[dict] = field(default_factory=list)
    qr_script: list[dict] = field(default_factory=list)
    expected_pin: str = "123456"
    confirmed_token: str = TOKEN_ALPHA
    confirmed_bot_id: str = BOT_WX
    confirmed_user_id: str = OWNER_WX
    confirmed_base_url: str = "https://ilinkai.weixin.qq.com"

    notify_starts: int = 0
    notify_stops: int = 0
    poll_batches: list[dict] = field(default_factory=list)
    poll_calls: list[dict] = field(default_factory=list)
    sent_messages: list[dict] = field(default_factory=list)
    send_error_queue: list[dict] = field(default_factory=list)
    typing_calls: list[dict] = field(default_factory=list)
    getconfig_calls: list[dict] = field(default_factory=list)
    upload_requests: list[dict] = field(default_factory=list)
    cdn_blobs: dict[str, bytes] = field(default_factory=dict)
    cdn_upload_counter: int = 0
    redirect_targets: list[dict] = field(default_factory=list)
    force_redirect_on_send: bool = False
    oversized_response_on_poll: bool = False


class _MockILinkServer:
    """Local HTTP mock server speaking the exact iLink 3.0 + CDN + 302 redirect protocol."""

    def __init__(self, state: _MockILinkState | None = None):
        self.state = state or _MockILinkState()
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # noqa: A002 - quiet unittest output
                return

            def _read_body(self) -> bytes:
                length = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(length) if length > 0 else b""

            def _send_json(self, code: int, payload: dict, extra_headers: dict | None = None) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _send_bytes(self, code: int, data: bytes, extra_headers: dict | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                st = server_ref.state

                if parsed.path == "/redirect-target":
                    with st.lock:
                        st.redirect_targets.append({"headers": dict(self.headers)})
                    self._send_json(200, {"ret": 0})
                    return

                if parsed.path == "/ilink/bot/get_qrcode_status":
                    verify_code = (qs.get("verify_code") or [""])[0]
                    with st.lock:
                        if st.qr_script:
                            reply = dict(st.qr_script.pop(0))
                        elif verify_code:
                            if verify_code == st.expected_pin:
                                reply = {
                                    "status": "confirmed",
                                    "bot_token": st.confirmed_token,
                                    "ilink_bot_id": st.confirmed_bot_id,
                                    "ilink_user_id": st.confirmed_user_id,
                                    "baseurl": st.confirmed_base_url,
                                }
                            else:
                                reply = {"status": "need_verifycode"}
                        else:
                            reply = {"status": "wait"}
                    self._send_json(200, reply)
                    return

                if parsed.path == "/c2c/download":
                    param = (qs.get("encrypted_query_param") or [""])[0]
                    with st.lock:
                        blob = st.cdn_blobs.get(param)
                    if blob is None:
                        self._send_bytes(404, b"missing")
                        return
                    self._send_bytes(200, blob)
                    return

                self._send_json(404, {"ret": -1, "errmsg": f"unknown GET {parsed.path}"})

            def do_POST(self):  # noqa: N802
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                raw = self._read_body()
                st = server_ref.state

                if parsed.path == "/c2c/upload":
                    filekey = (qs.get("filekey") or ["fk"])[0]
                    with st.lock:
                        st.cdn_upload_counter += 1
                        dl_param = f"dl_param_{st.cdn_upload_counter}_{filekey[:8]}"
                        st.cdn_blobs[dl_param] = raw
                    self._send_bytes(200, b"ok", {"x-encrypted-param": dl_param})
                    return

                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except ValueError:
                    self._send_json(400, {"ret": -1, "errmsg": "bad json"})
                    return

                if parsed.path == "/ilink/bot/get_bot_qrcode":
                    with st.lock:
                        st.qr_counter += 1
                        qid = f"qr_code_{st.qr_counter}"
                        st.qr_requests.append({"query": qs, "body": body, "headers": dict(self.headers)})
                    self._send_json(200, {
                        "ret": 0,
                        "qrcode": qid,
                        "qrcode_img_content": f"https://ilinkai.weixin.qq.com/qr/{qid}",
                    })
                    return

                if parsed.path == "/ilink/bot/msg/notifystart":
                    with st.lock:
                        st.notify_starts += 1
                    self._send_json(200, {"ret": 0})
                    return

                if parsed.path == "/ilink/bot/msg/notifystop":
                    with st.lock:
                        st.notify_stops += 1
                    self._send_json(200, {"ret": 0})
                    return

                if parsed.path == "/ilink/bot/getupdates":
                    with st.lock:
                        st.poll_calls.append({"body": body, "headers": dict(self.headers)})
                        if st.oversized_response_on_poll:
                            st.oversized_response_on_poll = False
                            oversized = b"{" + (b" " * (4 * 1024 * 1024 + 128)) + b"}"
                            self._send_bytes(200, oversized)
                            return
                        if st.poll_batches:
                            batch = dict(st.poll_batches.pop(0))
                        else:
                            batch = {"ret": 0, "msgs": [], "get_updates_buf": body.get("get_updates_buf", "")}
                    delay = float(batch.pop("_delay", 0.0))
                    if delay > 0:
                        time.sleep(delay)
                    self._send_json(200, batch)
                    return

                if parsed.path == "/ilink/bot/sendmessage":
                    with st.lock:
                        if st.force_redirect_on_send:
                            self.send_response(302)
                            self.send_header("Location", f"{server_ref.base_url}/redirect-target")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        st.sent_messages.append({"body": body, "headers": dict(self.headers)})
                        err = st.send_error_queue.pop(0) if st.send_error_queue else None
                    self._send_json(200, err if err is not None else {"ret": 0})
                    return

                if parsed.path == "/ilink/bot/getconfig":
                    with st.lock:
                        st.getconfig_calls.append({"body": body})
                    self._send_json(200, {"ret": 0, "typing_ticket": "wx_typing_ticket_01"})
                    return

                if parsed.path == "/ilink/bot/sendtyping":
                    with st.lock:
                        st.typing_calls.append({"body": body})
                    self._send_json(200, {"ret": 0})
                    return

                if parsed.path == "/ilink/bot/getuploadurl":
                    with st.lock:
                        st.upload_requests.append({"body": body})
                    self._send_json(200, {
                        "ret": 0,
                        "upload_param": f"up_param_{body.get('filekey', 'fk')[:8]}",
                    })
                    return

                self._send_json(404, {"ret": -1, "errmsg": f"unknown POST {parsed.path}"})

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=3.0)


def _local_rewrite_opener(local_origin: str):
    """Build a urllib opener replacing HTTPSHandler & disabling proxy while keeping ``_NoRedirectHandler``."""

    class _LocalWeixinHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            parts = urllib.parse.urlsplit(req.full_url)
            rewritten = local_origin + parts.path + (f"?{parts.query}" if parts.query else "")
            local_req = urllib.request.Request(
                rewritten,
                data=req.data,
                headers=dict(req.header_items()),
                method=req.get_method(),
            )
            local_req.timeout = getattr(req, "timeout", 15.0)
            return self.do_open(http.client.HTTPConnection, local_req)

    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        ILINK_CLIENT._NoRedirectHandler(),
        _LocalWeixinHandler(),
    )


def _patch_client_to_local(client_obj, local_origin: str) -> None:
    client_obj._opener = _local_rewrite_opener(local_origin)


class _DummyRuntime:
    def __init__(self, state_dir: Path, feishu_enabled: bool = False):
        self.state_dir = state_dir
        self.owner_open_id = ""
        self.feishu_enabled = feishu_enabled
        self.channels = None
        self.logs: list[str] = []

    def log(self, msg: str) -> None:
        self.logs.append(str(msg))


class ManifestAndPackagingTests(unittest.TestCase):
    """Validate ``plugins/wechat-ilink/covey-plugin.json``, ``scripts/pack_plugin.py``, and ``file://`` install."""

    def test_manifest_validation_and_capabilities(self):
        manifest = plugin_manifest.load_manifest(PLUGIN_SRC, allow_core_hook=False)
        self.assertEqual(manifest.id, "wechat-ilink")
        self.assertEqual(manifest.manifest_version, 1)
        self.assertEqual(manifest.license, "MIT")
        self.assertTrue(manifest.official_protocol)
        self.assertEqual(manifest.runtime.kind, "python_venv")
        self.assertEqual(manifest.runtime.entry, ("python", "-I", "plugin_main.py"))
        self.assertEqual(manifest.contributes()["channel"]["id"], "wechat")
        self.assertEqual(manifest.contributes()["connector"]["capabilities"], ["status", "auth"])
        self.assertIn("*.weixin.qq.com", manifest.permissions.network_hosts)
        self.assertIn("weixin110.qq.com", manifest.permissions.network_hosts)

        compat_reasons = plugin_manifest.check_compatibility(manifest)
        self.assertEqual(compat_reasons, [])
        self.assertEqual(manifest.name, "微信")
        self.assertEqual(manifest.description, "在微信里和 Covey 聊天")
        self.assertEqual(manifest.publisher, "Covey 官方")
        self.assertEqual(manifest.covey_engine, ">=0.3.0")
        self.assertEqual(plugin_manifest.display_capabilities(manifest.contributes(), manifest.slots), ["channel"])
        raw_text = (PLUGIN_SRC / plugin_manifest.MANIFEST_FILENAME).read_text(encoding="utf-8")
        for jargon in ("iLink 3.0", "主逻辑空间", "输入态脉冲", "单条消息分片字数上限"):
            self.assertNotIn(jargon, raw_text)

        caps = capabilities_from_manifest(manifest.contributes()["channel"])
        self.assertEqual(caps.format, "plain")
        self.assertEqual(caps.asks, "text")
        self.assertEqual(caps.max_text, 3500)
        self.assertEqual(caps.reply_window_hours, 24)
        self.assertTrue(caps.typing)
        self.assertTrue(caps.images_in)
        self.assertTrue(caps.files_in)
        self.assertTrue(caps.voice_in)
        self.assertTrue(caps.images_out)
        self.assertTrue(caps.files_out)
        self.assertFalse(caps.supports_group)
        self.assertFalse(caps.rich_cards)

    def test_pack_plugin_deterministic_index_and_tamper_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist_a = root / "dist_a"
            dist_b = root / "dist_b"

            rc_a = PACK_PLUGIN.main([str(PLUGIN_SRC), "--out-dir", str(dist_a), "--tags", "wechat,im", "--featured"])
            rc_b = PACK_PLUGIN.main([str(PLUGIN_SRC), "--out-dir", str(dist_b), "--tags", "wechat,im", "--featured"])
            self.assertEqual(rc_a, 0)
            self.assertEqual(rc_b, 0)

            arc_a = dist_a / "wechat-ilink-1.0.0.tar.gz"
            arc_b = dist_b / "wechat-ilink-1.0.0.tar.gz"
            sha_a = hashlib.sha256(arc_a.read_bytes()).hexdigest()
            sha_b = hashlib.sha256(arc_b.read_bytes()).hexdigest()
            self.assertEqual(sha_a, sha_b, "packaging must be bit-for-bit reproducible")

            idx_path = dist_a / "covey-plugins.json"
            idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
            self.assertEqual(idx_data["index_version"], 1)
            self.assertEqual(idx_data["market_id"], "covey-official")
            self.assertEqual(len(idx_data["plugins"]), 1)
            entry = idx_data["plugins"][0]
            self.assertEqual(entry["id"], "wechat-ilink")
            self.assertEqual(entry["category"], "channel")
            self.assertTrue(entry["featured"])
            self.assertEqual(entry["packages"][0]["sha256"], sha_a)

            # Verify archive has zero symlinks, zero absolute paths, and exact 10-field manifest equality.
            with tarfile.open(arc_a, "r:gz") as tf:
                for member in tf.getmembers():
                    self.assertFalse(member.issym() or member.islnk())
                    self.assertFalse(member.name.startswith("/") or ".." in Path(member.name).parts)
                inner_manifest = json.loads(tf.extractfile("wechat-ilink-1.0.0/covey-plugin.json").read().decode("utf-8"))
            for fld in plugin_manifest.INDEX_MATCH_FIELDS:
                self.assertEqual(entry["manifest"].get(fld), inner_manifest.get(fld), f"field mismatch: {fld}")

            # Verify --verify-index catches both 10-field drift and SHA-256 tamper.
            self.assertEqual(PACK_PLUGIN.main(["--verify-index", str(idx_path)]), 0)
            tampered_idx = root / "tampered.json"
            bad_data = json.loads(idx_path.read_text(encoding="utf-8"))
            bad_data["plugins"][0]["manifest"]["permissions"]["network_hosts"] = ["api.weixin.qq.com"]
            tampered_idx.write_text(json.dumps(bad_data), encoding="utf-8")
            with self.assertRaises(ValueError):
                PACK_PLUGIN.verify_index_against_packages(tampered_idx)

            bad_sha_idx = root / "tampered_sha.json"
            bad_sha = json.loads(idx_path.read_text(encoding="utf-8"))
            bad_sha["plugins"][0]["packages"][0]["sha256"] = "0" * 64
            bad_sha_idx.write_text(json.dumps(bad_sha), encoding="utf-8")
            with self.assertRaises(ValueError):
                PACK_PLUGIN.verify_index_against_packages(bad_sha_idx)

    def test_file_market_one_click_install_and_real_unmodified_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist_dir = root / "dist"
            self.assertEqual(
                PACK_PLUGIN.main([str(PLUGIN_SRC), "--out-dir", str(dist_dir), "--market-id", "local-test", "--trust-tier", "local"]),
                0,
            )

            data_home = root / "data-home"
            state_dir = root / "state"
            state_dir.mkdir(parents=True)
            paths = plugin_store.PluginPaths(data_home=data_home, state_dir=state_dir)
            manager = PluginManager(paths)
            try:
                with mock.patch.object(plugin_market, "_extension_declared_markets", return_value=[]):
                    index_url = (dist_dir / "covey-plugins.json").resolve().as_uri()
                    market_src = plugin_market.add_market_source(
                        paths, "local-test", index_url, name="Local Test Market", trust_tier="local",
                    )
                    refreshed = plugin_market.refresh_market(paths, market_src)
                    self.assertTrue(refreshed["ok"], refreshed)
                    self.assertEqual(len(refreshed["index"]["plugins"]), 1)

                    preview = manager.preview_install("wechat-ilink", market_id="local-test", include_official=False)
                    self.assertEqual(preview["plugin_id"], "wechat-ilink")
                    self.assertTrue(preview["plan_id"])

                installed = manager.commit_install(
                    preview["plan_id"],
                    preview["plan_hash"],
                    risk_acknowledged=True,
                    enable_after=True,
                    install_deps=False,
                )
                self.assertEqual(installed["record"]["id"], "wechat-ilink")
                self.assertEqual(installed["record"]["current_version"], "1.0.0")
                self.assertEqual(installed["next_action"], "auth")

                manager.enable_plugin("wechat-ilink")
                ping_res = manager.supervisor.call("wechat-ilink", "ping", {}, timeout=10.0)
                self.assertTrue(ping_res.get("ok"))

                status_res = manager.supervisor.call("wechat-ilink", "connector.status", {}, timeout=10.0)
                self.assertEqual(status_res["auth_state"], "signed_out")
                self.assertEqual(status_res["space_mode"], "shared")

                check_ok = manager.supervisor.call(
                    "wechat-ilink",
                    "settings.check",
                    {"config": {"space_mode": "isolated", "max_text_chars": 3000}},
                    timeout=10.0,
                )
                self.assertTrue(check_ok["ok"])
                check_bad = manager.supervisor.call(
                    "wechat-ilink",
                    "settings.check",
                    {"config": {"max_text_chars": 9999}},
                    timeout=10.0,
                )
                self.assertFalse(check_bad["ok"])

                saved = manager.save_config("wechat-ilink", {"space_mode": "isolated"})
                self.assertTrue(saved["ok"], saved)
                time.sleep(0.15)
                status_after = manager.supervisor.call("wechat-ilink", "connector.status", {}, timeout=10.0)
                self.assertEqual(status_after["space_mode"], "isolated")

                send_unauth = manager.supervisor.call(
                    "wechat-ilink",
                    "channel.send",
                    {"ref": "r-unauth-1", "text": "hello"},
                    timeout=10.0,
                )
                self.assertEqual(send_unauth["outcome"], "NOT_SENT")
                self.assertEqual(send_unauth["error_code"], "auth_expired")
                self.assertFalse(send_unauth["retryable"])

                manager.disable_plugin("wechat-ilink")
            finally:
                manager.close()

    def test_committed_official_market_index_matches_source_and_bundled_fallback_installs(self):
        index_path = REPO_ROOT / "plugins" / "market" / "covey-plugins.json"
        archive_path = REPO_ROOT / "plugins" / "market" / "packages" / "wechat-ilink-1.0.0.tar.gz"
        self.assertTrue(index_path.is_file(), "plugins/market/covey-plugins.json must be committed")
        self.assertTrue(archive_path.is_file(), "plugins/market/packages/wechat-ilink-1.0.0.tar.gz must be committed")

        # 1. Committed index passes pack_plugin --verify-index with relative package URLs.
        verified = PACK_PLUGIN.verify_index_against_packages(index_path)
        self.assertTrue(any(line.startswith("wechat-ilink@1.0.0") for line in verified), verified)

        # 2. Repacking current plugins/wechat-ilink/ source must match the committed archive bit-for-bit.
        index_doc = json.loads(index_path.read_text(encoding="utf-8"))
        self.assertEqual(index_doc["market_id"], plugin_market.OFFICIAL_MARKET_ID)
        self.assertEqual(index_doc["trust_tier"], "official")
        entry = next((p for p in index_doc["plugins"] if p["id"] == "wechat-ilink"), None)
        self.assertIsNotNone(entry, "wechat-ilink entry missing from plugins/market/covey-plugins.json")
        pkg = entry["packages"][0]
        self.assertEqual(pkg["url"], "packages/wechat-ilink-1.0.0.tar.gz")

        with tempfile.TemporaryDirectory() as tmp:
            repacked = PACK_PLUGIN.pack_plugin_dir(PLUGIN_SRC, Path(tmp) / "repack")
            self.assertEqual(
                pkg["sha256"],
                repacked.sha256,
                "plugins/wechat-ilink 源码与已提交官方市场包不一致，请重跑 scripts/pack_plugin.py 更新 plugins/market/",
            )
            self.assertEqual(pkg["size_bytes"], repacked.size_bytes)
            self.assertEqual(archive_path.read_bytes(), repacked.archive_path.read_bytes())
            self.assertEqual(entry["manifest"], repacked.manifest_dict())

            # 3. Simulate offline/failed primary URL -> default covey-official falls back to bundled://core and installs.
            root = Path(tmp)
            paths = plugin_store.PluginPaths(data_home=root / "data", state_dir=root / "state")
            plugin_store.ensure_layout(paths)
            real_fetch = plugin_market._stream_fetch_bytes

            def fail_https_only(url: str, *, max_bytes: int, timeout: int, auth_token: str = "") -> bytes:
                if str(url).startswith("https://"):
                    raise plugin_market.MarketError("simulated offline primary")
                return real_fetch(url, max_bytes=max_bytes, timeout=timeout, auth_token=auth_token)

            with mock.patch.object(plugin_market, "_extension_declared_markets", return_value=[]), \
                    mock.patch.object(plugin_market, "_stream_fetch_bytes", side_effect=fail_https_only):
                refreshed = plugin_market.refresh_all_markets(paths, market_id=plugin_market.OFFICIAL_MARKET_ID)[0]
                self.assertTrue(refreshed["ok"], refreshed)
                self.assertTrue(refreshed["fallback_used"])
                self.assertEqual(refreshed["index"]["source_url"], plugin_market.OFFICIAL_MARKET_FALLBACK_URL)

                plan = plugin_market.preview_install(paths, "wechat-ilink", market_id=plugin_market.OFFICIAL_MARKET_ID)
                self.assertEqual(plan["plugin_id"], "wechat-ilink")
                self.assertEqual(plan["sha256"], repacked.sha256)
                self.assertFalse(plan["requires_risk_ack"])
                done = plugin_market.commit_install(paths, plan["plan_id"], plan["plan_hash"], install_deps=False)
                self.assertEqual(done["version"], "1.0.0")
                self.assertEqual(done["record"]["origin_market_id"], plugin_market.OFFICIAL_MARKET_ID)


class CryptoTextRefCacheTests(unittest.TestCase):
    """Verify AES-128-ECB + PKCS#7, Markdown filtering, chunking, and ``ref_cache.sqlite``."""

    def test_aes128_fips197_vector_and_fallback_parity(self):
        key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
        pt_block = bytes.fromhex("3243f6a8885a308d313198a2e0370734")
        expected_ct = bytes.fromhex("3925841d02dc09fbdc118597196a0b32")

        rks = ILINK_CRYPTO._expand_key_128(key)
        self.assertEqual(ILINK_CRYPTO._aes128_encrypt_block(pt_block, rks), expected_ct)
        self.assertEqual(ILINK_CRYPTO._aes128_decrypt_block(expected_ct, rks), pt_block)

        for sample in (b"", b"A", b"0123456789abcde", b"0123456789abcdef", b"0123456789abcdefX", os.urandom(4099)):
            ct_native = ILINK_CRYPTO.encrypt_aes_ecb(sample, key, force_pure_python=False)
            ct_pure = ILINK_CRYPTO.encrypt_aes_ecb(sample, key, force_pure_python=True)
            pt_pure = ILINK_CRYPTO.decrypt_aes_ecb(ct_native, key, force_pure_python=True)
            self.assertEqual(ct_native, ct_pure)
            self.assertEqual(pt_pure, sample)
            self.assertEqual(ILINK_CRYPTO.decrypt_aes_ecb(ct_pure, key, force_pure_python=False), sample)
            self.assertEqual(len(ct_native), ILINK_CRYPTO.aes_ecb_padded_size(len(sample)))

        with self.assertRaises(ILINK_CRYPTO.CryptoError):
            ILINK_CRYPTO.decrypt_aes_ecb(b"short", key)
        with self.assertRaises(ILINK_CRYPTO.CryptoError):
            ILINK_CRYPTO.pkcs7_unpad(b"\x00" * 16)

    def test_three_path_media_key_parsing(self):
        raw_key = bytes.fromhex("00112233445566778899aabbccddeeff")
        hex_str = raw_key.hex()
        b64_raw = base64.b64encode(raw_key).decode("ascii")
        b64_hex = ILINK_CRYPTO.encode_outbound_aes_key(raw_key)

        self.assertEqual(ILINK_CRYPTO.parse_media_key(key_hex=hex_str), raw_key)
        self.assertEqual(ILINK_CRYPTO.parse_media_key(key_b64=b64_raw), raw_key)
        self.assertEqual(ILINK_CRYPTO.parse_media_key(key_b64=b64_hex), raw_key)
        self.assertEqual(ILINK_CRYPTO.parse_media_key(key_hex=hex_str, key_b64="invalid!!!"), raw_key)
        with self.assertRaises(ILINK_CRYPTO.CryptoError):
            ILINK_CRYPTO.parse_media_key(key_hex="deadbeef", key_b64="")

    def test_markdown_filter_and_fence_safe_chunking(self):
        src = (
            "##### 小标题\n"
            "正文含 *中文斜体* 和 _下划线中文_，但保留 **中文粗体**、*english*、~~删除~~、![图](https://a.example/x.png) 与 `*行内中文*`。\n"
            "```python\n"
            "# *代码块里中文不动*\n"
            "x = 1\n"
            "```\n"
        )
        out = ILINK_TEXT.filter_markdown(src)
        self.assertNotIn("#####", out)
        self.assertNotIn("*中文斜体*", out)
        self.assertIn("中文斜体", out)
        self.assertNotIn("_下划线中文_", out)
        self.assertIn("下划线中文", out)
        self.assertIn("**中文粗体**", out)
        self.assertIn("*english*", out)
        self.assertIn("`*行内中文*`", out)
        self.assertIn("# *代码块里中文不动*", out)
        self.assertNotIn("![图]", out)
        self.assertIn("删除", out)
        self.assertNotIn("~~", out)

        fenced = "说明：\n```python\n" + ("print('hello world')\n" * 80) + "```\n结束。"
        chunks = ILINK_TEXT.chunk_text(fenced, max_chars=200)
        self.assertGreater(len(chunks), 3)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 200)
            fence_lines = sum(1 for ln in chunk.split("\n") if ln.strip().startswith("```"))
            self.assertEqual(fence_lines % 2, 0, f"unbalanced fence in chunk: {chunk!r}")

    def test_ref_cache_restore_topic_and_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ref_cache.sqlite"
            cache = ILINK_REF.RefCache(db_path, max_rows=10)
            try:
                for i in range(13):
                    cache.record(
                        msg_id=f"m_{i}",
                        svr_id=f"s_{i}",
                        client_id=f"c_{i}",
                        direction="out",
                        text=f"【T{i + 10} 任务进展】这是第 {i} 条回执正文",
                    )
                self.assertEqual(cache.count(), 10)
                # Oldest three (m_0..m_2) pruned; newest ten kept.
                self.assertIsNone(cache.lookup(["s_0", "m_0"]))
                restored, tag = cache.restore_quote("旧摘要", ("s_12",))
                self.assertEqual(tag, "T22")
                self.assertIn("T22", restored)
                self.assertIn("第 12 条回执正文", restored)
                self.assertEqual(ILINK_REF.extract_topic_tag("回复 [T42] 继续"), "T42")
            finally:
                cache.close()


class SecurityAndClientTests(unittest.TestCase):
    """Verify all 5 URL security checks, HTTP 3xx no-redirect, and size limits."""

    def test_five_point_url_validation(self):
        self.assertEqual(ILINK_CLIENT.validate_base_url("https://ilinkai.weixin.qq.com/"), "https://ilinkai.weixin.qq.com")
        self.assertEqual(ILINK_CLIENT.validate_base_url("https://ilinkai.weixin.qq.com:443"), "https://ilinkai.weixin.qq.com")
        self.assertEqual(ILINK_CLIENT.validate_redirect_host("sh.ilinkai.weixin.qq.com"), "https://sh.ilinkai.weixin.qq.com")
        self.assertEqual(
            ILINK_CLIENT.validate_external_verify_url("https://weixin110.qq.com/security/readtemplate?t=verify"),
            "https://weixin110.qq.com/security/readtemplate?t=verify",
        )

        bad_bases = [
            "http://ilinkai.weixin.qq.com",
            "https://evil.example",
            "https://weixin.qq.com.evil.example",
            f"https://user:pass{'@'}ilinkai.weixin.qq.com",
            "https://ilinkai.weixin.qq.com:8443",
            "https://ilinkai.weixin.qq.com/subpath",
            "https://ilinkai.weixin.qq.com?a=1",
        ]
        for bad in bad_bases:
            with self.assertRaises(ILINK_CLIENT.ILinkError, msg=f"should reject base URL {bad}"):
                ILINK_CLIENT.validate_base_url(bad)

        for bad_host in ("", "evil.example", "ilinkai.weixin.qq.com/x", f"a{'@'}ilinkai.weixin.qq.com"):
            with self.assertRaises(ILINK_CLIENT.ILinkError):
                ILINK_CLIENT.validate_redirect_host(bad_host)

        for bad_ext in ("http://weixin110.qq.com/x", "https://evil.example/verify", f"https://u{'@'}weixin110.qq.com/x"):
            with self.assertRaises(ILINK_CLIENT.ILinkError):
                ILINK_CLIENT.validate_external_verify_url(bad_ext)

    def test_no_http_redirect_and_4mib_response_cap(self):
        server = _MockILinkServer()
        try:
            client = ILINK_CLIENT.ILinkClient(base_url="https://ilinkai.weixin.qq.com", token=TOKEN_ALPHA)
            _patch_client_to_local(client, server.base_url)

            server.state.force_redirect_on_send = True
            with self.assertRaises(ILINK_CLIENT.ILinkError) as ctx:
                client.send_text(OWNER_WX, CTX_TOKEN_1, "cid-redir", "secret")
            self.assertEqual(ctx.exception.code, ILINK_CLIENT.CODE_REDIRECT_FORBIDDEN)
            self.assertFalse(ctx.exception.retryable)
            self.assertEqual(server.state.redirect_targets, [], "Bearer token must never follow HTTP 3xx")

            server.state.force_redirect_on_send = False
            server.state.oversized_response_on_poll = True
            with self.assertRaises(ILINK_CLIENT.ILinkError) as ctx2:
                client.get_updates("", timeout_seconds=10.0)
            self.assertEqual(ctx2.exception.code, ILINK_CLIENT.CODE_BAD_RESPONSE)
        finally:
            server.close()


class DriverStateMachineTests(unittest.TestCase):
    """Full mock iLink 3.0 driver tests covering all 5 Persona gap fixes and edge cases."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "plugin-data"
        self.server = _MockILinkServer()
        self.notifications: list[tuple[str, dict]] = []

        outer = self

        class _Notifier:
            def notify(self, method: str, params: dict) -> None:
                outer.notifications.append((method, params))

        self.driver = ILINK_DRIVER.WeChatILinkDriver(
            data_dir=self.data_dir,
            plugin_version="1.0.0",
            client_mod=ILINK_CLIENT,
            crypto_mod=ILINK_CRYPTO,
            text_mod=ILINK_TEXT,
            ref_cache_mod=ILINK_REF,
            notifier=_Notifier(),
        )

        orig_make = self.driver._make_client

        def _make_local_client(base_url: str, token: str = ""):
            c = orig_make(base_url, token)
            _patch_client_to_local(c, outer.server.base_url)
            return c

        self.driver._make_client = _make_local_client

    def tearDown(self):
        self.driver.shutdown()
        self.server.close()
        self.tmp.cleanup()

    def test_auth_full_eight_states_pin_and_external_verify(self):
        # Seed 12 old tokens to verify <= 10 recent tokens are forwarded in get_bot_qrcode.
        seed_old = [f"wx_old_token_{i:02d}" for i in range(12)]
        self.driver.initialize(
            {
                "config": {},
                "connections": {
                    "wechat_ilink:default": {
                        "auth_state": "expired",
                        "credentials": {"old_tokens": seed_old, "bot_token": "wx_old_token_12"},
                    }
                },
            },
            start_poller=False,
        )

        # Flow A: wait -> scaned_but_redirect -> scaned -> need_verifycode -> wrong PIN -> right PIN -> confirmed.
        self.server.state.qr_script = [
            {"status": "wait"},
            {"status": "scaned_but_redirect", "redirect_host": "sh.ilinkai.weixin.qq.com"},
            {"status": "scaned"},
            {"status": "need_verifycode"},
            {"status": "need_verifycode"},  # wrong PIN
            {
                "status": "confirmed",
                "bot_token": TOKEN_ALPHA,
                "ilink_bot_id": BOT_WX,
                "ilink_user_id": OWNER_WX,
                "baseurl": "https://sh.ilinkai.weixin.qq.com",
            },
        ]

        start = self.driver.auth_start({"session_id": "s1"})
        self.assertEqual(start["step"], "qr")
        sent_tokens = self.server.state.qr_requests[-1]["body"]["local_token_list"]
        self.assertEqual(len(sent_tokens), 10)
        self.assertEqual(sent_tokens[-1], "wx_old_token_12")

        self.assertEqual(self.driver.auth_poll({"session_id": "s1"})["step"], "qr")
        self.assertEqual(self.driver.auth_poll({"session_id": "s1"})["step"], "qr")
        self.assertEqual(self.driver.auth_poll({"session_id": "s1"})["step"], "scanned")

        pin_view = self.driver.auth_poll({"session_id": "s1"})
        self.assertEqual(pin_view["step"], "pin")
        self.assertEqual(pin_view["min_length"], 6)
        self.assertEqual(pin_view["max_length"], 6)

        bad_fmt = self.driver.auth_submit({"session_id": "s1", "step_id": "pin", "values": {"pin": "12ab"}})
        self.assertEqual(bad_fmt["step"], "pin")
        self.assertIn("6 位纯数字", bad_fmt["error"])

        wrong_pin = self.driver.auth_submit({"session_id": "s1", "step_id": "pin", "values": {"pin": "000000"}})
        self.assertEqual(wrong_pin["step"], "pin")
        self.assertEqual(wrong_pin["attempts_left"], 4)

        ok = self.driver.auth_submit({"session_id": "s1", "step_id": "pin", "values": {"pin": "123456"}})
        self.assertEqual(ok["step"], "succeeded")
        self.assertEqual(ok["account_id"], OWNER_WX)
        self.assertEqual(ok["credentials"]["bot_token"], TOKEN_ALPHA)
        self.assertEqual(ok["credentials"]["base_url"], "https://sh.ilinkai.weixin.qq.com")

        # Flow B: external_verify (weixin110.qq.com), verify_code_blocked, binded_redirect, and expired auto-renew.
        self.server.state.qr_script = [
            {"status": "need_realname_verify", "verify_url": "https://weixin110.qq.com/security/verify?x=1"},
            {"status": "verify_code_blocked"},
        ]
        self.driver.auth_start({"session_id": "s2"})
        ext_view = self.driver.auth_poll({"session_id": "s2"})
        self.assertEqual(ext_view["step"], "external_verify")
        self.assertEqual(ext_view["action_url"], "https://weixin110.qq.com/security/verify?x=1")
        blocked_view = self.driver.auth_poll({"session_id": "s2"})
        self.assertEqual(blocked_view["step"], "failed")
        self.assertIn("verify_code_blocked", blocked_view["error"])

        self.server.state.qr_script = [{"status": "binded_redirect"}]
        self.driver.auth_start({"session_id": "s3"})
        self.assertEqual(self.driver.auth_poll({"session_id": "s3"})["step"], "failed")

        # Expired auto-renews 3 times and fails on the 4th.
        self.server.state.qr_script = [{"status": "expired"}] * 4
        self.driver.auth_start({"session_id": "s4"})
        for _ in range(3):
            self.assertEqual(self.driver.auth_poll({"session_id": "s4"})["step"], "qr")
        self.assertEqual(self.driver.auth_poll({"session_id": "s4"})["step"], "expired")

    def test_dynamic_longpoll_timeout_lifecycle_and_minus14_cleanup(self):
        self.driver.initialize(
            {
                "config": {"space_mode": "isolated"},
                "connections": {
                    "wechat_ilink:default": {
                        "auth_state": "signed_in",
                        "credentials": {
                            "bot_token": TOKEN_ALPHA,
                            "bot_id": BOT_WX,
                            "user_id": OWNER_WX,
                            "base_url": "https://ilinkai.weixin.qq.com",
                        },
                    }
                },
            },
            start_poller=False,
        )
        # Seed ref_cache and cursor before running poll batches.
        self.driver.ref_cache.record(msg_id="keep-1", direction="out", text="[T9] 保留引用缓存")
        self.server.state.poll_batches = [
            {"ret": 0, "get_updates_buf": "cur_1", "longpolling_timeout_ms": 3000, "msgs": []},
            {"ret": 0, "get_updates_buf": "cur_2", "longpolling_timeout_ms": 120000, "msgs": []},
            {"ret": 0, "get_updates_buf": "cur_3", "longpolling_timeout_ms": 25000, "msgs": []},
            {"errcode": -14, "errmsg": "session replaced"},
        ]

        self.driver._poller_enabled = True
        self.driver._ensure_poller_locked()
        self.driver._wake_event.set()

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if any(m == "channel.status" and p.get("state") == "needs_auth" for m, p in self.notifications):
                break
            time.sleep(0.05)

        self.assertGreaterEqual(self.server.state.notify_starts, 1)
        self.assertTrue(any(m == "channel.status" and p.get("state") == "needs_auth" for m, p in self.notifications))
        self.assertEqual(self.driver.connector_status()["auth_state"], "signed_out")
        self.assertIn(TOKEN_ALPHA, self.driver._old_tokens)
        self.assertEqual(self.driver._cursor, "")
        self.assertEqual(self.driver._context_token, "")
        self.assertEqual(self.driver.space_mode, "isolated", "-14 must preserve plugin config")
        self.assertEqual(self.driver.ref_cache.count(), 1, "-14 must preserve ref_cache.sqlite")
        # Dynamic timeout clamping verified directly on helper.
        self.assertEqual(ILINK_CLIENT.clamp_longpoll_timeout(3000), 10.0)
        self.assertEqual(ILINK_CLIENT.clamp_longpoll_timeout(120000), 60.0)
        self.assertEqual(ILINK_CLIENT.clamp_longpoll_timeout(25000), 25.0)
        self.assertEqual(ILINK_CLIENT.clamp_longpoll_timeout(None), 35.0)

        # Verify notifystop on shutdown after restoring a signed-in client.
        self.driver.handle_connection_resumed({
            "credentials": {
                "bot_token": TOKEN_BETA,
                "bot_id": BOT_WX,
                "user_id": OWNER_WX,
                "base_url": "https://ilinkai.weixin.qq.com",
            }
        })
        time.sleep(0.15)
        self.driver.shutdown()
        self.assertGreaterEqual(self.server.state.notify_stops, 1)

    def test_24h_window_ret_minus2_and_outbound_media_single_item_split(self):
        self.driver.initialize(
            {
                "config": {"max_text_chars": 1000},
                "connections": {
                    "wechat_ilink:default": {
                        "auth_state": "signed_in",
                        "credentials": {
                            "bot_token": TOKEN_ALPHA,
                            "bot_id": BOT_WX,
                            "user_id": OWNER_WX,
                            "base_url": "https://ilinkai.weixin.qq.com",
                        },
                    }
                },
            },
            start_poller=False,
        )

        # 1. Expired 24h window -> NOT_SENT with 0 HTTP calls.
        self.driver._context_token = CTX_TOKEN_1
        self.driver._context_updated_at = time.time() - (25 * 3600)
        expired_res = self.driver.channel_send({"ref": "r-expired", "text": "late reply"})
        self.assertEqual(expired_res["outcome"], "NOT_SENT")
        self.assertFalse(expired_res["retryable"])
        self.assertEqual(expired_res["error_code"], "reply_window_expired")
        self.assertEqual(len(self.server.state.sent_messages), 0)

        # 2. Fresh window: text + 1 image + 1 file -> 3 single-element sendmessage calls + AES CDN uploads!
        self.driver._context_updated_at = time.time()
        img_bytes = b"\x89PNG\r\n\x1a\n" + os.urandom(256)
        doc_bytes = b"report line 1\nreport line 2\n"
        img_path = Path(self.tmp.name) / "chart.png"
        doc_path = Path(self.tmp.name) / "summary.txt"
        img_path.write_bytes(img_bytes)
        doc_path.write_bytes(doc_bytes)

        send_res = self.driver.channel_send({
            "ref": "r-combo-1",
            "text": "【T42 微信排查】已完成 *中文检查*，附图表和报告。",
            "attachments": [
                {"kind": "image", "path": str(img_path), "name": "chart.png"},
                {"kind": "file", "path": str(doc_path), "name": "summary.txt"},
            ],
        })
        self.assertEqual(send_res["outcome"], "SENT")
        self.assertEqual(len(self.server.state.upload_requests), 2)
        self.assertEqual(len(self.server.state.sent_messages), 3)

        # Every sendmessage call MUST have strictly 1 item in item_list to prevent ret == -2.
        sent_items = [call["body"]["msg"]["item_list"] for call in self.server.state.sent_messages]
        for items in sent_items:
            self.assertEqual(len(items), 1)
        self.assertEqual(sent_items[0][0]["type"], ILINK_CLIENT.ITEM_TEXT)
        self.assertEqual(sent_items[1][0]["type"], ILINK_CLIENT.ITEM_IMAGE)
        self.assertEqual(sent_items[2][0]["type"], ILINK_CLIENT.ITEM_FILE)
        self.assertEqual(sent_items[2][0]["file_item"]["file_name"], "summary.txt")
        self.assertEqual(sent_items[2][0]["file_item"]["len"], str(len(doc_bytes)))

        # Decrypt both uploaded CDN ciphertexts and verify exact byte parity!
        img_media = sent_items[1][0]["image_item"]["media"]
        img_key = ILINK_CRYPTO.parse_media_key(key_b64=img_media["aes_key"])
        img_cipher = self.server.state.cdn_blobs[img_media["encrypt_query_param"]]
        self.assertEqual(ILINK_CRYPTO.decrypt_aes_ecb(img_cipher, img_key), img_bytes)

        doc_media = sent_items[2][0]["file_item"]["media"]
        doc_key = ILINK_CRYPTO.parse_media_key(key_b64=doc_media["aes_key"])
        doc_cipher = self.server.state.cdn_blobs[doc_media["encrypt_query_param"]]
        self.assertEqual(ILINK_CRYPTO.decrypt_aes_ecb(doc_cipher, doc_key), doc_bytes)

        # Duplicate ref hits 256-entry LRU without sending again.
        dup_res = self.driver.channel_send({"ref": "r-combo-1", "text": "duplicate"})
        self.assertEqual(dup_res["outcome"], "SENT")
        self.assertEqual(len(self.server.state.sent_messages), 3)

        # 3. Server ret == -2 -> non-retryable reply_window_expired stop-loss.
        self.server.state.send_error_queue.append({"ret": -2, "errmsg": "context expired"})
        m2_res = self.driver.channel_send({"ref": "r-minus2", "text": "trigger ret -2"})
        self.assertEqual(m2_res["outcome"], "NOT_SENT")
        self.assertFalse(m2_res["retryable"])
        self.assertEqual(m2_res["error_code"], "reply_window_expired")

    def test_inbound_media_decrypt_voice_quote_and_stranger_cooldown(self):
        self.driver.initialize(
            {
                "config": {"receive_voice_transcript": True},
                "connections": {
                    "wechat_ilink:default": {
                        "auth_state": "signed_in",
                        "credentials": {
                            "bot_token": TOKEN_ALPHA,
                            "bot_id": BOT_WX,
                            "user_id": OWNER_WX,
                            "base_url": "https://ilinkai.weixin.qq.com",
                        },
                    }
                },
            },
            start_poller=False,
        )
        client = self.driver._make_client("https://ilinkai.weixin.qq.com", TOKEN_ALPHA)
        creds = self.driver._creds

        # Record an outbound message in ref_cache so inbound quote can restore full text + [T42].
        self.driver.ref_cache.record(msg_id="out-42", svr_id="svr-42", direction="out", text="【T42】日志已经分析完了")

        # Seed encrypted image and file in mock CDN.
        img_key = bytes.fromhex("102030405060708090a0b0c0d0e0f000")
        raw_png = b"\x89PNG\r\n\x1a\nfake_png_content"
        self.server.state.cdn_blobs["in_img_1"] = ILINK_CRYPTO.encrypt_aes_ecb(raw_png, img_key)

        doc_key = bytes.fromhex("ffeeddccbbaa99887766554433221100")
        raw_doc = b"hello from wechat file"
        self.server.state.cdn_blobs["in_doc_1"] = ILINK_CRYPTO.encrypt_aes_ecb(raw_doc, doc_key)

        wire_msg = ILINK_CLIENT.decode_wire_message({
            "message_id": 1001,
            "seq": 1001,
            "from_user_id": OWNER_WX,
            "message_type": ILINK_CLIENT.MSG_TYPE_USER,
            "create_time_ms": int(time.time() * 1000),
            "context_token": CTX_TOKEN_2,
            "item_list": [
                {
                    "type": ILINK_CLIENT.ITEM_TEXT,
                    "text_item": {"text": "看下这张图"},
                    "ref_msg": {"title": "短标题", "svr_id": "svr-42"},
                },
                {"type": ILINK_CLIENT.ITEM_VOICE, "voice_item": {"text": "语音补充说明"}},
                {
                    "type": ILINK_CLIENT.ITEM_IMAGE,
                    "image_item": {
                        "media": {"encrypt_query_param": "in_img_1"},
                        "aeskey": img_key.hex(),
                    },
                },
                {
                    "type": ILINK_CLIENT.ITEM_FILE,
                    "file_item": {
                        "media": {
                            "encrypt_query_param": "in_doc_1",
                            "aes_key": base64.b64encode(doc_key).decode("ascii"),
                        },
                        "file_name": "notes.txt",
                    },
                },
                {"type": ILINK_CLIENT.ITEM_VIDEO, "video_item": {}},
            ],
        })
        assert wire_msg is not None

        payload = self.driver.handle_inbound_message(client, creds, wire_msg)
        assert payload is not None
        self.assertEqual(payload["account_id"], OWNER_WX)
        self.assertIn("看下这张图", payload["text"])
        self.assertIn("语音补充说明", payload["text"])
        self.assertIn("T42", payload["quoted_text"])
        self.assertIn("日志已经分析完了", payload["quoted_text"])
        self.assertEqual(len(payload["attachments"]), 2)
        self.assertEqual(Path(payload["attachments"][0]["path"]).read_bytes(), raw_png)
        self.assertEqual(Path(payload["attachments"][1]["path"]).read_bytes(), raw_doc)
        self.assertIn("一段视频", payload["unsupported_media"])

        # Stranger gets 10-minute cooldown refusal once and NEVER overwrites owner's context_token.
        stranger_1 = ILINK_CLIENT.decode_wire_message({
            "message_id": 2001,
            "from_user_id": STRANGER_WX,
            "message_type": ILINK_CLIENT.MSG_TYPE_USER,
            "context_token": "stranger_ctx_1",
            "item_list": [{"type": ILINK_CLIENT.ITEM_TEXT, "text_item": {"text": "hi"}}],
        })
        stranger_2 = ILINK_CLIENT.decode_wire_message({
            "message_id": 2002,
            "from_user_id": STRANGER_WX,
            "message_type": ILINK_CLIENT.MSG_TYPE_USER,
            "context_token": "stranger_ctx_2",
            "item_list": [{"type": ILINK_CLIENT.ITEM_TEXT, "text_item": {"text": "hi again"}}],
        })
        assert stranger_1 is not None and stranger_2 is not None
        self.assertIsNone(self.driver.handle_inbound_message(client, creds, stranger_1))
        self.assertIsNone(self.driver.handle_inbound_message(client, creds, stranger_2))
        self.assertEqual(len(self.server.state.sent_messages), 1, "stranger must hit 10-min cooldown")
        self.assertEqual(self.driver._context_token, CTX_TOKEN_2, "stranger must not overwrite owner context_token")

        # Typing throttle: first on=True calls getconfig+sendtyping, immediate second is throttled, on=False cancels.
        self.assertTrue(self.driver.channel_typing({"on": True})["ok"])
        self.assertTrue(self.driver.channel_typing({"on": True})["ok"])
        self.assertEqual(len(self.server.state.typing_calls), 1)
        self.assertEqual(self.server.state.typing_calls[0]["body"]["status"], ILINK_CLIENT.TYPING_ON)
        self.assertTrue(self.driver.channel_typing({"on": False})["ok"])
        self.assertEqual(len(self.server.state.typing_calls), 2)
        self.assertEqual(self.server.state.typing_calls[1]["body"]["status"], ILINK_CLIENT.TYPING_CANCEL)

    def test_rebind_cursor_policy_media_limits_voice_toggle_and_space_modes(self):
        self.driver.initialize(
            {
                "config": {"receive_voice_transcript": False},
                "connections": {
                    "wechat_ilink:default": {
                        "auth_state": "signed_in",
                        "credentials": {
                            "bot_token": TOKEN_ALPHA,
                            "bot_id": BOT_WX,
                            "user_id": OWNER_WX,
                            "base_url": "https://ilinkai.weixin.qq.com",
                        },
                    }
                },
            },
            start_poller=False,
        )
        # Same-account token rotation keeps cursor; different account clears cursor and context.
        self.driver._cursor = "cur_keep"
        self.driver._context_token = CTX_TOKEN_1
        self.driver._context_updated_at = time.time()
        self.driver.handle_connection_resumed({
            "credentials": {
                "bot_token": TOKEN_BETA,
                "bot_id": BOT_WX,
                "user_id": OWNER_WX,
                "base_url": "https://ilinkai.weixin.qq.com",
            }
        })
        self.assertEqual(self.driver._cursor, "cur_keep")
        self.driver.handle_connection_resumed({
            "credentials": {
                "bot_token": "wx_fake_token_gamma_003",
                "bot_id": ALT_BOT_WX,
                "user_id": ALT_OWNER_WX,
                "base_url": "https://ilinkai.weixin.qq.com",
            }
        })
        self.assertEqual(self.driver._cursor, "")
        self.assertEqual(self.driver._context_token, "")

        # 5 images -> first 4 decrypted, 5th reported in unsupported_media; voice transcript omitted when disabled.
        client = self.driver._make_client("https://ilinkai.weixin.qq.com", "wx_fake_token_gamma_003")
        creds = self.driver._creds
        img_key = bytes.fromhex("2233445566778899aabbccddeeff0011")
        items = [{"type": ILINK_CLIENT.ITEM_VOICE, "voice_item": {"text": "这段语音不应进入正文"}}]
        for idx in range(5):
            param = f"five_img_{idx}"
            self.server.state.cdn_blobs[param] = ILINK_CRYPTO.encrypt_aes_ecb(b"\x89PNG\r\n\x1a\n" + bytes([idx]) * 16, img_key)
            items.append({
                "type": ILINK_CLIENT.ITEM_IMAGE,
                "image_item": {"media": {"encrypt_query_param": param}, "aeskey": img_key.hex()},
            })
        wire_msg = ILINK_CLIENT.decode_wire_message({
            "message_id": 7777,
            "from_user_id": ALT_OWNER_WX,
            "message_type": ILINK_CLIENT.MSG_TYPE_USER,
            "context_token": CTX_TOKEN_2,
            "item_list": items,
        })
        assert wire_msg is not None
        payload = self.driver.handle_inbound_message(client, creds, wire_msg)
        assert payload is not None
        self.assertEqual(payload["text"], "", "voice transcript must be ignored when receive_voice_transcript=False")
        self.assertEqual(len(payload["attachments"]), 4)
        self.assertIn("更多的图片", payload["unsupported_media"])

        # Verify shared vs isolated space routing in CardRouting._handle_plain_butler.
        state_dir = Path(self.tmp.name) / "space-state"
        state_dir.mkdir(parents=True)
        rt = _DummyRuntime(state_dir, feishu_enabled=False)
        acc = Access(rt)
        rt.access = acc
        captured: list[tuple[str, str]] = []

        class _FakeButler:
            def handle_event(self, ch_ctx, synthetic, _is_owner):
                captured.append((synthetic["chat_id"], ch_ctx.options.get("reply_chat_id", "")))
                return True

        routing_stub = types.SimpleNamespace(
            runtime=rt,
            butler=_FakeButler(),
            _channel_ctx=lambda bctx, ev: CardRouting._channel_ctx(None, bctx, ev),
            _enrich_plain_text=lambda sdir, ev, txt, include_quote: txt,
        )
        from dataclasses import dataclass as _dc

        @_dc(frozen=True)
        class _MiniCtx:
            state_dir: Path
            channel: str = "web"
            account_id: str = ""
            options: dict = field(default_factory=dict)

        mini_ctx = _MiniCtx(state_dir=state_dir)
        wx_chat = channel_ids.make_chat_id("wechat", OWNER_WX, OWNER_WX)
        for mode in ("shared", "isolated"):
            ev = types.SimpleNamespace(
                channel="wechat",
                account_id=OWNER_WX,
                chat_id=wx_chat,
                raw_peer_id=OWNER_WX,
                actor_id=channel_ids.make_actor_id("wechat", OWNER_WX, OWNER_WX),
                message_id=f"m_{mode}",
                event_id=f"e_{mode}",
                chat_type="p2p",
                space_mode=mode,
                attachments=(),
                quoted_text="",
                unsupported_media=(),
            )
            CardRouting._handle_plain_butler(routing_stub, mini_ctx, ev, types.SimpleNamespace(text="hello"))
        self.assertEqual(captured[0], (channel_ids.WEB_OWNER_SPACE, wx_chat))
        self.assertEqual(captured[1], (wx_chat, wx_chat))


class RealSubprocessEndToEndTests(unittest.TestCase):
    """Real ``python -I`` subprocess E2E wired through PluginManager + AuthFlowManager + SubprocessChannelAdapter."""

    def test_real_subprocess_full_lifecycle_qr_pin_media_router_and_minus14(self):
        server = _MockILinkServer()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_home = root / "data-home"
            state_dir = root / "state"
            state_dir.mkdir(parents=True)

            # Copy plugin into an installable version dir and add a thin test entrypoint wrapper
            # that routes https://*.weixin.qq.com to the local mock server while executing real plugin_main.py.
            paths = plugin_store.PluginPaths(data_home=data_home, state_dir=state_dir)
            ver_dir = paths.plugin_version_dir("wechat-ilink", "1.0.0")
            shutil.copytree(PLUGIN_SRC, ver_dir)

            wrapper = ver_dir / "test_local_entry.py"
            wrapper.write_text(
                "\n".join([
                    "import http.client, importlib.util, os, sys, urllib.parse, urllib.request",
                    "from pathlib import Path",
                    "pdir = Path(__file__).resolve().parent",
                    "spec = importlib.util.spec_from_file_location('plugin_main', pdir / 'plugin_main.py')",
                    "pm = importlib.util.module_from_spec(spec)",
                    "spec.loader.exec_module(pm)",
                    "orig_load = pm.load_plugin_modules",
                    f"local_origin = {server.base_url!r}",
                    "def patched_load():",
                    "    mods = orig_load()",
                    "    cmod = mods['client']",
                    "    class _LocalWeixinHandler(urllib.request.HTTPSHandler):",
                    "        def https_open(self, req):",
                    "            parts = urllib.parse.urlsplit(req.full_url)",
                    "            url = local_origin + parts.path + (f'?{parts.query}' if parts.query else '')",
                    "            lreq = urllib.request.Request(url, data=req.data, headers=dict(req.header_items()), method=req.get_method())",
                    "            lreq.timeout = getattr(req, 'timeout', 15.0)",
                    "            return self.do_open(http.client.HTTPConnection, lreq)",
                    "    orig_init = cmod.ILinkClient.__init__",
                    "    def patched_init(self, *a, **kw):",
                    "        orig_init(self, *a, **kw)",
                    "        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), cmod._NoRedirectHandler(), _LocalWeixinHandler())",
                    "    cmod.ILinkClient.__init__ = patched_init",
                    "    return mods",
                    "pm.load_plugin_modules = patched_load",
                    "raise SystemExit(pm.main())",
                ]) + "\n",
                encoding="utf-8",
            )

            # Rewrite manifest entry in this temp installation to launch test_local_entry.py under python -I.
            mpath = ver_dir / "covey-plugin.json"
            mdata = json.loads(mpath.read_text(encoding="utf-8"))
            mdata["runtime"]["entry"] = ["python", "-I", "test_local_entry.py"]
            mpath.write_text(json.dumps(mdata, ensure_ascii=False, indent=2), encoding="utf-8")

            # Seed installed registry record so PluginManager manages the plugin normally.
            plugin_store.upsert_installed(paths, "wechat-ilink", {
                "id": "wechat-ilink",
                "current_version": "1.0.0",
                "enabled": False,
                "install_source": "local",
                "market_id": "local-e2e",
                "runtime_kind": "python_venv",
                "installed_at": "2026-12-08T00:00:00Z",
            })

            os.environ["MOCK_ILINK_ORIGIN"] = server.base_url
            manager = PluginManager(paths)
            try:
                manifest = plugin_manifest.load_manifest(ver_dir, allow_core_hook=False)
                runtime = _DummyRuntime(state_dir, feishu_enabled=False)
                access = Access(runtime)
                registry = ChannelRegistry()
                runtime.channels = registry
                router = TextInteractionRouter()

                received_events = []
                received_flag = threading.Event()

                adapter = SubprocessChannelAdapter.from_manifest(
                    "wechat-ilink",
                    manager.supervisor,
                    manifest,
                    access=access,
                )
                manager.supervisor.add_notification_listener(
                    lambda pid, method, params: adapter.handle_notification(method, params) if pid == "wechat-ilink" else None
                )
                registry.register(adapter, priority=80)

                def _on_inbound(ev):
                    received_events.append(ev)
                    received_flag.set()

                manager.enable_plugin("wechat-ilink")
                adapter.start(_on_inbound, start_process=False)

                # 1. Real subprocess AuthFlowManager: QR -> scanned -> PIN -> succeeded + owner-identity auto-bind!
                server.state.qr_script = [
                    {"status": "scaned"},
                    {"status": "need_verifycode"},
                    {
                        "status": "confirmed",
                        "bot_token": TOKEN_ALPHA,
                        "ilink_bot_id": BOT_WX,
                        "ilink_user_id": OWNER_WX,
                        "baseurl": "https://ilinkai.weixin.qq.com",
                    },
                ]
                auth_flow = AuthFlowManager(paths, manager.supervisor)
                s0 = auth_flow.start("wechat-ilink")
                self.assertEqual(s0["state"], "qr")
                self.assertTrue(s0.get("qr_matrix"), "AuthFlowManager should render QR matrix")

                s1 = auth_flow.poll(s0["session_id"])
                self.assertEqual(s1["state"], "scanned")
                s2 = auth_flow.poll(s0["session_id"])
                self.assertEqual(s2["state"], "pin")
                s3 = auth_flow.submit(s0["session_id"], {"pin": "123456"}, step_id="pin")
                self.assertEqual(s3["state"], "succeeded")

                # Verify sealed credentials and owner-identity.json binding!
                sealed = plugin_secrets.read_connection_secrets(paths, s0["connection_id"])
                self.assertEqual(sealed["bot_token"], TOKEN_ALPHA)
                ident = owner_identity.read_identity(state_dir)
                assert ident is not None
                self.assertIn(OWNER_WX, ident.actors_for("wechat"))
                bound_chat = ident.chat_for("wechat")
                self.assertEqual(bound_chat, channel_ids.make_chat_id("wechat", OWNER_WX, OWNER_WX))
                self.assertTrue(access.agent_chat(bound_chat), "isolated WeChat bound chat must be recognized as owner agent chat")

                # 2. Push an inbound message with encrypted image -> subprocess poller decrypts -> adapter receives!
                img_key = bytes.fromhex("0102030405060708090a0b0c0d0e0f10")
                raw_img = b"\x89PNG\r\n\x1a\ne2e_inbound_png"
                server.state.cdn_blobs["e2e_img_param"] = ILINK_CRYPTO.encrypt_aes_ecb(raw_img, img_key)
                server.state.poll_batches.append({
                    "ret": 0,
                    "get_updates_buf": "e2e_cur_1",
                    "longpolling_timeout_ms": 15000,
                    "msgs": [{
                        "message_id": 5001,
                        "from_user_id": OWNER_WX,
                        "message_type": ILINK_CLIENT.MSG_TYPE_USER,
                        "create_time_ms": int(time.time() * 1000),
                        "context_token": CTX_TOKEN_1,
                        "item_list": [
                            {"type": ILINK_CLIENT.ITEM_TEXT, "text_item": {"text": "帮我看看这张截图"}},
                            {
                                "type": ILINK_CLIENT.ITEM_IMAGE,
                                "image_item": {
                                    "media": {"encrypt_query_param": "e2e_img_param"},
                                    "aeskey": img_key.hex(),
                                },
                            },
                        ],
                    }],
                })

                self.assertTrue(received_flag.wait(timeout=8.0), "subprocess poller did not deliver channel.receive")
                ev = received_events[0]
                self.assertTrue(ev.is_owner)
                self.assertEqual(ev.chat_id, bound_chat)
                self.assertEqual(ev.space_mode, "shared")
                self.assertEqual(len(ev.attachments), 1)
                self.assertEqual(Path(ev.attachments[0].path).read_bytes(), raw_img)

                # Verify CardRouting._enrich_plain_text stages attachment into <state_dir>/incoming_media/!
                dummy_routing = types.SimpleNamespace(runtime=runtime)
                enriched = CardRouting._enrich_plain_text(dummy_routing, state_dir, ev, ev.text, include_quote=True)
                self.assertIn("incoming_media", enriched)
                staged_files = list((state_dir / "incoming_media").iterdir())
                self.assertEqual(len(staged_files), 1)
                self.assertEqual(staged_files[0].read_bytes(), raw_img)

                # Verify image-only message (empty text) routes cleanly instead of being dropped!
                img_only = types.SimpleNamespace(
                    is_owner=True, text="", attachments=ev.attachments, quoted_text="", unsupported_media=(),
                    channel="wechat", chat_id=bound_chat,
                )
                self.assertEqual(router.route(img_only).action, "butler")
                quote_only = types.SimpleNamespace(
                    is_owner=True, text="", attachments=(), quoted_text="[T42] 旧消息", unsupported_media=(),
                    channel="wechat", chat_id=bound_chat,
                )
                q_dec = router.route(quote_only)
                self.assertEqual(q_dec.action, "topic_message")
                self.assertEqual(q_dec.topic_label, "T42")

                # 3. Typing + outbound text & image via SubprocessChannelAdapter -> real subprocess!
                target = ChannelTarget(channel="wechat", chat_id=ev.chat_id, account_id=ev.account_id, raw_peer_id=ev.raw_peer_id)
                self.assertTrue(adapter.send_typing(target, on=True))
                self.assertTrue(adapter.send_typing(target, on=False))
                self.assertEqual(len(server.state.typing_calls), 2)
                out_img = root / "reply.png"
                out_img.write_bytes(b"\x89PNG\r\n\x1a\noutbound_png")
                send_res = adapter.send(
                    target,
                    "e2e-send-1",
                    OutboundMessage(
                        text="收到，已处理完毕。",
                        attachments=(AttachmentRef(kind="image", path=str(out_img), name="reply.png"),),
                    ),
                )
                self.assertEqual(send_res.outcome, SEND_SENT)
                self.assertEqual(len(server.state.sent_messages), 2)
                self.assertEqual(len(server.state.sent_messages[0]["body"]["msg"]["item_list"]), 1)
                self.assertEqual(len(server.state.sent_messages[1]["body"]["msg"]["item_list"]), 1)

                # 4. ret == -2 over real subprocess -> SEND_NOT_SENT + reply_window_expired!
                server.state.send_error_queue.append({"ret": -2, "errmsg": "expired"})
                res_m2 = adapter.send(target, "e2e-send-2", OutboundMessage(text="after window"))
                self.assertEqual(res_m2.outcome, SEND_NOT_SENT)
                self.assertFalse(res_m2.retryable)
                self.assertEqual(res_m2.error_code, "reply_window_expired")

                # 5. errcode == -14 over real subprocess -> adapter status transitions to auth_expired!
                server.state.poll_batches.append({"errcode": -14, "errmsg": "replaced"})
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline and adapter.status().state != "auth_expired":
                    time.sleep(0.1)
                self.assertEqual(adapter.status().state, "auth_expired")

                adapter.stop()
                manager.disable_plugin("wechat-ilink")
            finally:
                os.environ.pop("MOCK_ILINK_ORIGIN", None)
                manager.close()
                server.close()


if __name__ == "__main__":
    unittest.main()
