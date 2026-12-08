"""Tests for primary-node read-only peer query tools (covey/app/butler_peer.py) and tool gating."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import butler_peer, project_lead, prompts
from covey.app.web_push_client import WebError
from covey.core import butler, butler_tool_specs, web_sync


def _write_web_config(root: Path, base_url: str, key: str = "secret-key", name: str = "web.json") -> Path:
    key_file = root / f"{name}.key"
    key_file.write_text(key, encoding="utf-8")
    cfg = root / name
    cfg.write_text(json.dumps({"base_url": base_url, "key_file": str(key_file)}), encoding="utf-8")
    return cfg


class FakeClient:
    def __init__(self, responses=None, error=None):
        self.responses = dict(responses or {})
        self.error = error
        self.calls = []

    def request(self, method, path, body=None, *, timeout=None):
        self.calls.append((method, path, body, timeout))
        if self.error is not None:
            raise self.error
        if path in self.responses:
            return self.responses[path]
        raise AssertionError(f"unexpected request: {method} {path}")


class PeerToolGatingTest(unittest.TestCase):
    def test_primary_configured_and_tool_listing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            primary_cfg = _write_web_config(root, "https://example.test/app/demo/openapi", name="primary.json")
            peer_cfg = _write_web_config(root, "https://example.test/app/demo/openapi/node/win-pc", name="peer.json")

            self.assertFalse(web_sync.is_peer_url("https://example.test/app/demo/openapi"))
            self.assertTrue(web_sync.is_peer_url("https://example.test/app/demo/openapi/node/win-pc"))

            off_env = {}
            self.assertFalse(web_sync.primary_configured(off_env))
            self.assertFalse(any(t["name"] in butler_tool_specs.PEER_NAMES for t in butler_tool_specs.listed(off_env)))
            self.assertFalse(any(t["name"] in butler_tool_specs.PEER_NAMES for t in butler_tool_specs.lead_tools(off_env)))

            peer_env = {"COVEY_WEB": "1", "COVEY_WEB_CONFIG": str(peer_cfg)}
            self.assertFalse(web_sync.primary_configured(peer_env))
            self.assertFalse(any(t["name"] in butler_tool_specs.PEER_NAMES for t in butler_tool_specs.listed(peer_env)))

            primary_env = {"COVEY_WEB": "1", "COVEY_WEB_CONFIG": str(primary_cfg)}
            self.assertTrue(web_sync.primary_configured(primary_env))
            butler_names = {t["name"] for t in butler_tool_specs.listed(primary_env)}
            lead_names = {t["name"] for t in butler_tool_specs.lead_tools(primary_env)}
            for name in butler_tool_specs.PEER_NAMES:
                self.assertIn(name, butler_names)
                self.assertIn(name, lead_names)
                self.assertIn(name, butler_tool_specs.ALL_NAMES)

    def test_mcp_config_and_rules_only_when_primary_web_enabled(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            primary_cfg = _write_web_config(root, "http://127.0.0.1:18650/openapi")
            with mock.patch.dict(os.environ, {}, clear=True):
                cfg_off = butler.mcp_config(root, root, "job-1", "python3")
                self.assertNotIn("COVEY_WEB", cfg_off["mcpServers"][butler.MCP_SERVER]["env"])
                self.assertNotIn("peer_nodes", prompts.butler_rules())
                self.assertNotIn("peer_nodes", project_lead.lead_rules())

            with mock.patch.dict(os.environ, {"COVEY_WEB": "1", "COVEY_WEB_CONFIG": str(primary_cfg)}, clear=True):
                cfg_on = butler.mcp_config(root, root, "job-1", "python3")
                mcp_env = cfg_on["mcpServers"][butler.MCP_SERVER]["env"]
                self.assertEqual(mcp_env.get("COVEY_WEB"), "1")
                self.assertEqual(mcp_env.get("COVEY_WEB_CONFIG"), str(primary_cfg))
                self.assertIn("peer_nodes", prompts.butler_rules())
                self.assertIn("peer_nodes", project_lead.lead_rules())


class ButlerPeerHandlersTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.primary_cfg = _write_web_config(self.root, "https://example.test/app/demo/openapi")
        self.env_patch = mock.patch.dict(os.environ, {"COVEY_WEB": "1", "COVEY_WEB_CONFIG": str(self.primary_cfg)}, clear=True)
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        self._td.cleanup()

    def _req(self, tool: str, args=None):
        return SimpleNamespace(tool=tool, args=args or {})

    def test_peer_nodes_and_topics_and_search(self):
        client = FakeClient({
            "/sync/nodes": {"nodes": [{"node": "win-pc", "label": "数据机 win-pc", "at": "2026-12-08T15:00:00Z"}]},
            "/sync/peers/topics?node=win-pc&limit=10&q=unity": {
                "node": "win-pc",
                "synced_at": "2026-12-08T15:00:00Z",
                "total": 2,
                "truncated": True,
                "topics": [{
                    "key": "win-topic-1",
                    "number": 12,
                    "title": "Unity 构建排查",
                    "state": "在做",
                    "workspace": "game-client",
                    "model_name": "GPT-5",
                    "latest": "正在编译 Android 包",
                }],
                "questions": [{"topic_key": "win-topic-1", "state": "open"}],
            },
            "/sync/peers/search?node=win-pc&q=gradle&limit=5": {
                "node": "win-pc",
                "synced_at": "2026-12-08T15:00:00Z",
                "q": "gradle",
                "hits": [{
                    "topic_key": "win-topic-1",
                    "number": 12,
                    "title": "Unity 构建排查",
                    "seq": 3,
                    "snippet": "gradle build failed",
                }],
            },
        })
        env = SimpleNamespace(web_client=client)

        res_nodes = butler_peer.peer_nodes(env, self._req("peer_nodes"))
        self.assertTrue(res_nodes["ok"])
        self.assertIn("win-pc", res_nodes["text"])
        self.assertIn("2026-12-08T15:00:00Z", res_nodes["text"])
        self.assertEqual(client.calls[0][3], butler_peer.PEER_TIMEOUT)

        res_topics = butler_peer.peer_topics(env, self._req("peer_topics", {"node": "win-pc", "query": "unity", "limit": 10}))
        self.assertTrue(res_topics["ok"])
        self.assertIn("T12", res_topics["text"])
        self.assertIn("有待答问题", res_topics["text"])
        self.assertIn("共 2 个，只列了前 1 个", res_topics["text"])

        res_search = butler_peer.peer_search(env, self._req("peer_search", {"node": "win-pc", "query": "gradle", "limit": 5}))
        self.assertTrue(res_search["ok"])
        self.assertIn("第 3 轮", res_search["text"])
        self.assertIn("gradle build failed", res_search["text"])

    def test_peer_topic_read_resolves_t_number_and_truncates(self):
        long_body = "A" * (butler_peer.TURN_CHARS + 50)
        client = FakeClient({
            "/sync/peers/topics?node=win-pc&limit=200": {
                "node": "win-pc",
                "topics": [{"key": "win-topic-1", "number": 12, "title": "Unity 构建排查"}],
            },
            "/sync/peers/topics/win-topic-1/turns?node=win-pc": {
                "node": "win-pc",
                "synced_at": "2026-12-08T15:05:00Z",
                "topic": {"key": "win-topic-1", "number": 12, "title": "Unity 构建排查", "state": "等你", "workspace": "game"},
                "question": {"state": "open", "questions": [{"id": "q1"}]},
                "turns": [
                    {"seq": 1, "role": "owner", "body": "第一轮"},
                    {"seq": 2, "role": "assistant", "status": "completed", "body": long_body},
                ],
            },
        })
        env = SimpleNamespace(web_client=client)
        res = butler_peer.peer_topic_read(env, self._req("peer_topic_read", {"node": "win-pc", "topic": "T12", "turns": 1}))
        self.assertTrue(res["ok"])
        self.assertIn("最近同步：2026-12-08T15:05:00Z", res["text"])
        self.assertIn("当前待答问题：1 题", res["text"])
        self.assertIn("已省略更早的 1 轮", res["text"])
        self.assertIn("已截断", res["text"])
        self.assertTrue(res["data"]["truncated"])

    def test_peer_errors_and_switch_off_return_clear_chinese_value_error(self):
        env = SimpleNamespace(web_client=FakeClient(error=WebError("http 403", 403)))
        with self.assertRaisesRegex(ValueError, "HTTP 403"):
            butler_peer.peer_nodes(env, self._req("peer_nodes"))

        env_timeout = SimpleNamespace(web_client=FakeClient(error=WebError("TimeoutError")))
        with self.assertRaisesRegex(ValueError, "已快速放弃"):
            butler_peer.peer_nodes(env_timeout, self._req("peer_nodes"))

        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "COVEY_WEB!=1"):
                butler_peer.peer_nodes(env, self._req("peer_nodes"))


if __name__ == "__main__":
    unittest.main()
