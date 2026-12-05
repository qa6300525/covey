"""Unit tests for covey/app/web_semantic_search.py (T165 semantic search via Bridge outbox)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from covey.app import butler_search, web_semantic_search
from covey.app.web_ops import Ops
from covey.app.web_sync import WebSync
from covey.core import projects, redaction, topic_gist
from covey.core.web_sync import Ledger
from covey.core.jobs import upsert_job_record
from covey.app.track_standby import Failed
from covey.backends.claude.bridge import ClaudeBackend
from covey.core.state import write_json
from covey.core.topics import topic_file


class _DummyRuntime:
    def __init__(self) -> None:
        self.logs: list[str] = []

    def log(self, msg: str) -> None:
        self.logs.append(msg)


class _DummyTopics:
    def __init__(self) -> None:
        self.apps = {}


class _DummyEnv:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.runtime = _DummyRuntime()
        self.topics = _DummyTopics()


class _DummyOps:
    def __init__(self, state_dir: Path) -> None:
        self.env = _DummyEnv(state_dir)
        self.runtime = self.env.runtime


class WebSemanticSearchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.chat = "oc_owner_private"
        self.ops = _DummyOps(self.state)
        web_semantic_search.clear_cache()
        butler_search._checkpoints.clear()

    def tearDown(self) -> None:
        web_semantic_search.clear_cache()
        butler_search._checkpoints.clear()
        self.tmp.cleanup()

    def _seed_topic(
        self,
        topic_id: str,
        *,
        number: int,
        title: str,
        job_id: int,
        user_text: str,
        final_text: str,
        artifacts: list[str] | None = None,
        gist: dict | None = None,
        history_lines: list[str] | None = None,
        redacted: bool = False,
    ) -> None:
        meta = {"number": number, "title": title, "workspace_name": "covey"}
        if redacted:
            meta[redaction.TOPIC_KEY] = True
        write_json(topic_file(self.state, topic_id), meta)
        cp_path = self.state / "checkpoints" / f"cp-{job_id}.json"
        if artifacts:
            write_json(cp_path, {"artifacts": artifacts, "phase": "完成"})
        upsert_job_record(
            self.state,
            f"m-{job_id}",
            message_id=f"m-{job_id}",
            chat_id=self.chat,
            topic_id=topic_id,
            job_id=job_id,
            status="completed",
            user_text=user_text,
            final_text=final_text,
            checkpoint_path=str(cp_path) if artifacts else "",
            workspace_name="covey",
            created_at=f"2026-12-04T10:{job_id:02d}:00+08:00",
        )
        if gist:
            topic_gist.save(self.state, topic_id, gist, source="turn", job=f"m-{job_id}")
        if history_lines:
            hist = self.state / "topics" / topic_id / "history.jsonl"
            hist.parent.mkdir(parents=True, exist_ok=True)
            hist.write_text("\n".join(history_lines) + "\n", encoding="utf-8")

    def test_semantic_search_returns_ranked_hits_pinpoints_seq_and_skips_redacted(self) -> None:
        self._seed_topic(
            "topic_mobile_scroll",
            number=162,
            title="手机端话题打开定位顶部",
            job_id=10,
            user_text="手机端打开话题抽屉停在中间",
            final_text="已修复滚动容器定位",
            artifacts=["/tmp/mobile-scroll-fix.log"],
            gist={"essence": "修复手机网页工作台点击话题后抽屉滚到中间的问题", "goal": "打开抽屉停在顶部", "involves": "web/client"},
            history_lines=[
                json.dumps({"role": "owner", "body": "手机端抽屉定位不对"}, ensure_ascii=False),
                json.dumps({"role": "agent", "body": "已修复并产出 mobile-scroll-fix.log"}, ensure_ascii=False),
            ],
        )
        self._seed_topic(
            "topic_secret",
            number=163,
            title="脱敏敏感话题",
            job_id=11,
            user_text="敏感内容",
            final_text="敏感回复",
            redacted=True,
        )

        captured_payloads: list[dict] = []

        def fake_ask(system, data, **kwargs):
            self.assertEqual(kwargs.get("cwd"), self.state)
            captured_payloads.append(json.loads(data))
            inner = json.dumps(
                {
                    "hits": [
                        {"index": 1, "reason": "修复了手机抽屉打开时滚动停在中间的问题", "artifact": "mobile-scroll-fix.log"},
                        {"index": 99, "reason": "越界索引应被忽略", "artifact": ""},
                    ]
                },
                ensure_ascii=False,
            )
            return json.dumps({"result": inner}, ensure_ascii=False)

        with mock.patch("covey.app.web_semantic_search.track_judge.tools", return_value=("fake", None)), \
             mock.patch("covey.app.web_semantic_search.track_judge.ask", side_effect=fake_ask) as ask_mock:
            raw = web_semantic_search.semantic_search(self.ops, self.state, self.chat, {"query": "之前修手机打开位置不对的那个", "limit": 5})
            parsed = json.loads(raw)

            # Cached call should not re-invoke track_judge.ask
            raw2 = web_semantic_search.semantic_search(self.ops, self.state, self.chat, {"query": "之前修手机打开位置不对的那个", "limit": 5})
            self.assertEqual(raw, raw2)
            self.assertEqual(ask_mock.call_count, 1)

        # Redacted topic must never reach the model catalog
        self.assertEqual(len(captured_payloads[0]["catalog"]), 1)
        self.assertEqual(captured_payloads[0]["catalog"][0]["t"], "T162")
        self.assertEqual(parsed["scanned"], 1)
        self.assertEqual(len(parsed["hits"]), 1)
        hit = parsed["hits"][0]
        self.assertEqual(hit["topic_key"], "topic_mobile_scroll")
        self.assertEqual(hit["number"], 162)
        self.assertEqual(hit["seq"], 2)
        self.assertIn("mobile-scroll-fix.log", hit["artifacts"])
        self.assertIn("滚动", hit["reason"])

    def test_search_model_uses_only_claude_and_overrides_shared_gateway(self) -> None:
        self._seed_topic(
            "topic_one", number=10, title="搜索模型选择", job_id=20,
            user_text="搜索专用模型", final_text="完成",
        )
        ctx = SimpleNamespace(backend_cmd=["claude"], options={}, state_dir=self.state, workdir=self.state, device="")
        claude = SimpleNamespace(harness=SimpleNamespace(backend=ClaudeBackend(), context=ctx))
        envelope = json.dumps({"result": json.dumps({"hits": [{"index": 1}]})})
        with mock.patch.dict(os.environ, {
            "COVEY_WEB_SEMANTIC_CLAUDE_MODEL": "example/light-model",
            "COVEY_JUDGE_GATEWAY": "example:shared-model",
        }):
            for enabled in (True, False):
                with self.subTest(claude_enabled=enabled):
                    web_semantic_search.clear_cache()
                    # The native choice must not receive a Claude-compatible route name.
                    self.ops.env.topics.apps = {"codex": mock.Mock()}
                    if enabled:
                        self.ops.env.topics.apps["claude"] = claude
                    with mock.patch("covey.app.track_judge.run", return_value=envelope) as run, \
                         mock.patch("covey.app.track_judge.judge_gateway.ask", return_value=envelope) as gateway, \
                         mock.patch("covey.app.track_judge.ask_native") as native:
                        result = json.loads(web_semantic_search.semantic_search(
                            self.ops, self.state, self.chat, {"query": "搜索模型"},
                        ))
                    gateway.assert_not_called()
                    native.assert_not_called()
                    if enabled:
                        self.assertNotIn("degraded", result)
                        self.assertEqual(result["hits"][0]["topic_key"], "topic_one")
                        run.assert_called_once()
                        argv = run.call_args.args[0]
                        self.assertEqual(argv[argv.index("--model") + 1], "example/light-model")
                        self.assertEqual(run.call_args.args[-1], 25)
                    else:
                        run.assert_not_called()
                        self.assertIn("degraded", result)
            self.assertEqual(os.environ["COVEY_JUDGE_GATEWAY"], "example:shared-model")

    def test_semantic_search_degrades_gracefully_when_model_fails(self) -> None:
        self._seed_topic(
            "topic_one",
            number=10,
            title="碳排放压测脚本",
            job_id=20,
            user_text="写一个压测脚本",
            final_text="完成",
            artifacts=["/tmp/run_carbon.py"],
        )
        with mock.patch("covey.app.web_semantic_search.track_judge.tools", return_value=("fake", None)), \
             mock.patch("covey.app.web_semantic_search.track_judge.ask", side_effect=Failed("timeout")):
            raw = web_semantic_search.semantic_search(self.ops, self.state, self.chat, {"query": "压测脚本"})
            parsed = json.loads(raw)
        self.assertEqual(parsed["hits"], [])
        self.assertEqual(parsed["scanned"], 1)
        self.assertIn("degraded", parsed)

    def test_semantic_search_propagates_programming_type_error(self) -> None:
        self._seed_topic(
            "topic_bug",
            number=11,
            title="调用签名回归测试",
            job_id=21,
            user_text="测试参数错误不吞错",
            final_text="完成",
        )
        with mock.patch("covey.app.web_semantic_search.track_judge.tools", return_value=("fake", None)), \
             mock.patch("covey.app.web_semantic_search.track_judge.ask", side_effect=TypeError("unexpected keyword")):
            with self.assertRaisesRegex(TypeError, "unexpected keyword"):
                web_semantic_search.semantic_search(self.ops, self.state, self.chat, {"query": "签名回归"})

    def test_semantic_search_rejects_invalid_query(self) -> None:
        with self.assertRaises(ValueError):
            web_semantic_search.semantic_search(self.ops, self.state, self.chat, {"query": "   "})

    def test_web_ops_to_slow_inbox_ack_preserves_full_json_payload(self) -> None:
        import threading

        ledger = Ledger(self.state)
        ledger.take("op-sem-1", "semantic_search")
        long_json = json.dumps(
            {
                "query": "手机打开停在中间",
                "scanned": 158,
                "hits": [
                    {
                        "topic_key": f"tk-{i}",
                        "number": 160 + i,
                        "title": "标题" * 15,
                        "seq": 2,
                        "reason": "语义命中说明" * 8,
                        "artifacts": ["a.log", "b.py"],
                        "at": 1700000000.0,
                    }
                    for i in range(6)
                ],
            },
            ensure_ascii=False,
        )
        self.assertGreater(len(long_json), 1000)

        acks: list[tuple] = []

        class _FakeClient:
            def request(self, method, path, body=None):
                acks.append((method, path, body))
                return {"ok": True}

        class _FakeRuntime:
            class _Access:
                def owner_chat(self):
                    return "oc_owner"

            access = _Access()

            def log(self, msg):
                pass

        class _FakeEnv:
            state_dir = self.state
            runtime = _FakeRuntime()
            topics = None

        sync = object.__new__(WebSync)
        sync.ops = Ops(_FakeEnv())
        sync.runtime = _FakeRuntime()
        sync.client = _FakeClient()
        sync.wake = threading.Event()
        sync._in_flight_lock = threading.Lock()
        sync._in_flight_ops = {"op-sem-1"}
        sync.touch_soon = lambda t: None

        with mock.patch("covey.app.web_semantic_search.semantic_search", return_value=long_json):
            sync._run_slow_inbox_op(
                ledger,
                {"kind": "semantic_search", "payload": {"query": "手机打开停在中间"}},
                "op-sem-1",
                42,
                "semantic_search",
            )

        saved = ledger.get("op-sem-1")
        self.assertEqual(saved["state"], "failed")
        self.assertIn("重新搜索", saved["message"])
        self.assertNotIn("手机打开停在中间", saved["message"])
        self.assertEqual(acks[0][2]["results"][0]["state"], "done")
        ack_msg = acks[0][2]["results"][0]["message"]
        self.assertEqual(ack_msg, long_json)
        self.assertEqual(len(json.loads(ack_msg)["hits"]), 6)

    def test_lead_topic_is_excluded_from_catalog(self) -> None:
        proj = projects.new_record(chat_id=self.chat, name="专项A", goal="目标")
        lead_tid = projects.lead_topic_id(self.chat, proj["id"])
        write_json(projects.record_path(self.state, proj["id"]), proj)
        self._seed_topic(
            lead_tid,
            number=999,
            title="[Bridge 唤醒] 收件箱有新回执",
            job_id=30,
            user_text="[Bridge 唤醒] 收件箱有新回执",
            final_text="ok",
        )
        meta = json.loads(topic_file(self.state, lead_tid).read_text(encoding="utf-8"))
        meta["project"] = projects.project_field(proj["id"], projects.LEAD)
        meta["chat_id"] = self.chat
        write_json(topic_file(self.state, lead_tid), meta)
        with mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"}):
            items = web_semantic_search._build_catalog(self.state, self.chat)
        self.assertEqual(items, [])


if __name__ == "__main__":
    unittest.main()
