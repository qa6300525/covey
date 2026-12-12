"""Tests for primary-node read-only peer query tools (covey/app/butler_peer.py) and tool gating."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import butler_peer, prompts
from covey.app.butler import butler_tools
from covey.app.project import project_lead
from covey.app.web.web_push_client import WebError
from covey.core import butler, butler_mcp, butler_requests, butler_tool_specs, web_sync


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
                self.assertNotIn(name, butler_tool_specs.ALL_NAMES)

            # 无效凭据文件（不存在或为空）不得暴露 peer_* 工具
            missing_key_cfg = root / "missing_key.json"
            missing_key_cfg.write_text(json.dumps({
                "base_url": "https://example.test/app/demo/openapi",
                "key_file": str(root / "does-not-exist.key"),
            }), encoding="utf-8")
            empty_key_cfg = _write_web_config(root, "https://example.test/app/demo/openapi", key="   ", name="empty.json")
            for bad_cfg in (missing_key_cfg, empty_key_cfg):
                bad_env = {"COVEY_WEB": "1", "COVEY_WEB_CONFIG": str(bad_cfg)}
                self.assertFalse(web_sync.primary_configured(bad_env))
                self.assertFalse(any(t["name"] in butler_tool_specs.PEER_NAMES for t in butler_tool_specs.listed(bad_env)))
                self.assertFalse(any(t["name"] in butler_tool_specs.PEER_NAMES for t in butler_tool_specs.lead_tools(bad_env)))

            # MCP Server 在主节点有效配置下接受 peer_nodes，关闭时拒绝
            seen = []
            submit = lambda state, name, args, job_key: seen.append(name) or {"ok": True, "text": "ok", "data": {}}  # noqa: E731
            srv_on = butler_mcp.Server({butler.STATE_ENV: str(root), butler.JOB_ENV: "j", **primary_env}, submit=submit)
            self.assertFalse(srv_on.call({"name": "peer_nodes", "arguments": {}})["isError"])
            self.assertEqual(seen, ["peer_nodes"])
            srv_off = butler_mcp.Server({butler.STATE_ENV: str(root), butler.JOB_ENV: "j"}, submit=submit)
            self.assertTrue(srv_off.call({"name": "peer_nodes", "arguments": {}})["isError"])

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
            "/sync/peers/topics?node=win-pc&number=12&limit=5": {
                "node": "win-pc",
                "topics": [{"key": "win-topic-1", "number": 12, "title": "Unity 构建排查"}],
            },
            "/sync/peers/topics/win-topic-1/turns?node=win-pc": {
                "node": "win-pc",
                "synced_at": "2026-12-08T15:05:00Z",
                "total_turns": 240,
                "turns_truncated": True,
                "topic": {"key": "win-topic-1", "number": 12, "title": "Unity 构建排查", "state": "等你", "workspace": "game"},
                "question": {"state": "open", "questions": [{"id": "q1"}]},
                "turns": [
                    {"seq": 239, "role": "owner", "body": "第 239 轮"},
                    {"seq": 240, "role": "assistant", "status": "completed", "body": long_body},
                ],
            },
        })
        env = SimpleNamespace(web_client=client)
        res = butler_peer.peer_topic_read(env, self._req("peer_topic_read", {"node": "win-pc", "topic": "T12", "turns": 1}))
        self.assertTrue(res["ok"])
        self.assertIn("最近同步：2026-12-08T15:05:00Z", res["text"])
        self.assertIn("当前待答问题：1 题", res["text"])
        self.assertIn("本次返回最近 2 轮，已同步共 240 轮", res["text"])
        self.assertIn("更早轮次已在服务端截断", res["text"])
        self.assertIn("已省略更早的 1 轮", res["text"])
        self.assertIn("已截断", res["text"])
        self.assertEqual(res["data"]["total_turns"], 240)
        self.assertEqual(res["data"]["returned_turns"], 2)
        self.assertTrue(res["data"]["server_truncated"])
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

        # key_file 指向不存在文件时，报 ValueError 而非 FileNotFoundError
        missing_cfg = self.root / "bad_web.json"
        missing_cfg.write_text(json.dumps({
            "base_url": "https://example.test/app/demo/openapi",
            "key_file": str(self.root / "nonexistent.key"),
        }), encoding="utf-8")
        with mock.patch.dict(os.environ, {"COVEY_WEB": "1", "COVEY_WEB_CONFIG": str(missing_cfg)}, clear=True):
            with self.assertRaisesRegex(ValueError, "未配置主节点"):
                butler_peer.peer_nodes(env, self._req("peer_nodes"))

    def test_peer_query_runs_off_main_tools_queue_without_blocking_local_tools(self):
        started = threading.Event()
        release = threading.Event()
        local_done = threading.Event()

        def slow_peer(env, req):
            started.set()
            release.wait(timeout=5.0)
            return {"ok": True, "text": "peer ok", "data": {}}

        def fast_local(env, req):
            local_done.set()
            return {"ok": True, "text": "local ok", "data": {}}

        env = SimpleNamespace(
            state_dir=self.root,
            runtime=SimpleNamespace(log=lambda *a, **k: None, access=SimpleNamespace(owner_chat=lambda: "oc_owner")),
            serving=lambda chat: mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *a: False),
            chat=lambda: "oc_owner",
        )
        tools = butler_tools.ButlerTools(env, handlers={"peer_nodes": slow_peer, "repos_list": fast_local})
        tools.refusal = lambda req: None

        req_dir = butler_requests.folder(self.root)
        peer_req_id = "req-peer-1"
        local_req_id = "req-local-1"
        now = time.time()
        (req_dir / f"{peer_req_id}.json").write_text(
            json.dumps({"id": peer_req_id, "tool": "peer_nodes", "args": {}, "job_key": "job-1", "created_at": now}),
            encoding="utf-8",
        )
        (req_dir / f"{local_req_id}.json").write_text(
            json.dumps({"id": local_req_id, "tool": "repos_list", "args": {}, "job_key": "job-1", "created_at": now + 0.01}),
            encoding="utf-8",
        )

        tools.tick()
        self.assertTrue(started.wait(timeout=2.0), "slow peer tool should start on background thread")
        self.assertTrue(local_done.wait(timeout=2.0), "local tool must not be blocked by slow peer tool")
        local_ans = json.loads((req_dir / f"{local_req_id}.answer.json").read_text(encoding="utf-8"))
        self.assertEqual(local_ans.get("text"), "local ok")

        # 放行远端查询后，peer_nodes 也应正常写回结果
        release.set()
        deadline = threading.Event()
        peer_ans_path = req_dir / f"{peer_req_id}.answer.json"
        for _ in range(50):
            if peer_ans_path.exists():
                break
            deadline.wait(0.05)
        self.assertTrue(peer_ans_path.exists(), "peer tool should write answer after release")
        peer_ans = json.loads(peer_ans_path.read_text(encoding="utf-8"))
        self.assertEqual(peer_ans.get("text"), "peer ok")


if __name__ == "__main__":
    unittest.main()
