"""Unified Harness-agnostic subagent tracking, cards and subagents_only state."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from covey.app.interaction import Interaction
from covey.backends.agy.bridge import AntigravityEventAdapter, CONVERSATIONS
from covey.backends.claude.events import ClaudeEventAdapter
from covey.core import subagents as core_subagents
from covey.core.jobs import job_key, upsert_job_record


def _make_interaction(state_dir: Path, harness_name: str, topic_id: str, model: str = "test/model"):
    class FakeCards:
        def queue_trace(self, ctx, job, urgent):
            pass

        def trace_updates(self, job):
            return SimpleNamespace(submit=lambda *a, **kw: None)

    harness = SimpleNamespace(name=harness_name, voice=None)
    inter = Interaction(
        harness,
        runtime=SimpleNamespace(),
        messenger=SimpleNamespace(),
        cards=FakeCards(),
        questions=SimpleNamespace(),
        steering=SimpleNamespace(),
    )
    ctx = SimpleNamespace(state_dir=state_dir, topic_id=topic_id, model=model)
    job = SimpleNamespace(
        message_id="om_1",
        job_id=1,
        topic_id=topic_id,
        chat_id="oc_1",
        session_id="sess-root-1",
        trace_lock=threading.Lock(),
        tool_trace=None,
        timings={},
        backend_retry={},
        activity_monitor=None,
        answer_finalized=False,
        execution_started=False,
        agents={},
        cancel_event=threading.Event(),
    )
    upsert_job_record(state_dir, job.message_id, job_id=job.job_id, topic_id=topic_id, chat_id="oc_1", status="running")
    return inter, ctx, job


class UnifiedSubagentsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)

    def tearDown(self):
        core_subagents.invalidate_topic_cache(self.state)
        self.tmp.cleanup()

    def test_claude_subagent_populates_card_steps_usage_conclusion_and_turns(self):
        topic_id = "topic-claude-1"
        inter, ctx, job = _make_interaction(self.state, "claude", topic_id, model="claude-share/claude-opus-5-5")
        adapter = ClaudeEventAdapter(lambda kind, data: inter.structured_harness_event(ctx, job, kind, data, None))

        # 1. Main agent spawns a Claude subagent via Agent tool_use
        adapter.accept({
            "type": "assistant",
            "message": {
                "id": "msg_root_1",
                "content": [{
                    "type": "tool_use",
                    "id": "toolu_sub_1",
                    "name": "Agent",
                    "input": {
                        "description": "核查子 Agent 管线",
                        "prompt": "只读检查 core/subagents.py 和 web_collect.py 的数据流",
                        "subagent_type": "Explore",
                        "model": "claude-sonnet-4-6",
                    },
                }],
            },
        })

        cards, _ = core_subagents.sync_topic_subagents(self.state, topic_id, [])
        self.assertEqual(len(cards), 1)
        c = cards[0]
        self.assertEqual(c["thread_id"], "toolu_sub_1")
        self.assertEqual(c["name"], "核查子 Agent 管线")
        self.assertEqual(c["status"], "running")
        self.assertIn("core/subagents.py", c["task"])
        self.assertEqual(c["role"], "Explore")
        self.assertEqual(c["model"], "claude-sonnet-4-6")

        # 2. Subagent executes a tool and reports usage
        adapter.accept({
            "type": "assistant",
            "parent_tool_use_id": "toolu_sub_1",
            "message": {
                "id": "msg_sub_1",
                "stop_reason": "tool_use",
                "usage": {
                    "input_tokens": 1200,
                    "cache_read_input_tokens": 300,
                    "cache_creation_input_tokens": 100,
                    "output_tokens": 250,
                },
                "content": [{
                    "type": "tool_use",
                    "id": "toolu_child_read",
                    "name": "Read",
                    "input": {"file_path": "covey/core/subagents.py"},
                }],
            },
        })
        adapter.accept({
            "type": "user",
            "parent_tool_use_id": "toolu_sub_1",
            "message": {
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": "toolu_child_read",
                    "content": "file content",
                }],
            },
        })
        # 3. Subagent finishes and returns conclusion
        adapter.accept({
            "type": "user",
            "message": {
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": "toolu_sub_1",
                    "content": [{"type": "text", "text": "已完成检查，产物见 covey/core/subagents.py。"}],
                }],
            },
        })

        cards, turns_map = core_subagents.sync_topic_subagents(self.state, topic_id, [])
        self.assertEqual(len(cards), 1)
        c = cards[0]
        self.assertEqual(c["status"], "completed")
        self.assertEqual(c["step_count"], 1)
        self.assertEqual(len(c["recent_steps"]), 1)
        self.assertEqual(c["recent_steps"][0]["name"], "read")
        self.assertEqual(c["recent_steps"][0]["status"], "done")
        self.assertEqual(c["tokens"]["output"], 250)
        self.assertEqual(c["tokens"]["input"], 1600)
        self.assertEqual(c["tokens"]["cache_read"], 300)
        self.assertEqual(c["tokens"]["total"], 1850)
        self.assertIn("已完成检查", c["conclusion"])
        self.assertIn("covey/core/subagents.py", c["artifacts"])

        turns = turns_map.get("toolu_sub_1") or []
        self.assertEqual([t["role"] for t in turns], ["owner", "agent"])
        self.assertIn("core/subagents.py", turns[0]["body"])
        self.assertEqual(len(turns[1]["tool_calls"]), 1)
        self.assertIn("已完成检查", turns[1]["body"])

    def test_agy_subagent_creates_card_updates_steps_usage_and_completes_from_db(self):
        topic_id = "topic-agy-1"
        root_cid = "28d001da-10e7-414d-ab33-191a20b8dc9d"
        sub_cid = "ed6b39a6-47af-4dbd-87f6-15e2e6bbd6e2"

        # Prepare a minimal agy WAL sqlite db matching agy 1.5.21 step payloads
        agy_home = self.state / "agy-home"
        db_dir = agy_home / CONVERSATIONS
        db_dir.mkdir(parents=True, exist_ok=True)
        main_db = db_dir / f"{root_cid}.db"
        con = sqlite3.connect(main_db)
        con.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, step_payload BLOB)")
        invoke_payload = (
            b'invoke_subagent '
            + json.dumps({
                "Prompt": "只读审查 covey 后端架构并给出量化证据",
                "Role": "架构审查员",
                "TypeName": "research",
            }, ensure_ascii=False).encode("utf-8")
            + b' Created the following subagent: '
            + json.dumps({"conversationId": sub_cid}).encode("utf-8")
        )
        msg_payload = (
            f"[Message] sender={sub_cid} ".encode("utf-8")
            + json.dumps({"Message": "架构审查完成：发现 3 个核心改进点。"}, ensure_ascii=False).encode("utf-8")
        )
        con.execute("INSERT INTO steps VALUES (?, ?, ?)", (15, 132, invoke_payload))
        con.execute("INSERT INTO steps VALUES (?, ?, ?)", (26, 101, msg_payload))
        con.commit()
        con.close()

        inter, ctx, job = _make_interaction(self.state, "agy", topic_id, model="gemini-4-carbon-low")
        adapter = AntigravityEventAdapter(
            lambda kind, data: inter.structured_harness_event(ctx, job, kind, data, None),
            model="gemini-4-carbon-low",
        )
        adapter.home = agy_home
        adapter.conversation = root_cid

        # 1. Root invokes subagent
        now = time.time()
        adapter.accept({
            "event": "step_update",
            "step_update": {
                "conversation_id": root_cid,
                "step_index": 15,
                "state": "DONE",
                "step_type": "subagent",
                "tool_name": "invoke_subagent",
                "subagent_info": {"subagents": [{"role": "架构审查员", "type_name": "research"}]},
            },
        }, now)

        cards, _ = core_subagents.sync_topic_subagents(self.state, topic_id, [])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["thread_id"], sub_cid)
        self.assertEqual(cards[0]["name"], "架构审查员")
        self.assertEqual(cards[0]["status"], "running")
        self.assertIn("只读审查 covey 后端架构", cards[0]["task"])
        self.assertEqual(cards[0]["role"], "research")

        # 2. Subagent runs its own tool and model response
        adapter.accept_subagent({
            "conversation_id": sub_cid,
            "step_index": 1,
            "state": "ACTIVE",
            "step_type": "tool",
            "tool_name": "run_command",
            "tool_info": {"name": "run_command", "parameters": {"CommandLine": "rg -n subagent covey/"}},
        }, now + 1)
        adapter.accept_subagent({
            "conversation_id": sub_cid,
            "step_index": 1,
            "state": "DONE",
            "step_type": "tool",
            "tool_name": "run_command",
            "tool_info": {"name": "run_command", "parameters": {"CommandLine": "rg -n subagent covey/"}},
        }, now + 2)
        adapter.accept_subagent({
            "conversation_id": sub_cid,
            "step_index": 2,
            "state": "DONE",
            "step_type": "agent_response",
            "text_delta": "子代理中间结论",
            "usage": {"input_tokens": 5000, "output_tokens": 400, "cache_read_tokens": 1000},
        }, now + 3)

        # 3. Root receives system_message with subagent conclusion
        adapter.accept({
            "event": "step_update",
            "step_update": {
                "conversation_id": root_cid,
                "step_index": 26,
                "state": "DONE",
                "step_type": "system_message",
            },
        }, now + 4)

        cards, turns_map = core_subagents.sync_topic_subagents(self.state, topic_id, [])
        self.assertEqual(len(cards), 1)
        c = cards[0]
        self.assertEqual(c["status"], "completed")
        self.assertEqual(c["step_count"], 1)
        self.assertEqual(c["recent_steps"][0]["name"], "bash")
        self.assertEqual(c["recent_steps"][0]["status"], "done")
        self.assertEqual(c["tokens"]["input"], 6000)
        self.assertEqual(c["tokens"]["output"], 400)
        self.assertEqual(c["tokens"]["cache_read"], 1000)
        self.assertEqual(c["tokens"]["total"], 6400)
        self.assertIn("发现 3 个核心改进点", c["conclusion"])
        self.assertTrue(c["rollout_path"].endswith(f"{sub_cid}.db"))
        self.assertEqual(len(turns_map.get(sub_cid) or []), 2)

    def test_cancelled_turn_marks_active_event_subagents_interrupted(self):
        topic_id = "topic-stop-1"
        inter, ctx, job = _make_interaction(self.state, "claude", topic_id)
        inter.structured_harness_event(ctx, job, "agent_state", {
            "id": "toolu_stop_1", "name": "长调研", "status": "running", "started_at": time.time(),
            "description": "检查历史记录",
        }, None)
        job.cancel_event.set()
        inter.structured_harness_event(ctx, job, "trace_finished", {}, None)
        cards, _ = core_subagents.sync_topic_subagents(self.state, topic_id, [])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["status"], "interrupted")

    def test_web_collect_marks_subagents_only_for_non_invited_active_subagents(self):
        from covey.app.web_collect import Collector

        topic_id = "topic-only-sub-1"
        chat = "oc_owner"
        t0 = 1796280000.0
        upsert_job_record(
            self.state, "om_done_1", job_id=1, topic_id=topic_id, chat_id=chat,
            status="done", backend="claude", updated_at=t0,
        )
        core_subagents.record_event(
            self.state,
            topic_id=topic_id,
            parent_thread_id="sess-1",
            agent_id="toolu_bg_1",
            data={"name": "后台检索", "status": "running", "started_at": int(t0), "description": "查全部引用"},
            model="claude-share/claude-opus-5-5",
        )
        app = SimpleNamespace(
            state_dir=self.state,
            owner_chat=lambda: chat,
            runtime=SimpleNamespace(log=lambda *a, **kw: None),
            workspaces=SimpleNamespace(list=lambda: []),
            harnesses=SimpleNamespace(menu=lambda *a, **kw: {}),
        )
        col = Collector(app)
        records = [
            {"key": "om_done_1", "job_id": 1, "topic_id": topic_id, "chat_id": chat,
             "status": "done", "backend": "claude", "updated_at": t0}
        ]
        items = col.topic_items(self.state, chat, topic_id, records, t0 + 1)
        data = next(each["data"] for each in items if each["type"] == "topic" and each["key"] == topic_id)
        self.assertEqual(data["state"], "在做")
        self.assertEqual(data["tone"], "running")
        self.assertEqual(data["subagents_live"], 1)
        self.assertTrue(data.get("subagents_only"))
        self.assertEqual(data["subagents"][0]["name"], "后台检索")

        # Complete the subagent -> topic returns to normal non-running state
        core_subagents.record_event(
            self.state,
            topic_id=topic_id,
            parent_thread_id="sess-1",
            agent_id="toolu_bg_1",
            data={"name": "后台检索", "status": "completed", "ended_at": int(t0 + 5), "summary": "共找到 12 处引用"},
            model="claude-share/claude-opus-5-5",
        )
        items2 = col.topic_items(self.state, chat, topic_id, records, t0 + 6)
        data2 = next(each["data"] for each in items2 if each["type"] == "topic" and each["key"] == topic_id)
        self.assertNotEqual(data2["state"], "在做")
        self.assertNotIn("subagents_only", data2)
        self.assertNotIn("subagents_live", data2)
        self.assertEqual(data2["subagents"][0]["status"], "completed")
        self.assertIn("12 处引用", data2["subagents"][0]["conclusion"])

    def test_persisted_directory_index_caches_by_mtime_and_invalidates_on_write(self):
        import os as _os

        t1, t2 = "topic-cache-1", "topic-cache-2"
        core_subagents.record_event(
            self.state, topic_id=t1, parent_thread_id="p1", agent_id="a1",
            data={"name": "子1", "status": "running", "started_at": 1000},
        )
        core_subagents.record_event(
            self.state, topic_id=t2, parent_thread_id="p2", agent_id="a2",
            data={"name": "子2", "status": "completed", "started_at": 1001, "ended_at": 1002},
        )

        # Warm the directory index once, then verify repeated reads do NOT rescan the directory.
        core_subagents.list_persisted(self.state)
        scandir_calls = 0
        orig_scandir = _os.scandir

        def counting_scandir(path="."):
            nonlocal scandir_calls
            scandir_calls += 1
            return orig_scandir(path)

        with patch("covey.core.subagents.os.scandir", side_effect=counting_scandir):
            for _ in range(20):
                self.assertEqual(core_subagents.active_topic_ids(self.state), {t1})
                self.assertEqual(len(core_subagents.list_persisted(self.state, t1)), 1)
                self.assertEqual(len(core_subagents.list_persisted(self.state, t2)), 1)
            self.assertEqual(scandir_calls, 0)

            # Updating a subagent invalidates the cache and returns the fresh state immediately.
            core_subagents.record_event(
                self.state, topic_id=t1, parent_thread_id="p1", agent_id="a1",
                data={"name": "子1", "status": "completed", "ended_at": 1010, "summary": "done"},
            )
            self.assertEqual(core_subagents.active_topic_ids(self.state), set())
            self.assertEqual(scandir_calls, 1)

    def test_interaction_handles_missing_topic_id_on_ctx_or_job(self):
        inter, _, job = _make_interaction(self.state, "claude", "")
        bare_ctx = SimpleNamespace(state_dir=self.state)
        bare_job = SimpleNamespace(
            message_id=job.message_id, job_id=job.job_id,
            trace_lock=threading.Lock(), tool_trace=None, timings={},
            backend_retry={}, activity_monitor=None, answer_finalized=False,
            execution_started=False, agents={}, cancel_event=threading.Event(),
        )
        # Must not raise AttributeError when ctx or job lacks topic_id
        inter.structured_harness_event(bare_ctx, bare_job, "subtask_usage", {
            "agents": {"a1": {"name": "sub", "level": 1, "input_tokens": 10, "output_tokens": 5}},
            "unreported": 0, "pending": 0,
        }, None)
        inter.structured_harness_event(bare_ctx, bare_job, "agent_state", {
            "id": "a1", "name": "sub", "status": "running", "started_at": 1000,
        }, None)
        inter.structured_harness_event(bare_ctx, bare_job, "tool", {
            "id": "t1", "name": "bash", "detail": "ls", "status": "done", "started_at": 1000, "child_id": "a1",
        }, None)
        inter.structured_harness_event(bare_ctx, bare_job, "trace_finished", {}, None)

    def test_orphan_subagents_reconciled_on_startup_and_idle_topic_without_harming_live_or_grace(self):
        from covey.app.web_collect import Collector
        from covey.core.jobs import upsert_job_record

        now = int(time.time())
        # 1. Idle topic with an old orphan event subagent (e.g. T140 explorer_p0_4_6-1711)
        core_subagents.record_event(
            self.state, topic_id="topic_orphan", harness="maso",
            parent_thread_id="p1", agent_id="explorer_orphan_1",
            data={"id": "explorer_orphan_1", "name": "explorer_p0_4_6", "status": "running", "started_at": now - 600},
        )
        orphan_path = self.state / "subagents" / "explorer_orphan_1.json"
        orphan_rec = json.loads(orphan_path.read_text(encoding="utf-8"))
        orphan_rec["last_activity_at"] = now - 600
        orphan_path.write_text(json.dumps(orphan_rec), encoding="utf-8")
        core_subagents.invalidate_topic_cache(self.state, "topic_orphan")

        # 2. Live topic with a running job: must NOT be touched on startup
        core_subagents.record_event(
            self.state, topic_id="topic_live", harness="maso",
            parent_thread_id="p2", agent_id="sub_live_1",
            data={"id": "sub_live_1", "name": "live_worker", "status": "running", "started_at": now - 600},
        )
        live_path = self.state / "subagents" / "sub_live_1.json"
        live_rec = json.loads(live_path.read_text(encoding="utf-8"))
        live_rec["last_activity_at"] = now - 600
        live_path.write_text(json.dumps(live_rec), encoding="utf-8")

        # 3. Codex event subagent & invited subagent: must NOT be touched by reconcile_orphan_subagents
        core_subagents.record_event(
            self.state, topic_id="topic_codex", harness="codex",
            parent_thread_id="p3", agent_id="codex_sub_1",
            data={"id": "codex_sub_1", "name": "codex_worker", "status": "running", "started_at": now - 600},
        )
        invited_path = self.state / "subagents" / "invited_1.json"
        invited_path.write_text(json.dumps({
            "thread_id": "invited_1", "topic_id": "topic_inv", "source": "invited",
            "status": "running", "started_at": now - 600, "last_activity_at": now - 600,
        }), encoding="utf-8")
        core_subagents.invalidate_topic_cache(self.state)

        # Startup reconciliation: grace_seconds=0, live_topics={"topic_live"}
        closed = core_subagents.reconcile_orphan_subagents(
            self.state, live_topics={"topic_live"}, grace_seconds=0, now=now,
            reason="服务重启时父话题已无在跑任务，子 Agent 未收到结束事件，已自动标记中断",
        )
        self.assertEqual(closed, ["explorer_orphan_1"])
        orphan_after = json.loads(orphan_path.read_text(encoding="utf-8"))
        self.assertEqual(orphan_after["status"], "interrupted")
        self.assertEqual(orphan_after["end_reason"], "orphan")
        self.assertIn("服务重启时父话题已无在跑任务", orphan_after["conclusion"])
        self.assertEqual(json.loads(live_path.read_text(encoding="utf-8"))["status"], "running")
        self.assertEqual(json.loads((self.state / "subagents" / "codex_sub_1.json").read_text(encoding="utf-8"))["status"], "running")
        self.assertEqual(json.loads(invited_path.read_text(encoding="utf-8"))["status"], "running")

        # 4. Idle topic web_collect safeguard: grace window protects fresh subagent, closes stale orphan
        chat_id = "oc_idle_test"
        tid_idle = "topic_idle_wc"
        upsert_job_record(
            self.state, "om_done_wc",
            chat_id=chat_id, topic_id=tid_idle, harness_id="maso",
            status="completed", created_at=now - 120, ended_at=now - 10, prompt="done",
        )
        core_subagents.record_event(
            self.state, topic_id=tid_idle, harness="maso",
            parent_thread_id="p4", agent_id="sub_grace_1",
            data={"id": "sub_grace_1", "name": "grace_worker", "status": "running", "started_at": now - 5},
        )
        collector = Collector(SimpleNamespace(apps={}, runtime=SimpleNamespace(log=lambda *a, **k: None)))
        collector.look_inputs(self.state, chat_id)
        recs = [{"message_id": "om_done_wc", "chat_id": chat_id, "topic_id": tid_idle, "status": "completed", "created_at": now - 120, "ended_at": now - 10}]
        # Within 30s grace window: stays running and subagents_only=True
        items_grace = collector.topic_items(self.state, chat_id, tid_idle, recs, now=now)
        row_grace = next(it["data"] for it in items_grace if it["type"] == "topic")
        self.assertTrue(row_grace["subagents_only"])
        self.assertEqual(json.loads((self.state / "subagents" / "sub_grace_1.json").read_text(encoding="utf-8"))["status"], "running")

        # After grace window (>30s): automatically marked interrupted and subagents_only becomes False
        items_stale = collector.topic_items(self.state, chat_id, tid_idle, recs, now=now + core_subagents.ORPHAN_GRACE_SECONDS + 5)
        row_stale = next(it["data"] for it in items_stale if it["type"] == "topic")
        self.assertFalse(row_stale.get("subagents_only"))
        after_stale = json.loads((self.state / "subagents" / "sub_grace_1.json").read_text(encoding="utf-8"))
        self.assertEqual(after_stale["status"], "interrupted")
        self.assertEqual(after_stale["end_reason"], "orphan")
        self.assertTrue(after_stale["conclusion"])


if __name__ == "__main__":
    unittest.main()
