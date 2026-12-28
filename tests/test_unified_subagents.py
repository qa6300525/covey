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
from covey.backends.codex.events import CodexEventAdapter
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

    def test_unindexed_agy_subagent_steps_count_uncached_input_and_deduplicate_native_ids(self):
        updates = []
        adapter = AntigravityEventAdapter(lambda kind, data: updates.append(data) if kind == "subtask_usage" else None)
        adapter._upsert_subagent("child", time.time())
        step = dict(state="DONE", step_type="agent_response", conversation_id="child",
                    usage=dict(input_tokens=15, output_tokens=2, cache_read_tokens=None))
        for event in (step, dict(step), dict(step, step_id="a"), dict(step, step_id="a"), dict(step, step_id="b")):
            adapter.accept_subagent(event, time.time())
        child = updates[-1]["agents"]["child"]
        self.assertEqual((child["input_tokens"], child["output_tokens"], child["cache_read_tokens"]), (60, 8, 0))
        self.assertEqual(updates[-1]["unreported"], 0)

    def test_agy_missing_usage_then_duplicate_completion_is_not_a_zero_or_double_count(self):
        from covey.core.jobs import find_job_record
        topic = "topic-agy-usage"
        inter, ctx, job = _make_interaction(self.state, "agy", topic)
        adapter = AntigravityEventAdapter(lambda k, d: inter.structured_harness_event(ctx, job, k, d, None))
        adapter._upsert_subagent("child1", time.time())
        step = {"step_index": 7, "state": "DONE", "step_type": "agent_response", "conversation_id": "child1"}
        adapter.accept_subagent(step, time.time())
        def report():
            return find_job_record(self.state, job.message_id).get("subtask_usage") or {}
        self.assertEqual(report().get("unreported"), 1)
        cards, _ = core_subagents.sync_topic_subagents(self.state, topic, [])
        self.assertEqual(cards[0]["tokens"], {"unreported": True})
        step["usage"] = {"input_tokens": 50, "cache_read_tokens": 10, "output_tokens": 4}
        adapter.accept_subagent(step, time.time())
        adapter.accept_subagent(step, time.time())
        self.assertEqual(report()["unreported"], 0)
        self.assertEqual(report()["levels"][0]["input_tokens"], 60)
        cards, _ = core_subagents.sync_topic_subagents(self.state, topic, [])
        self.assertEqual(cards[0]["tokens"]["total"], 64)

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

    def test_codex_turn_end_and_stop_settle_event_and_rollout_subagents_without_touching_others(self):
        """Codex trace_finished (normal end and cancelled stop) settles both event and rollout-synced
        active subagents under the topic, keeps them interrupted across unchanged rollout re-syncs,
        and never touches completed siblings, invited subagents, or other topics."""
        for stopped, expected_reason in ((False, "turn_finished"), (True, "turn_stopped")):
            with self.subTest(stopped=stopped):
                topic = f"topic_codex_settle_{int(stopped)}"
                parent = f"p-codex-{int(stopped)}"
                ev_id = f"codex-ev-{int(stopped)}"
                ro_id = f"codex-ro-{int(stopped)}"
                sib_done_id = f"codex-sib-done-{int(stopped)}"
                inv_id = f"codex-inv-{int(stopped)}"
                other_id = f"codex-other-{int(stopped)}"

                inter, ctx, job = _make_interaction(self.state, "codex", topic)
                job.session_id = parent

                # Prepare real rollout JSONL files that still end in task_started ("running").
                ro_file = self.state / f"rollout-{ro_id}.jsonl"
                ro_rows = [
                    {"type": "session_meta", "payload": {
                        "id": ro_id, "parent_thread_id": parent, "thread_source": "subagent"}},
                    {"type": "event_msg", "payload": {"type": "task_started"}},
                ]
                ro_file.write_text("".join(json.dumps(r) + "\n" for r in ro_rows), encoding="utf-8")
                ro_meta = core_subagents._read_session_meta(ro_file)

                ev_file = self.state / f"rollout-{ev_id}.jsonl"
                ev_rows = [
                    {"type": "session_meta", "payload": {
                        "id": ev_id, "parent_thread_id": parent, "thread_source": "subagent"}},
                    {"type": "event_msg", "payload": {"type": "task_started"}},
                ]
                ev_file.write_text("".join(json.dumps(r) + "\n" for r in ev_rows), encoding="utf-8")
                ev_meta = core_subagents._read_session_meta(ev_file)

                inter.structured_harness_event(ctx, job, "agent_state", {
                    "id": ev_id, "name": "ev-worker", "status": "running", "started_at": 100,
                }, None)
                inter.structured_harness_event(ctx, job, "agent_state", {
                    "id": ro_id, "name": "ro-worker", "status": "running", "started_at": 101,
                }, None)
                # Completed sibling, invited subagent, and another topic's running subagent.
                inter.structured_harness_event(ctx, job, "agent_state", {
                    "id": sib_done_id, "name": "sib-done", "status": "completed", "started_at": 90, "ended_at": 95,
                }, None)
                (self.state / "subagents" / f"{inv_id}.json").write_text(json.dumps({
                    "thread_id": inv_id, "topic_id": topic, "source": "invited",
                    "status": "running", "started_at": 95, "last_activity_at": 95,
                }), encoding="utf-8")
                (self.state / "subagents" / f"{other_id}.json").write_text(json.dumps({
                    "thread_id": other_id, "topic_id": f"other-{topic}", "source": "rollout", "harness": "codex",
                    "status": "running", "started_at": 95, "last_activity_at": 95,
                }), encoding="utf-8")
                core_subagents.invalidate_topic_cache(self.state)

                # Sync ro_id mid-turn so its persisted source becomes "rollout" before trace_finished.
                with patch.object(core_subagents, "_scan_codex_subagents", return_value=({parent: [ro_meta]}, {ro_id: ro_meta})):
                    mid_cards, _ = core_subagents.sync_topic_subagents(self.state, topic, [parent])
                    mid_by_id = {c["thread_id"]: c for c in mid_cards}
                    self.assertEqual(mid_by_id[ro_id]["status"], "running")

                if stopped:
                    job.cancel_event.set()
                inter.structured_harness_event(ctx, job, "trace_finished", {}, None)

                persisted = {r["thread_id"]: r for r in core_subagents.list_persisted(self.state, topic)}
                self.assertEqual((persisted[ev_id]["status"], persisted[ev_id].get("end_reason")), ("interrupted", expected_reason))
                self.assertEqual((persisted[ro_id]["status"], persisted[ro_id].get("end_reason")), ("interrupted", expected_reason))
                self.assertEqual(persisted[sib_done_id]["status"], "completed")
                self.assertEqual(persisted[inv_id]["status"], "running")
                other_after = json.loads((self.state / "subagents" / f"{other_id}.json").read_text(encoding="utf-8"))
                self.assertEqual(other_after["status"], "running")

                # Re-syncing both unchanged rollouts must keep both interrupted (no resurrection).
                core_subagents.invalidate_topic_cache(self.state, topic)
                with patch.object(
                    core_subagents,
                    "_scan_codex_subagents",
                    return_value=({parent: [ro_meta, ev_meta]}, {ro_id: ro_meta, ev_id: ev_meta}),
                ):
                    after_cards, _ = core_subagents.sync_topic_subagents(self.state, topic, [parent])
                    after_by_id = {c["thread_id"]: c for c in after_cards}
                    self.assertEqual(after_by_id[ro_id]["status"], "interrupted")
                    self.assertEqual(after_by_id[ev_id]["status"], "interrupted")
                    # A second sync pass must also keep ev_id (now source="rollout") interrupted.
                    core_subagents.invalidate_topic_cache(self.state, topic)
                    after_cards2, _ = core_subagents.sync_topic_subagents(self.state, topic, [parent])
                    after_by_id2 = {c["thread_id"]: c for c in after_cards2}
                    self.assertEqual(after_by_id2[ev_id]["status"], "interrupted")
                    self.assertEqual(after_by_id2[ro_id]["status"], "interrupted")

    def _first_sync_after_settlement(self, turns, expected, known=True, resumed=False, stale=False):
        topic, parent, child = "first-sync", "parent", "child"
        inter, ctx, job = _make_interaction(self.state, "codex", topic)
        job.session_id = parent
        adapter = CodexEventAdapter(
            lambda kind, data: inter.structured_harness_event(ctx, job, kind, data, None), parent)
        adapter.agents({"agentsStates": {child: {"status": "running"}}, "turnId": "parent-turn"})
        if resumed:
            adapter.child("turn/started", {"threadId": child, "turn": {"id": "earlier"}})
            adapter.child("turn/completed", {"threadId": child, "turn": {"id": "earlier", "status": "completed"}})
            adapter.agents({"tool": "resumeAgent", "agentsStates": {child: {"status": "running"}}})
        if known:
            adapter.child("turn/started", {"threadId": child, "turn": {"id": "old"}})
        rollout = self.state / "rollout-child.jsonl"
        rows = [{"type": "session_meta", "payload": {
            "id": child, "parent_thread_id": parent, "thread_source": "subagent"}}]
        index = {}
        if stale:
            start = {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "earlier"}}
            rollout.write_text(json.dumps(rows[0]) + "\n" + json.dumps(start) + "\n")
            index[child] = core_subagents._read_session_meta(rollout)
        with patch.object(core_subagents, "_scan_codex_subagents", return_value=({parent: list(index.values())}, index)):
            if stale:
                core_subagents.sync_topic_subagents(self.state, topic, [parent])
            inter.structured_harness_event(ctx, job, "trace_finished", {}, None)
        rows.append({"type": "turn_context", "payload": {"turn_id": "context-only"}})
        rows.extend({"type": "event_msg", "payload": {"type": "task_started", "turn_id": turn}}
                    for turn in turns)
        rows.append({"type": "event_msg", "payload": {
            "type": "token_count", "info": {"total_token_usage": {"input_tokens": 12}}}})
        rollout.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        meta = core_subagents._read_session_meta(rollout)
        with patch.object(core_subagents, "_scan_codex_subagents", return_value=({parent: [meta]}, {child: meta})):
            cards, _ = core_subagents.sync_topic_subagents(self.state, topic, [parent])
            if not known:
                self.assertEqual(cards[0]["status"], "interrupted")
                with rollout.open("a") as log:
                    log.write(json.dumps({"type": "event_msg", "payload": {
                        "type": "task_started", "turn_id": "later"}}) + "\n")
                core_subagents.invalidate_topic_cache(self.state, topic)
                cards, _ = core_subagents.sync_topic_subagents(self.state, topic, [parent])
        saved = core_subagents.list_persisted(self.state, topic)[0]
        self.assertEqual((cards[0]["status"], saved["status"], saved["tokens"]["input"]),
                         (expected, expected, 12))

    def test_new_turn_before_first_rollout_sync_reopens(self):
        self._first_sync_after_settlement(["old", "new"], "running")

    def test_old_turn_before_first_rollout_sync_stays_interrupted(self):
        self._first_sync_after_settlement(["old", "old"], "interrupted")

    def test_no_known_child_turn_before_first_sync_stays_interrupted(self):
        self._first_sync_after_settlement(["old", "new"], "interrupted", known=False)

    def test_only_earlier_turn_known_at_settlement_stays_interrupted(self):
        self._first_sync_after_settlement(["earlier", "old"], "interrupted", known=False, resumed=True)

    def test_finished_turn_in_lagging_log_is_not_the_current_turn(self):
        self._first_sync_after_settlement(["earlier", "old"], "interrupted", known=False, resumed=True, stale=True)

    def test_lagging_log_does_not_replace_current_child_start(self):
        self._first_sync_after_settlement(["earlier", "old", "new"], "running", resumed=True, stale=True)

    def test_settled_codex_subagent_ignores_late_non_start_rollout_append_but_reopens_on_new_task_started(self):
        """After fallback settlement marks a Codex subagent interrupted (normal turn end, cancelled
        close_turn, or web_stop), late non-start rollout appends such as token_count must keep it
        interrupted, while a genuine new task_started event in the rollout reopens it to running."""
        import threading
        from covey.backends.codex.turn import close_turn

        for mode in ("completed", "cancelled", "web_stop"):
            with self.subTest(mode=mode):
                topic = f"topic_late_append_{mode}"
                parent = f"parent-late-{mode}"
                child = f"child-late-{mode}"
                inter, ctx, job = _make_interaction(self.state, "codex", topic)
                job.session_id = parent
                if mode == "cancelled":
                    job.cancel_event.set()
                rollout = self.state / f"rollout-{child}.jsonl"
                rows = [
                    {"type": "session_meta", "payload": {
                        "id": child, "parent_thread_id": parent, "thread_source": "subagent"}},
                    {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "old"}},
                ]
                rollout.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
                meta = core_subagents._read_session_meta(rollout)

                def _append_token_count():
                    with rollout.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps({"type": "event_msg", "payload": {
                            "type": "token_count", "info": {"total_token_usage": {"input_tokens": 10}}}}) + "\n")

                with patch.object(core_subagents, "_scan_codex_subagents", return_value=({parent: [meta]}, {child: meta})):
                    before, _ = core_subagents.sync_topic_subagents(self.state, topic, [parent])
                    self.assertEqual(before[0]["status"], "running")

                    if mode == "web_stop":
                        closed = core_subagents.reconcile_orphan_subagents(
                            self.state, topic_id=topic, grace_seconds=0, include_rollout=True, end_reason="web_stop",
                        )
                        self.assertEqual(closed, [child])
                        _append_token_count()
                    else:
                        settled_at_close = []

                        def _close():
                            settled_at_close.append(core_subagents.list_persisted(self.state, topic)[0]["status"])
                            _append_token_count()
                            return True

                        def _event(kind, payload, _rpc):
                            if kind == "trace_finished":
                                inter.structured_harness_event(ctx, job, kind, payload, None)

                        rpc = SimpleNamespace(
                            input_lock=threading.Lock(), accepting_input=True,
                            close=_close, process=SimpleNamespace(poll=lambda: 0),
                        )
                        self.assertEqual(close_turn(rpc, lambda _: None, _event, mode, ""), (mode, "", True, True))
                        self.assertEqual(settled_at_close, ["interrupted"])

                    # Late token_count append must NOT reopen the settled subagent.
                    core_subagents.invalidate_topic_cache(self.state, topic)
                    after, _ = core_subagents.sync_topic_subagents(self.state, topic, [parent])
                    persisted = core_subagents.list_persisted(self.state, topic)[0]
                    self.assertEqual(after[0]["status"], "interrupted")
                    self.assertEqual(persisted["status"], "interrupted")
                    self.assertEqual(persisted["tokens"]["input"], 10)

                    # A genuine new task_started in the rollout reopens it back to running.
                    with rollout.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "new"}}) + "\n")
                    core_subagents.invalidate_topic_cache(self.state, topic)
                    reopened, _ = core_subagents.sync_topic_subagents(self.state, topic, [parent])
                    persisted_reopened = core_subagents.list_persisted(self.state, topic)[0]
                    self.assertEqual(reopened[0]["status"], "running")
                    self.assertEqual(persisted_reopened["status"], "running")

    def test_same_second_post_settle_token_append_stays_interrupted_while_same_second_new_start_reopens(self):
        """Without integer-second timestamp comparisons: even when settlement and the next rollout write
        fall inside the exact same integer second (and whether or not a web sync happened before
        settlement), late token_count stays interrupted while a genuine new task_started reopens."""
        from datetime import datetime, timezone

        second = 1800000000

        def _ts(fraction: float) -> str:
            return datetime.fromtimestamp(second + fraction, timezone.utc).isoformat()

        for synced_before in (False, True):
            for mode in ("late_token", "new_start"):
                with self.subTest(synced_before=synced_before, mode=mode):
                    topic = f"topic_same_sec_{int(synced_before)}_{mode}"
                    parent = f"p-same-sec-{int(synced_before)}-{mode}"
                    child = f"c-same-sec-{int(synced_before)}-{mode}"
                    inter, ctx, job = _make_interaction(self.state, "codex", topic)
                    job.session_id = parent
                    rollout = self.state / f"rollout-{child}.jsonl"
                    rows = [
                        {"type": "session_meta", "payload": {
                            "id": child, "parent_thread_id": parent, "thread_source": "subagent"}},
                        {"timestamp": _ts(0.10), "type": "event_msg",
                         "payload": {"type": "task_started", "turn_id": "old-turn"}},
                    ]
                    rollout.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
                    meta = core_subagents._read_session_meta(rollout)

                    def _running_event():
                        inter.structured_harness_event(
                            ctx, job, "agent_state",
                            {"id": child, "status": "running", "started_at": second, "turn_id": "event-turn"}, None,
                        )

                    with patch.object(core_subagents, "_scan_codex_subagents",
                                      return_value=({parent: [meta]}, {child: meta})):
                        _running_event()
                        if synced_before:
                            mid_cards, _ = core_subagents.sync_topic_subagents(self.state, topic, [parent])
                            self.assertEqual(mid_cards[0]["status"], "running")
                            _running_event()
                        with patch.object(core_subagents.time, "time", return_value=second + 0.30):
                            inter.structured_harness_event(ctx, job, "trace_finished", {}, None)
                        settled = core_subagents.list_persisted(self.state, topic)[0]
                        self.assertEqual(settled["status"], "interrupted")
                        self.assertEqual(settled["ended_at"], second)
                        self.assertCountEqual(settled["settled_rollout_turn_ids"], ["event-turn", "old-turn"])

                        with rollout.open("a", encoding="utf-8") as fh:
                            if mode == "late_token":
                                fh.write(json.dumps({
                                    "type": "event_msg", "payload": {"type": "task_started", "turn_id": "event-turn"},
                                }) + "\n")
                                fh.write(json.dumps({
                                    "timestamp": _ts(0.70), "type": "event_msg",
                                    "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 12}}},
                                }) + "\n")
                            else:
                                fh.write(json.dumps({
                                    "timestamp": _ts(0.70), "type": "event_msg",
                                    "payload": {"type": "task_started", "turn_id": "new-turn"},
                                }) + "\n")
                        core_subagents.invalidate_topic_cache(self.state, topic)
                        cards, _ = core_subagents.sync_topic_subagents(self.state, topic, [parent])
                        after = core_subagents.list_persisted(self.state, topic)[0]
                        if mode == "late_token":
                            self.assertEqual((cards[0]["status"], after["status"]), ("interrupted", "interrupted"))
                            self.assertEqual(after["tokens"]["input"], 12)
                        else:
                            self.assertEqual((cards[0]["status"], after["status"]), ("running", "running"))

    def test_second_settlement_cannot_reuse_first_turn_as_current(self):
        for notice in ("", "A", "B"):
            with self.subTest(notice=notice):
                child, parent, topic = "child-" + notice, "parent", "topic-" + notice
                rollout = self.state / f"rollout-{child}.jsonl"
                rows = [{"type": "session_meta", "payload": {
                    "id": child, "parent_thread_id": parent, "thread_source": "subagent"}}]
                rows.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "A"}})
                rollout.write_text("".join(json.dumps(row) + "\n" for row in rows))
                meta = core_subagents._read_session_meta(rollout)
                with patch.object(core_subagents, "_scan_codex_subagents", return_value=({parent: [meta]}, {child: meta})):
                    for turn_id in ("A", notice):
                        inter, ctx, job = _make_interaction(self.state, "codex", topic)
                        job.session_id = parent
                        data = {"id": child, "status": "running", "started_at": time.time()}
                        if turn_id:
                            data["turn_id"] = turn_id
                        inter.structured_harness_event(ctx, job, "agent_state", data, None)
                        core_subagents.sync_topic_subagents(self.state, topic, [parent])
                        inter.structured_harness_event(ctx, job, "trace_finished", {}, None)
                    with rollout.open("a") as log:
                        for tid in (["B", "C"] if notice == "B" else ["B"]):
                            log.write(json.dumps({"type": "event_msg", "payload": {
                                "type": "task_started", "turn_id": tid}}) + "\n")
                        log.write(json.dumps({"type": "event_msg", "payload": {
                            "type": "token_count", "info": {"total_token_usage": {"input_tokens": 12}}}}) + "\n")
                    core_subagents.invalidate_topic_cache(self.state, topic)
                    cards, _ = core_subagents.sync_topic_subagents(self.state, topic, [parent])
                    saved = core_subagents.list_persisted(self.state, topic)[0]
                    expected = "running" if notice == "B" else "interrupted"
                    self.assertEqual((cards[0]["status"], saved["status"], saved["tokens"]["input"]),
                                     (expected, expected, 12))

    def test_settlement_bypasses_stale_empty_rollout_index_and_never_guesses_from_cumulative_starts(self):
        """When the 6s rollout scan cache was warmed empty before a rollout with multiple prior
        task_started entries appeared, settlement forces a fresh scan, records the real snapshot,
        and leaves an unnumbered running notification interrupted even after a later log start."""
        from datetime import datetime, timezone

        for warm_empty_index in (False, True):
            with self.subTest(warm_empty_index=warm_empty_index), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                state = root / "state"
                topic, parent, child = "topic_stale_idx", "parent-stale-idx", "child-stale-idx"
                inter, ctx, job = _make_interaction(state, "codex", topic)
                job.session_id = parent
                day = root / ".codex" / "sessions" / datetime.now().strftime("%Y/%m/%d")
                day.mkdir(parents=True)
                rollout = day / "rollout-stale-idx.jsonl"
                second = int(time.time())
                now = second - 2.0

                def _row(at: float, event: str, **fields):
                    return {
                        "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                        "type": "event_msg",
                        "payload": {"type": event, **fields},
                    }

                cache = {"at": 0.0, "by_parent": {}, "by_id": {}, "dir_stamps": {}}
                with patch.object(Path, "home", return_value=root), \
                     patch.object(core_subagents, "_INDEX_CACHE", cache), \
                     patch.object(core_subagents.time, "time", side_effect=lambda: now):
                    if warm_empty_index:
                        self.assertEqual(core_subagents._scan_codex_subagents(), ({}, {}))
                    rows = [
                        {"type": "session_meta", "payload": {
                            "id": child, "parent_thread_id": parent, "thread_source": "subagent"}},
                        _row(second - 1.8, "task_started", turn_id="earlier-turn"),
                        _row(second - 1.2, "task_complete", turn_id="earlier-turn"),
                        _row(second + 0.10, "task_started", turn_id="settled-turn"),
                    ]
                    rollout.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
                    now = second + 0.10
                    inter.structured_harness_event(
                        ctx, job, "agent_state",
                        {"id": child, "status": "running", "started_at": second}, None,
                    )
                    now = second + 0.30
                    inter.structured_harness_event(ctx, job, "trace_finished", {}, None)
                    settled = core_subagents.list_persisted(state, topic)[0]
                    self.assertEqual(settled["status"], "interrupted")
                    self.assertEqual(settled.get("settled_rollout_turn_ids"), ["earlier-turn", "settled-turn"])

                    # Late token_count append must stay interrupted (never guessed from cumulative starts=2).
                    with rollout.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(_row(second + 0.70, "token_count",
                                                 info={"total_token_usage": {"input_tokens": 12}})) + "\n")
                    now = second + 7.0
                    core_subagents.invalidate_topic_cache(state, topic)
                    cards, _ = core_subagents.sync_topic_subagents(state, topic, [parent])
                    after = core_subagents.list_persisted(state, topic)[0]
                    self.assertEqual((cards[0]["status"], after["status"], after["tokens"]["input"]),
                                     ("interrupted", "interrupted", 12))

                    # Settlement captured the live rollout's settled-turn even though the running event
                    # omitted turn_id, so a genuine post-settlement task_started reopens back to running.
                    with rollout.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(_row(second + 7.2, "task_started", turn_id="fresh-turn")) + "\n")
                    core_subagents.invalidate_topic_cache(state, topic)
                    reopened, _ = core_subagents.sync_topic_subagents(state, topic, [parent])
                    after_reopen = core_subagents.list_persisted(state, topic)[0]
                    self.assertEqual((reopened[0]["status"], after_reopen["status"]), ("running", "running"))

    def test_same_second_and_pre_first_sync_unnumbered_running_reopen_on_genuine_new_start(self):
        """Regression for the four conservative limits left by minimal stop:
        1-2. Same-second new start after unnumbered running event (with/without pre-settle web sync) reopens.
        3-4. Post-settle rollout appearing for the first time with a genuine new start before/after first sync
             reopens to running while usage-only append stays interrupted."""
        from datetime import datetime, timezone

        second = 1800000000

        def _row(at: float, event: str, **fields):
            return {
                "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                "type": "event_msg",
                "payload": {"type": event, **fields},
            }

        # Part A: same-second reopen (synced=False/True)
        for synced in (False, True):
            with self.subTest(part="same_second", synced=synced), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                topic, parent, child = f"ss-{int(synced)}", f"p-ss-{int(synced)}", f"c-ss-{int(synced)}"
                inter, ctx, job = _make_interaction(state, "codex", topic)
                job.session_id = parent
                rollout = state / f"rollout-{child}.jsonl"
                rows = [
                    {"type": "session_meta", "payload": {
                        "id": child, "parent_thread_id": parent, "thread_source": "subagent"}},
                    _row(second + 0.10, "task_started", turn_id="old-turn"),
                ]
                rollout.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
                meta = core_subagents._read_session_meta(rollout)
                with patch.object(core_subagents, "_scan_codex_subagents", return_value=({parent: [meta]}, {child: meta})):
                    inter.structured_harness_event(ctx, job, "agent_state",
                                                   {"id": child, "status": "running", "started_at": second}, None)
                    if synced:
                        cards, _ = core_subagents.sync_topic_subagents(state, topic, [parent])
                        self.assertEqual(cards[0]["status"], "running")
                        inter.structured_harness_event(ctx, job, "agent_state",
                                                       {"id": child, "status": "running", "started_at": second}, None)
                    with patch.object(core_subagents.time, "time", return_value=second + 0.30):
                        inter.structured_harness_event(ctx, job, "trace_finished", {}, None)
                    with rollout.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(_row(second + 0.70, "task_started", turn_id="new-turn")) + "\n")
                    core_subagents.invalidate_topic_cache(state, topic)
                    cards, _ = core_subagents.sync_topic_subagents(state, topic, [parent])
                    after = core_subagents.list_persisted(state, topic)[0]
                    self.assertEqual((cards[0]["status"], after["status"]), ("running", "running"))

        # Part B: rollout missing at settlement, appearing before/after first sync
        for mode in ("usage_only", "start_before_first_sync", "start_after_first_sync"):
            with self.subTest(part="pre_first_sync", mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                state = root / "state"
                topic, parent, child = f"pfs-{mode}", f"p-{mode}", f"c-{mode}"
                inter, ctx, job = _make_interaction(state, "codex", topic)
                job.session_id = parent
                day = root / ".codex" / "sessions" / datetime.now().strftime("%Y/%m/%d")
                day.mkdir(parents=True)
                rollout = day / f"rollout-{child}.jsonl"
                now = second - 1.0

                def _append(*entries):
                    with rollout.open("a", encoding="utf-8") as fh:
                        for entry in entries:
                            fh.write(json.dumps(entry) + "\n")

                cache = {"at": 0.0, "by_parent": {}, "by_id": {}, "dir_stamps": {}}
                with patch.object(Path, "home", return_value=root), \
                     patch.object(core_subagents, "_INDEX_CACHE", cache), \
                     patch.object(core_subagents.time, "time", side_effect=lambda: now):
                    inter.structured_harness_event(ctx, job, "agent_state",
                                                   {"id": child, "status": "running", "started_at": second - 1}, None)
                    now = second + 0.30
                    inter.structured_harness_event(ctx, job, "trace_finished", {}, None)
                    self.assertEqual(core_subagents.list_persisted(state, topic)[0]["status"], "interrupted")
                    _append(
                        {"type": "session_meta", "payload": {
                            "id": child, "parent_thread_id": parent, "thread_source": "subagent"}},
                        _row(second - 1.0, "task_started", turn_id="old-turn"),
                        _row(second + 0.70, "token_count", info={"total_token_usage": {"input_tokens": 12}}),
                    )
                    if mode == "start_before_first_sync":
                        _append(_row(second + 1.50, "task_started", turn_id="new-turn"))
                    now = second + 7.0
                    cards, _ = core_subagents.sync_topic_subagents(state, topic, [parent])
                    if mode == "start_after_first_sync":
                        self.assertEqual(cards[0]["status"], "interrupted")
                        _append(_row(second + 7.50, "task_started", turn_id="new-turn"))
                        core_subagents.invalidate_topic_cache(state, topic)
                        cards, _ = core_subagents.sync_topic_subagents(state, topic, [parent])
                    after = core_subagents.list_persisted(state, topic)[0]
                    expected = "interrupted" if mode == "usage_only" else "running"
                    self.assertEqual((cards[0]["status"], after["status"]), (expected, expected))

    def test_codex_fact_ledger_all_arrival_orders_and_stop_truncations_converge(self):
        """Exhaustively verify order-independence (all permutations / interleavings) across V1 trigger tools,
        V1 resumeAgent, V2 subAgentActivity(interacted), and stop-truncation paths including R15."""
        from itertools import combinations, permutations
        from covey.backends.codex.turn import JobCancelled, on_item, read_turn

        clock = SimpleNamespace(block=lambda *a: None, unblock=lambda *a: None)

        def _setup_completed_child(state_dir, topic, parent, child):
            inter, ctx, job = _make_interaction(state_dir, "codex", topic)
            job.session_id = parent
            emit = lambda kind, data, rpc=None: inter.structured_harness_event(ctx, job, kind, data, rpc)
            adapter = CodexEventAdapter(emit, main_thread=parent)
            on_item(
                "item/completed",
                {"item": {"type": "collabAgentToolCall", "id": "spawn-0", "tool": "spawnAgent",
                          "status": "completed", "receiverThreadIds": [child],
                          "agentsStates": {child: {"status": "running"}}}},
                {"_received_at": 100}, adapter, clock, emit, None,
            )
            adapter.child("turn/completed", {"threadId": child, "turn": {"id": "run-0", "status": "completed"}}, 101)
            self.assertEqual(core_subagents.list_persisted(state_dir, topic)[0]["status"], "completed")
            return inter, ctx, job, emit, adapter

        def _stop_and_finish(job, parent, adapter, emit):
            job.cancel_event.set()
            rpc = SimpleNamespace(thread_id=parent, turn_id="main", request=lambda *a, **kw: None)
            req = SimpleNamespace(inputs=SimpleNamespace(cancel_event=job.cancel_event))
            with self.assertRaises(JobCancelled):
                read_turn(rpc, req, None, None, adapter, None, 0, emit, 0, None, "")
            emit("trace_finished", {})

        # 1. V1 sendInput & followupTask: ALL 24 permutations of 4 events x 3 outcomes converge identically.
        for tool in ("sendInput", "followupTask"):
            for outcome, expected in (("completed", "completed"), ("failed", "failed"), ("interrupted", "interrupted")):
                for perm in permutations(("p_start", "p_end", "c_start", "c_end")):
                    with tempfile.TemporaryDirectory() as tmp:
                        state = Path(tmp)
                        inter, ctx, job, emit, adapter = _setup_completed_child(state, "t", "p", "c")
                        for idx, ev in enumerate(perm):
                            at = 110 + idx
                            if ev == "p_start":
                                on_item("item/started", {"item": {
                                    "type": "collabAgentToolCall", "id": "call-1", "tool": tool,
                                    "status": "inProgress", "receiverThreadIds": ["c"], "agentsStates": {},
                                }}, {"_received_at": at}, adapter, clock, emit, None)
                            elif ev == "p_end":
                                on_item("item/completed", {"item": {
                                    "type": "collabAgentToolCall", "id": "call-1", "tool": tool,
                                    "status": "completed", "receiverThreadIds": ["c"],
                                    "agentsStates": {"c": {"status": "running"}},
                                }}, {"_received_at": at}, adapter, clock, emit, None)
                            elif ev == "c_start":
                                adapter.child("turn/started", {"threadId": "c", "turn": {"id": "run-1", "status": "inProgress"}}, at)
                            elif ev == "c_end":
                                adapter.child("turn/completed", {"threadId": "c", "turn": {"id": "run-1", "status": outcome}}, at)
                        adapter.clear_pending_resumes("turn_ended")
                        emit("trace_finished", {})
                        row = core_subagents.list_persisted(state, "t")[0]
                        self.assertEqual((row["status"], row["run_epoch"]), (expected, 1),
                                         f"tool={tool} outcome={outcome} perm={perm}")

        # 2. V1 resumeAgent: all 6 channel-preserving interleavings x 3 outcomes converge identically.
        for outcome, expected in (("completed", "completed"), ("failed", "failed"), ("interrupted", "interrupted")):
            for p_slots in combinations(range(4), 2):
                with tempfile.TemporaryDirectory() as tmp:
                    state = Path(tmp)
                    inter, ctx, job, emit, adapter = _setup_completed_child(state, "t", "p", "c")
                    p_evs = iter(("p_start", "p_end"))
                    c_evs = iter(("c_start", "c_end"))
                    for pos in range(4):
                        at = 120 + pos
                        ev = next(p_evs) if pos in p_slots else next(c_evs)
                        if ev == "p_start":
                            on_item("item/started", {"item": {
                                "type": "collabAgentToolCall", "id": "res-1", "tool": "resumeAgent",
                                "status": "inProgress", "receiverThreadIds": ["c"], "agentsStates": {},
                            }}, {"_received_at": at}, adapter, clock, emit, None)
                        elif ev == "p_end":
                            on_item("item/completed", {"item": {
                                "type": "collabAgentToolCall", "id": "res-1", "tool": "resumeAgent",
                                "status": "completed", "receiverThreadIds": ["c"],
                                "agentsStates": {"c": {"status": "running"}},
                            }}, {"_received_at": at}, adapter, clock, emit, None)
                        elif ev == "c_start":
                            adapter.child("turn/started", {"threadId": "c", "turn": {"id": "run-1", "status": "inProgress"}}, at)
                        elif ev == "c_end":
                            adapter.child("turn/completed", {"threadId": "c", "turn": {"id": "run-1", "status": outcome}}, at)
                    adapter.clear_pending_resumes("turn_ended")
                    emit("trace_finished", {})
                    row = core_subagents.list_persisted(state, "t")[0]
                    self.assertEqual((row["status"], row["run_epoch"]), (expected, 1),
                                     f"resumeAgent outcome={outcome} p_slots={p_slots}")

        # 3. V2 subAgentActivity(interacted): ALL 24 permutations x 3 outcomes converge identically without resume_id.
        for outcome, expected in (("completed", "completed"), ("failed", "failed"), ("interrupted", "interrupted")):
            for perm in permutations(("a_start", "a_end", "c_start", "c_end")):
                with tempfile.TemporaryDirectory() as tmp:
                    state = Path(tmp)
                    inter, ctx, job, emit, adapter = _setup_completed_child(state, "t", "p", "c")
                    emitted_resume_ids = []
                    orig_emit = adapter.emit

                    def _spy(kind, data, *args, **kwargs):
                        if kind == "agent_state" and data.get("resume_id"):
                            emitted_resume_ids.append(data["resume_id"])
                        return orig_emit(kind, data, *args, **kwargs)

                    adapter.emit = _spy
                    for idx, ev in enumerate(perm):
                        at = 130 + idx
                        if ev in ("a_start", "a_end"):
                            method = "item/started" if ev == "a_start" else "item/completed"
                            on_item(method, {"item": {
                                "type": "subAgentActivity", "kind": "interacted", "id": "act-1",
                                "agentThreadId": "c", "agentPath": "/root/worker",
                            }}, {"_received_at": at}, adapter, clock, emit, None)
                        elif ev == "c_start":
                            adapter.child("turn/started", {"threadId": "c", "turn": {"id": "run-1", "status": "inProgress"}}, at)
                        elif ev == "c_end":
                            adapter.child("turn/completed", {"threadId": "c", "turn": {"id": "run-1", "status": outcome}}, at)
                    adapter.clear_pending_resumes("turn_ended")
                    emit("trace_finished", {})
                    row = core_subagents.list_persisted(state, "t")[0]
                    self.assertEqual((row["status"], row["run_epoch"]), (expected, 1),
                                     f"interacted outcome={outcome} perm={perm}")
                    self.assertEqual(emitted_resume_ids, [])

        # 4. Stop-truncation paths (including R15 sendInput child-failed without parent receipt & V2 truncated).
        stop_cases = [
            # (tool_or_kind, event_set, expected_status)
            ("sendInput", ("p_start", "c_start", "c_fail"), "failed"),
            ("sendInput", ("p_start", "c_start", "c_done"), "completed"),
            ("sendInput", ("p_start", "c_start"), "interrupted"),
            ("sendInput", ("p_start",), "completed"),
            ("followupTask", ("p_start", "c_start", "c_fail"), "failed"),
            ("interacted", ("a_start", "c_start", "c_fail"), "failed"),
            ("interacted", ("c_start", "c_fail"), "failed"),
            ("interacted", ("a_start", "c_start"), "interrupted"),
            ("interacted", ("a_start", "a_end"), "completed"),
        ]
        for kind, evs, expected in stop_cases:
            for perm in permutations(evs):
                with tempfile.TemporaryDirectory() as tmp:
                    state = Path(tmp)
                    inter, ctx, job, emit, adapter = _setup_completed_child(state, "t", "p", "c")
                    for idx, ev in enumerate(perm):
                        at = 140 + idx
                        if ev == "p_start":
                            on_item("item/started", {"item": {
                                "type": "collabAgentToolCall", "id": "call-stop", "tool": kind,
                                "status": "inProgress", "receiverThreadIds": ["c"], "agentsStates": {},
                            }}, {"_received_at": at}, adapter, clock, emit, None)
                        elif ev in ("a_start", "a_end"):
                            method = "item/started" if ev == "a_start" else "item/completed"
                            on_item(method, {"item": {
                                "type": "subAgentActivity", "kind": "interacted", "id": "act-stop",
                                "agentThreadId": "c", "agentPath": "/root/worker",
                            }}, {"_received_at": at}, adapter, clock, emit, None)
                        elif ev == "c_start":
                            adapter.child("turn/started", {"threadId": "c", "turn": {"id": "run-stop", "status": "inProgress"}}, at)
                        elif ev == "c_fail":
                            adapter.child("turn/completed", {"threadId": "c", "turn": {"id": "run-stop", "status": "failed"}}, at)
                        elif ev == "c_done":
                            adapter.child("turn/completed", {"threadId": "c", "turn": {"id": "run-stop", "status": "completed"}}, at)
                    _stop_and_finish(job, "p", adapter, emit)
                    row = core_subagents.list_persisted(state, "t")[0]
                    self.assertEqual(row["status"], expected, f"stop kind={kind} perm={perm}")
                    self.assertFalse(adapter.pending_resumes)
                    self.assertFalse(adapter.unclaimed_child_turns)

    def test_codex_anti_cross_binding_under_concurrent_send_input_and_resume(self):
        """Strict single-candidate rule: two concurrent waiting requests never cross-bind a child turn;
        only once one explicitly fails does the sole surviving request bind it regardless of arrival order."""
        from covey.backends.codex.turn import on_item

        clock = SimpleNamespace(block=lambda *a: None, unblock=lambda *a: None)
        for tool in ("resumeAgent", "sendInput"):
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                inter, ctx, job = _make_interaction(state, "codex", "t")
                job.session_id = "p"
                emit = lambda kind, data, rpc=None: inter.structured_harness_event(ctx, job, kind, data, rpc)
                adapter = CodexEventAdapter(emit, main_thread="p")
                on_item("item/completed", {"item": {
                    "type": "collabAgentToolCall", "id": "spawn", "tool": "spawnAgent",
                    "status": "completed", "receiverThreadIds": ["c"], "agentsStates": {"c": {"status": "running"}},
                }}, {"_received_at": 100}, adapter, clock, emit, None)
                adapter.child("turn/completed", {"threadId": "c", "turn": {"id": "run-0", "status": "completed"}}, 101)

                # Start two concurrent requests; confirm A while B is still waiting.
                on_item("item/started", {"item": {
                    "type": "collabAgentToolCall", "id": "req-a", "tool": tool,
                    "status": "inProgress", "receiverThreadIds": ["c"], "agentsStates": {},
                }}, {"_received_at": 105}, adapter, clock, emit, None)
                on_item("item/started", {"item": {
                    "type": "collabAgentToolCall", "id": "req-b", "tool": tool,
                    "status": "inProgress", "receiverThreadIds": ["c"], "agentsStates": {},
                }}, {"_received_at": 106}, adapter, clock, emit, None)
                on_item("item/completed", {"item": {
                    "type": "collabAgentToolCall", "id": "req-a", "tool": tool,
                    "status": "completed", "receiverThreadIds": ["c"], "agentsStates": {"c": {"status": "running"}},
                }}, {"_received_at": 107}, adapter, clock, emit, None)
                # Child turn-b arrives and fails while req-b is still waiting: must NOT close req-a!
                adapter.child("turn/started", {"threadId": "c", "turn": {"id": "turn-b", "status": "inProgress"}}, 108)
                adapter.child("turn/completed", {"threadId": "c", "turn": {"id": "turn-b", "status": "failed"}}, 109)
                row = core_subagents.list_persisted(state, "t")[0]
                self.assertEqual((row["status"], row["run_epoch"]), ("running", 1))
                self.assertNotIn("turn-b", row.get("_turn_epochs", {}))

    def test_codex_resume_whitelist_rejects_stale_replay_past_32_resumes(self):
        """Whitelist gating rejects an unannounced resume-1 completion replay even after 33 resumes,
        both within the same parent turn and across a new parent turn."""
        from covey.backends.codex.turn import on_item

        clock = SimpleNamespace(block=lambda *a: None, unblock=lambda *a: None)
        for cross_parent in (False, True):
            with self.subTest(cross_parent=cross_parent), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                inter, ctx, job = _make_interaction(state, "codex", "t")
                job.session_id = "p1"
                emit = lambda kind, data, rpc=None: inter.structured_harness_event(ctx, job, kind, data, rpc)
                adapter = CodexEventAdapter(emit, main_thread="p1")
                on_item("item/completed", {"item": {
                    "type": "collabAgentToolCall", "id": "spawn", "tool": "spawnAgent",
                    "status": "completed", "receiverThreadIds": ["c"], "agentsStates": {"c": {"status": "running"}},
                }}, {"_received_at": 100}, adapter, clock, emit, None)
                adapter.child("turn/completed", {"threadId": "c", "turn": {"id": "run-0", "status": "completed"}}, 101)
                for n in range(1, 34):
                    at = 110 + 10 * n
                    on_item("item/started", {"item": {
                        "type": "collabAgentToolCall", "id": f"resume-{n}", "tool": "resumeAgent",
                        "status": "inProgress", "receiverThreadIds": ["c"], "agentsStates": {},
                    }}, {"_received_at": at}, adapter, clock, emit, None)
                    on_item("item/completed", {"item": {
                        "type": "collabAgentToolCall", "id": f"resume-{n}", "tool": "resumeAgent",
                        "status": "completed", "receiverThreadIds": ["c"], "agentsStates": {"c": {"status": "running"}},
                    }}, {"_received_at": at + 1}, adapter, clock, emit, None)
                    adapter.child("turn/started", {"threadId": "c", "turn": {"id": f"run-{n}", "status": "inProgress"}}, at + 2)
                    adapter.child("turn/completed", {"threadId": "c", "turn": {"id": f"run-{n}", "status": "completed"}}, at + 3)
                if cross_parent:
                    adapter.clear_pending_resumes("turn_ended")
                    inter, ctx, job = _make_interaction(state, "codex", "t")
                    job.session_id = "p2"
                    emit = lambda kind, data, rpc=None: inter.structured_harness_event(ctx, job, kind, data, rpc)
                    adapter = CodexEventAdapter(emit, main_thread="p2")
                on_item("item/completed", {"item": {
                    "type": "collabAgentToolCall", "id": "resume-1", "tool": "resumeAgent",
                    "status": "completed", "receiverThreadIds": ["c"], "agentsStates": {"c": {"status": "running"}},
                }}, {"_received_at": 600}, adapter, clock, emit, None)
                row = core_subagents.list_persisted(state, "t")[0]
                self.assertEqual((row["status"], row["run_epoch"]), ("completed", 33))

    def test_lagging_completed_rollout_never_overwrites_newer_terminal_turn_regardless_of_sync_order(self):
        """Regression for rollout-vs-live terminal ordering: turn-A completes, sendInput starts turn-B
        which fails with its turn.id. Regardless of whether turn-A's completed rollout syncs before B,
        mid-B, only after parent trace_finished, or re-syncs with late token_count, both the web cards
        and persisted record converge to ('failed', epoch=1) without leaking turn-A's old conclusion."""
        from datetime import datetime, timezone
        from covey.backends.codex.turn import on_item

        def _row(at: float, kind: str, **payload):
            return {
                "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                "type": "event_msg",
                "payload": {"type": kind, **payload},
            }

        for sync_stage in ("before_b", "mid_b", "after_settle", "before_and_after_with_late_usage"):
            for include_a_turn_id in (True, False):
                with self.subTest(sync_stage=sync_stage, include_a_turn_id=include_a_turn_id), tempfile.TemporaryDirectory() as tmp:
                    state = Path(tmp)
                    topic, parent, child = "t-term-order", "p-term-order", "c-term-order"
                    inter, ctx, job = _make_interaction(state, "codex", topic)
                    job.session_id = parent
                    emit = lambda kind, data, rpc=None: inter.structured_harness_event(ctx, job, kind, data, rpc)
                    adapter = CodexEventAdapter(emit, main_thread=parent)
                    clock = SimpleNamespace(block=lambda *a: None, unblock=lambda *a: None)

                    def _parent_call(method, cid, tool, status, at, child_status=None):
                        states = {child: {"status": child_status}} if child_status else (
                            {child: {"status": "running"}} if status == "completed" else {}
                        )
                        on_item(method, {"item": {
                            "type": "collabAgentToolCall", "id": cid, "tool": tool,
                            "status": status, "receiverThreadIds": [child], "agentsStates": states,
                        }}, {"_received_at": at}, adapter, clock, emit, None)

                    def _sync():
                        core_subagents.invalidate_topic_cache(state, topic)
                        cards, _ = core_subagents.sync_topic_subagents(state, topic, [parent])
                        persisted = core_subagents.list_persisted(state, topic)[0]
                        self.assertEqual(cards[0]["status"], persisted["status"])
                        return cards[0], persisted

                    _parent_call("item/completed", "spawn", "spawnAgent", "completed", 100)
                    if include_a_turn_id:
                        adapter.child("turn/completed", {"threadId": child, "turn": {"id": "turn-A", "status": "completed"}}, 102)
                    else:
                        _parent_call("item/completed", "wait-a", "waitAgent", "completed", 102, child_status="completed")

                    rollout = state / f"rollout-{child}.jsonl"
                    rows = [
                        {"type": "session_meta", "payload": {
                            "id": child, "parent_thread_id": parent, "thread_source": "subagent"}},
                        _row(101, "task_started", turn_id="turn-A"),
                        _row(102, "task_complete", turn_id="turn-A", last_agent_message="A的旧结论"),
                    ]
                    rollout.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
                    meta = core_subagents._read_session_meta(rollout)
                    index = ({parent: [meta]}, {child: meta})

                    with patch.object(core_subagents, "_scan_codex_subagents", return_value=index):
                        if sync_stage in ("before_b", "before_and_after_with_late_usage"):
                            card_a, rec_a = _sync()
                            self.assertEqual((card_a["status"], rec_a["conclusion"]), ("completed", "A的旧结论"))

                        _parent_call("item/started", "send", "sendInput", "inProgress", 110)
                        _parent_call("item/completed", "send", "sendInput", "completed", 111)
                        if sync_stage == "mid_b":
                            card_mid, rec_mid = _sync()
                            self.assertEqual((card_mid["status"], rec_mid["run_epoch"]), ("running", 1))

                        adapter.child("turn/started", {"threadId": child, "turn": {"id": "turn-B", "status": "inProgress"}}, 112)
                        adapter.child("turn/completed", {"threadId": child, "turn": {"id": "turn-B", "status": "failed"}}, 113)
                        adapter.clear_pending_resumes("turn_ended")
                        emit("trace_finished", {})

                        if sync_stage == "before_and_after_with_late_usage":
                            with rollout.open("a", encoding="utf-8") as fh:
                                fh.write(json.dumps(_row(114, "token_count", info={
                                    "total_token_usage": {"input_tokens": 42, "output_tokens": 7, "total_tokens": 49},
                                })) + "\n")

                        if sync_stage in ("after_settle", "before_and_after_with_late_usage", "mid_b"):
                            card_end, rec_end = _sync()
                            self.assertEqual((card_end["status"], rec_end["status"], rec_end["run_epoch"]), ("failed", "failed", 1))
                            self.assertEqual(rec_end["conclusion"], "")
                        else:
                            rec_end = core_subagents.list_persisted(state, topic)[0]
                            self.assertEqual((rec_end["status"], rec_end["run_epoch"], rec_end["conclusion"]), ("failed", 1, ""))

    def test_rollout_only_subagent_advances_on_proven_next_turn_regardless_of_sync_timing(self):
        """Regression for rollout-only multi-turn progression (rollout_only_next_turn_review):
        turn-A finishes normally in rollout, then turn-B with a distinct turn_id starts and aborts
        (or completes). Syncing at each step must advance completed -> running -> interrupted
        (matching first-sync-after-both), while lagging A-only snapshots still cannot overwrite B."""
        from datetime import datetime, timezone

        def _event(at: float, kind: str, turn_id: str):
            return {
                "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                "type": "event_msg",
                "payload": {"type": kind, "turn_id": turn_id},
            }

        for mode in ("sync_each_step", "sync_after_a_and_b_end", "first_sync_after_both"):
            for b_end_kind, expected_end in (("turn_aborted", "interrupted"), ("task_complete", "completed")):
                with self.subTest(mode=mode, b_end_kind=b_end_kind), tempfile.TemporaryDirectory() as tmp:
                    state = Path(tmp)
                    topic, parent, child = "t-ro-next", "p-ro-next", "c-ro-next"
                    rollout = state / "rollout-child.jsonl"

                    def _append(*rows):
                        with rollout.open("a", encoding="utf-8") as fh:
                            for r in rows:
                                fh.write(json.dumps(r) + "\n")

                    def _sync():
                        core_subagents.invalidate_topic_cache(state, topic)
                        cards, _ = core_subagents.sync_topic_subagents(state, topic, [parent])
                        saved = core_subagents.list_persisted(state, topic)[0]
                        self.assertEqual(cards[0]["status"], saved["status"])
                        return saved["status"], saved["run_epoch"]

                    _append(
                        {"type": "session_meta", "payload": {
                            "id": child, "parent_thread_id": parent, "thread_source": "subagent"}},
                        _event(100, "task_started", "A"),
                        _event(101, "task_complete", "A"),
                    )
                    meta = core_subagents._read_session_meta(rollout)
                    with patch.object(core_subagents, "_scan_codex_subagents", return_value=({parent: [meta]}, {child: meta})):
                        if mode in ("sync_each_step", "sync_after_a_and_b_end"):
                            self.assertEqual(_sync(), ("completed", 0))
                        _append(_event(110, "task_started", "B"))
                        if mode == "sync_each_step":
                            self.assertEqual(_sync(), ("running", 1))
                        _append(_event(111, b_end_kind, "B"))
                        end_status, end_epoch = _sync()
                        self.assertEqual(end_status, expected_end)
                        if mode in ("sync_each_step", "sync_after_a_and_b_end"):
                            self.assertEqual(end_epoch, 1)

    def test_rollout_cross_turn_poll_advances_without_intermediate_a_terminal_sync(self):
        """Regression for cross-turn polling (rollout_cross_turn_poll_review):
        first sync sees turn-A running; rollout then records A terminal, B task_started, and B
        terminal (completed or interrupted) without an intermediate poll on A's terminal state.
        Sync must advance to turn-B and converge to B's terminal state, while closing A against
        late A-terminal events."""
        from datetime import datetime, timezone

        def _event(at: float, kind: str, turn_id: str):
            return {
                "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                "type": "event_msg",
                "payload": {"type": kind, "turn_id": turn_id},
            }

        for mode in ("poll_a_end", "skip_a_end_poll", "skip_a_end_and_b_start_poll"):
            for b_end_kind, expected_end in (("turn_aborted", "interrupted"), ("task_complete", "completed")):
                with self.subTest(mode=mode, b_end_kind=b_end_kind), tempfile.TemporaryDirectory() as tmp:
                    state = Path(tmp)
                    topic, parent, child = "t-ro-cross", "p-ro-cross", "c-ro-cross"
                    rollout = state / "rollout-child.jsonl"

                    def _append(*rows):
                        with rollout.open("a", encoding="utf-8") as fh:
                            for r in rows:
                                fh.write(json.dumps(r) + "\n")

                    def _sync():
                        core_subagents.invalidate_topic_cache(state, topic)
                        cards, _ = core_subagents.sync_topic_subagents(state, topic, [parent])
                        saved = core_subagents.list_persisted(state, topic)[0]
                        self.assertEqual(cards[0]["status"], saved["status"])
                        return saved["status"], saved["run_epoch"], saved.get("active_turn_id")

                    _append(
                        {"type": "session_meta", "payload": {
                            "id": child, "parent_thread_id": parent, "thread_source": "subagent"}},
                        _event(100, "task_started", "A"),
                    )
                    meta = core_subagents._read_session_meta(rollout)
                    with patch.object(core_subagents, "_scan_codex_subagents", return_value=({parent: [meta]}, {child: meta})):
                        self.assertEqual(_sync(), ("running", 0, "A"))
                        _append(_event(101, "task_complete", "A"))
                        if mode == "poll_a_end":
                            self.assertEqual(_sync(), ("completed", 0, None))
                        _append(_event(110, "task_started", "B"))
                        if mode in ("poll_a_end", "skip_a_end_poll"):
                            self.assertEqual(_sync(), ("running", 1, "B"))
                            # A late live terminal event for A must not overwrite running turn B.
                            _, late_ok = core_subagents.apply_event(
                                state,
                                topic_id=topic,
                                parent_thread_id=parent,
                                agent_id=child,
                                data={"status": "completed", "turn_id": "A"},
                                harness="codex",
                            )
                            self.assertFalse(late_ok)
                        _append(_event(111, b_end_kind, "B"))
                        self.assertEqual(_sync(), (expected_end, 1, None))

        # Guard: if turn A has NOT ended in the rollout, a stray turn_context with another turn_id
        # must NOT advance epoch or replace active_turn_id="A"; once A actually ends and B starts,
        # syncing must still advance to B even though B's turn_id was already seen in turn_context.
        with self.subTest(mode="unended_a_guard_then_real_b"), tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            topic, parent, child = "t-ro-guard", "p-ro-guard", "c-ro-guard"
            rollout = state / "rollout-child.jsonl"
            with rollout.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "session_meta", "payload": {
                    "id": child, "parent_thread_id": parent, "thread_source": "subagent"}}) + "\n")
                fh.write(json.dumps(_event(100, "task_started", "A")) + "\n")
            meta = core_subagents._read_session_meta(rollout)
            with patch.object(core_subagents, "_scan_codex_subagents", return_value=({parent: [meta]}, {child: meta})):
                core_subagents.sync_topic_subagents(state, topic, [parent])
                with rollout.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"type": "turn_context", "payload": {"turn_id": "B"}}) + "\n")
                core_subagents.invalidate_topic_cache(state, topic)
                core_subagents.sync_topic_subagents(state, topic, [parent])
                saved = core_subagents.list_persisted(state, topic)[0]
                self.assertEqual((saved["status"], saved["run_epoch"], saved.get("active_turn_id")), ("running", 0, "A"))
                with rollout.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(_event(101, "task_complete", "A")) + "\n")
                    fh.write(json.dumps(_event(110, "task_started", "B")) + "\n")
                    fh.write(json.dumps(_event(111, "turn_aborted", "B")) + "\n")
                core_subagents.invalidate_topic_cache(state, topic)
                core_subagents.sync_topic_subagents(state, topic, [parent])
                saved = core_subagents.list_persisted(state, topic)[0]
                self.assertEqual((saved["status"], saved["run_epoch"], saved.get("active_turn_id")), ("interrupted", 1, None))


class ChildLifecycleReplay(unittest.TestCase):
    """Sanitized event sequences, no live CLI or online topic files."""

    root = "11111111-1111-4111-8111-111111111111"
    alias = "22222222-2222-4222-8222-222222222222"
    child = "33333333-3333-4333-8333-333333333333"
    other = "44444444-4444-4444-8444-444444444444"
    topic = "replay"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.addCleanup(core_subagents.invalidate_topic_cache, self.state)
        self.db_dir = self.state / CONVERSATIONS
        self.db_dir.mkdir(parents=True)
        self.make_db(self.root)
        self.bind("agy")
        self.adapter = AntigravityEventAdapter(self.emit)
        self.adapter.home = self.state
        self.adapter.conversation = self.root

    def bind(self, harness):
        self.inter, self.ctx, self.job = _make_interaction(self.state, harness, self.topic)
        self.job.session_id = self.root

    def emit(self, kind, data):
        return self.inter.structured_harness_event(self.ctx, self.job, kind, data, None)

    def make_db(self, sid):
        db = sqlite3.connect(self.db_dir / (sid + ".db"))
        db.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, step_payload BLOB)")
        db.execute("CREATE TABLE trajectory_meta (trajectory_id TEXT, cascade_id TEXT)")
        db.execute("INSERT INTO trajectory_meta VALUES (?,?)", (self.alias, sid))
        db.commit()
        db.close()

    def row(self, sid, index, kind, payload):
        db = sqlite3.connect(self.db_dir / (sid + ".db"))
        db.execute("INSERT INTO steps VALUES (?,?,?)", (index, kind, payload.encode()))
        db.commit()
        db.close()

    def step(self, index, kind, **values):
        self.adapter.accept(dict(event="step_update", step_update=dict(
            step_type=kind, step_index=index, state="DONE", **values)), time.time())

    def launch(self, *children):
        self.step(1, "subagent", tool_name="invoke_subagent",
                  subagent_info={"subagents": [{"conversation_id": s} for s in children]})

    def message(self, index, sid, text, *, emit=True):
        self.row(self.root, index, 101, f"[Message] sender={sid} priority=HIGH content={text}")
        if emit:
            self.step(index, "system_message")

    def result(self, status="SUCCESS"):
        self.adapter.accept({"event": "result", "result": {"status": status}}, time.time())

    def check(self, sid, status, reason):
        records = core_subagents.list_persisted(self.state, self.topic)
        cards, _ = core_subagents.sync_topic_subagents(self.state, self.topic, [])
        agent = self.job.tool_trace.agents[sid]
        self.assertEqual({"errored": "failed", "shutdown": "completed"}.get(agent["status"], agent["status"]), status)
        self.assertEqual(agent.get("end_reason"), reason)
        for rows in (records, cards):
            item = next(r for r in rows if r["thread_id"] == sid)
            self.assertEqual((item["status"], item.get("end_reason")), (status, reason))
            self.assertEqual(item.get("run_epoch"), agent.get("run_epoch"))
            self.assertEqual(item.get("returned_at"), agent.get("returned_at"))
        return agent

    def test_12624_command_receipts_and_aliases_are_not_children(self):
        from unittest.mock import Mock
        from covey.backends.agy.bridge import StreamRows
        rows = StreamRows(Mock(), self.adapter, self.root)
        rows.on_line(json.dumps({"event": "init", "conversation_id": self.root}))
        for i in range(7):
            self.message(10 + i, (self.root, self.alias, self.other)[i % 3],
                         f'Task id "job-{i}" finished with result: private-output')
        self.message(20, self.alias, "root echo")
        self.message(21, self.other, "unknown")
        self.assertEqual(self.job.agents, {})
        self.assertEqual(core_subagents.list_persisted(self.state), [])
        commands = [s for s in self.job.tool_trace.steps if s.startswith("background-")]
        self.assertEqual(len(commands), 7)
        self.assertNotIn("private-output", str(self.job.tool_trace.snapshot()))

    def test_12624_legacy_index_excludes_self_without_rewriting(self):
        folder = self.state / "subagents"
        folder.mkdir(exist_ok=True)
        for i in range(725 + 355):
            sid = f"sample-{i}"
            (folder / (sid + ".json")).write_text(json.dumps(dict(
                thread_id=sid, parent_thread_id=sid if i < 725 else self.root, topic_id=self.topic,
                status="running" if i < 725 else "completed", source="event", harness="agy")))
        self.assertEqual(len(core_subagents.list_persisted(self.state)), 355)
        self.assertNotIn(self.topic, core_subagents.active_topic_ids(self.state))
        self.assertNotIn("sample-0`", core_subagents.prompt_block(self.state, self.topic))
        self.assertEqual(len(list(folder.glob("sample-*.json"))), 1080)

    def test_out_of_order_dispatch_native_link_and_grandchild(self):
        self.message(4, self.child, "early")
        self.assertEqual(self.job.agents, {})
        self.launch(self.child)
        self.check(self.child, "completed", "child_reply")
        self.make_db(self.other)
        self.row(self.other, 0, 101, f'[Message] sender={self.root} content={{"Prompt":"read","TypeName":"research"}}')
        self.message(5, self.other, "native reply")
        self.check(self.other, "completed", "child_reply")
        self.launch("worker")
        self.adapter.accept_subagent(dict(conversation_id="worker", step_type="subagent", step_index=3,
                                            state="DONE", subagent_info={"subagents": [{"id": "grand"}]}), time.time())
        self.assertEqual(self.job.agents["grand"]["parent_id"], "worker")
        for i in range(50):
            self.adapter.accept_subagent(dict(conversation_id=f"unknown-{i}", step_type="tool"), 1)
        self.assertLessEqual(len(self.adapter.pending_subagent_steps), 32)
        self.adapter.accept_subagent(dict(conversation_id="later", step_type="tool"), 62)
        self.assertEqual(set(self.adapter.pending_subagent_steps), {"later"})

    def test_8864_late_return_and_10645_rate_limit(self):
        self.launch(self.child)
        self.step(2, "subagent", subagent_info={"subagents": [{"id": self.other}]})
        self.make_db(self.other)
        self.row(self.other, 1, 17, "ResourceExhausted HTTP 429")
        self.result()
        self.check(self.other, "failed", "rate_limited")
        first = self.check(self.child, "interrupted", "parent_finished")
        self.message(6, self.child, "late answer")
        late = self.check(self.child, "interrupted", "parent_finished")
        self.assertEqual(first["ended_at"], late["ended_at"])
        self.assertTrue(late["returned_at"])
        self.assertEqual(late["summary"], "late answer")
        self.assertIn("已收到回传", core_subagents.prompt_block(self.state, self.topic))
        self.assertEqual(self.job.tool_trace.steps["agent-" + self.other]["status"], "failed")

    def link_child(self):
        self.make_db(self.child)
        self.row(self.child, 0, 101, f'[Message] sender={self.root} content={{"Prompt":"read","TypeName":"research"}}')

    def late_return_next_turn(self, *, cut):
        self.link_child()
        self.launch(self.child)
        self.result()
        first = self.check(self.child, "interrupted", "parent_finished")
        self.assertIn(self.child, core_subagents.prompt_block(self.state, self.topic))
        before, = core_subagents.list_persisted(self.state, self.topic)
        self.assertTrue(before["reported_to_parent_at"])

        # After result the old stream is closed. Only the native databases and the record survive.
        self.bind("agy")
        self.adapter = AntigravityEventAdapter(self.emit)
        self.adapter.home, self.adapter.conversation = self.state, self.root
        if cut:
            self.adapter.stopped(time.time())
        answer = "late answer in reports/child.md"
        with patch("time.time", return_value=first["ended_at"] + 60):
            self.message(6, self.child, answer)
        after, = core_subagents.list_persisted(self.state, self.topic)
        self.assertTrue(after.get("returned_at"))
        late = self.check(self.child, "interrupted", "parent_finished")
        cards, turns = core_subagents.sync_topic_subagents(self.state, self.topic, [])
        for item in (late, self.job.agents[self.child], after, cards[0]):
            self.assertEqual((item["run_epoch"], item["ended_at"]), (0, before["ended_at"]))
        self.assertEqual(after["started_at"], before["started_at"])
        self.assertEqual(after["conclusion"], answer)
        self.assertEqual(after["artifacts"], ["reports/child.md"])
        self.assertEqual(turns[self.child][-1]["body"], answer)
        self.assertEqual(after["reported_to_parent_at"], 0)
        self.assertIn("已收到回传", core_subagents.prompt_block(self.state, self.topic))
        self.message(7, self.child, "duplicate")
        self.assertEqual(core_subagents.prompt_block(self.state, self.topic), "")

    def test_agy_late_return_next_turn(self):
        self.late_return_next_turn(cut=False)

    def test_agy_late_return_after_next_turn_cut(self):
        self.late_return_next_turn(cut=True)

    def test_agy_linked_reply_without_invoke_emits_only_completion(self):
        self.link_child()
        with patch.object(self.adapter, "emit", wraps=self.emit) as emit:
            self.message(6, self.child, "native reply")
        states = [data for (kind, data), _ in emit.call_args_list if kind == "agent_state"]
        self.assertEqual([data["status"] for data in states], ["completed"])
        self.assertNotIn("run_epoch", states[0])
        self.check(self.child, "completed", "child_reply")

    def test_agy_linked_progress_hands_off_without_claiming_new_epoch(self):
        self.link_child()
        self.adapter.stopped(time.time())
        with patch("threading.Timer") as timer:
            control = self.control()
            self.message(6, self.child, '{"Message":"partial","Status":"running"}')
            self.assertEqual(self.job.agents[self.child]["status"], "running")
            self.assertEqual(self.job.agents[self.child]["run_epoch"], 0)
            control.steer("next", "event")
            timer.call_args.args[1]()
            self.result("ERROR")
            self.assertIn(self.child, control.take()[0])

    def test_agy_parent_delivery_precedes_child_shutdown_error(self):
        self.launch(self.child, self.other)
        for sid in (self.child, self.other):
            self.make_db(sid)
            self.row(sid, 9, 17, "SIGINT")
        self.message(5, self.child, '{"Message":"delivered","Status":"completed"}', emit=False)
        self.message(6, self.other, '{"Message":"partial","Status":"running"}', emit=False)
        self.result()
        agent = self.check(self.child, "completed", "child_reply")
        self.assertEqual(agent["summary"], "delivered")
        self.assertTrue(agent["returned_at"])
        self.assertEqual(self.check(self.other, "failed", "native_error")["status"], "errored")

    def test_agy_plain_text_preserves_json_examples(self):
        from covey.backends.agy.bridge import subagent_message_info
        self.launch(self.child, self.other)
        for i, (sid, status) in enumerate(((self.child, "error"), (self.other, "running")), 5):
            with self.subTest(status=status):
                text = 'Reviewed log: ' + json.dumps({"message": "example", "status": status})
                self.message(i, sid, text)
                info = subagent_message_info(self.state, self.root, i)
                self.assertEqual((info["message"], info.get("status")), (text, ""))
                self.assertEqual(self.check(sid, "completed", "child_reply")["summary"], text)

    def test_parent_failure_reconciles_unstreamed_delivery_only(self):
        self.launch(self.child, self.other)
        self.message(5, self.child, "already delivered", emit=False)
        self.result("ERROR")
        self.check(self.child, "completed", "child_reply")
        self.check(self.other, "interrupted", "parent_failed")

    def control(self, enabled=True, seconds="30"):
        import os
        from unittest.mock import Mock
        from covey.backends.agy.bridge import AgyControl
        with patch.dict(os.environ, {"COVEY_AGY_STEER_WAIT": "1" if enabled else "0",
                                     "COVEY_AGY_STEER_WAIT_SECONDS": seconds}):
            control = AgyControl(self.emit)
        self.adapter.control = control
        control.adapter = self.adapter
        control.process = Mock()
        control.process.poll.return_value = None
        control.ready = True
        control.interrupt = Mock()
        return control

    def test_11770_wait_first_deadline_last_child_and_explicit_stop(self):
        with patch("threading.Timer") as timer:
            control = self.control(seconds="invalid")
            self.launch(self.child, self.other)
            control.steer("one", "first")
            control.steer("two", "second")
            control.interrupt.assert_not_called()
            self.assertEqual(timer.call_count, 1)
            self.assertEqual(timer.call_args.args[0], 30)
            self.message(4, self.child, "done")
            control.interrupt.assert_not_called()
            self.message(5, self.other, "done too")
            control.interrupt.assert_called_once()
            timer.call_args.args[1]()
            control.interrupt.assert_called_once()
            self.assertEqual(control.take()[1], ["first", "second"])
            self.assertEqual(control.take()[1], [])
            self.launch("last")
            control.started(control.process)
            control.ready = True
            control.steer("cancel me", "third")
            with patch("covey.backends.agy.bridge.stop_group") as stop:
                control.close()
                stop.assert_called_once()
            timer.call_args.args[1]()
            control.interrupt.assert_called_once()

    def test_11770_timeout_rechecks_database_and_hands_off_only_missing(self):
        with patch("threading.Timer") as timer:
            control = self.control(seconds="7")
            self.launch(self.child, self.other)
            control.steer("urgent", "event")
            control.interrupt.assert_not_called()
            self.message(5, self.child, "native reply", emit=False)
            self.assertEqual(timer.call_args.args[0], 7)
            timer.call_args.args[1]()
            timer.call_args.args[1]()
            control.interrupt.assert_called_once()
            self.result("ERROR")
            self.check(self.child, "completed", "child_reply")
            self.check(self.other, "interrupted", "steer_cut")
            words, events = control.take()
            self.assertIn(self.other, words)
            self.assertNotIn(self.child, words)
            self.assertEqual(events, ["event"])
            self.assertEqual(control.take(), ("", []))

    def test_11770_disabled_and_no_children_keep_original_steering(self):
        with patch("threading.Timer") as timer:
            control = self.control(False)
            self.launch(self.child)
            control.steer("one", "event")
            control.interrupt.assert_called_once_with(cut=True)
            self.result("ERROR")
            self.check(self.child, "interrupted", "steer_cut")
            self.assertNotIn(self.child, control.take()[0])
            control = self.control()
            control.steer("two", "event2")
            control.interrupt.assert_called_once_with(cut=True)
            timer.assert_not_called()

    def test_6474_explicit_close_then_old_tick_and_claude_background_failure(self):
        self.bind("codex")
        self.emit("agent_state", dict(id="worker", status="running", started_at=1, run_epoch=0, turn_id="old"))
        self.emit("agent_state", dict(id="worker", status="shutdown", started_at=1, ended_at=2,
                                      run_epoch=0, explicit_close=True))
        self.emit("agent_state", dict(id="worker", status="running", started_at=1, run_epoch=0, turn_id="old"))
        self.check("worker", "completed", "close_agent")
        self.bind("claude")
        adapter = ClaudeEventAdapter(self.emit)
        adapter.accept({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "bg", "name": "Agent", "input": {"description": "read"}}]}})
        adapter.accept({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "bg", "content": "launched"}]},
            "tool_use_result": {"status": "async_launched", "isAsync": True, "agentId": "child"}})
        self.assertEqual(self.job.agents["bg"]["status"], "running")
        adapter.accept({"type": "system", "subtype": "task_notification", "tool_use_id": "bg",
                        "task_id": "task", "status": "failed"})
        self.check("bg", "failed", "native_errored")
        self.assertEqual(self.job.tool_trace.steps["agent-bg"]["status"], "failed")

    def test_missing_background_notification_cannot_be_success(self):
        self.bind("claude")
        self.emit("agent_state", dict(id="bg", status="running", background=True, started_at=1))
        self.emit("trace_finished", {})
        self.check("bg", "interrupted", "turn_finished")

    def test_12624_read_old_trace_does_not_mutate_journal_or_count_root(self):
        from covey.core import trace_store
        from covey.core.trace import turn_usage

        record = dict(key="replay", harness_id="agy", session_id=self.root)
        snapshot = {"agents": {self.root: {}, self.child: {}}, "children": {self.root: {}, self.child: {}},
                    "steps": {"agent-" + self.root: {"status": "done"}, "agent-" + self.child: {"status": "running"}},
                    "total": 2, "subtask_usage": {"count": 0, "unreported": 2}}
        trace_store.save_trace(self.state, record["key"], snapshot)
        for _ in range(2):
            loaded = trace_store.load_trace(self.state, record)
            self.assertEqual(turn_usage(loaded)["subtasks"], 1)
            self.assertEqual(set(loaded["agents"]), {self.child})
            self.assertEqual(loaded["total"], 1)
        raw = trace_store.load_trace(self.state, {"key": "replay"})
        self.assertEqual(len(raw["agents"]), 2)
        self.assertEqual(raw["subtask_usage"]["unreported"], 2)

    def test_11770_supplement_during_dispatch_uses_remaining_budget(self):
        with patch("threading.Timer") as timer, patch("time.monotonic", return_value=100) as clock:
            control = self.control()
            control.step_started("invoke")
            control.steer("first", "ev1")
            clock.return_value = 112
            control.steer("second", "ev2")
            self.launch(self.child)
            control.step_done("invoke")
            control.interrupt.assert_not_called()
            self.assertEqual(timer.call_args.args[0], 18)
            self.message(6, self.child, "ok")
            control.interrupt.assert_called_once()

    def test_11770_progress_and_timeout_do_not_bypass_running_command(self):
        with patch("threading.Timer") as timer:
            control = self.control()
            self.launch(self.child)
            control.step_started("test", "run tests")
            control.steer("next", "ev")
            self.message(2, self.child, '{"Message":"partial","Status":"running"}')
            self.assertEqual(self.job.agents[self.child]["status"], "running")
            timer.call_args.args[1]()
            control.interrupt.assert_not_called()
            control.step_done("test")
            control.interrupt.assert_called_once()
            self.result("ERROR")
            self.assertIn(self.child, control.take()[0])


if __name__ == "__main__":
    unittest.main()
