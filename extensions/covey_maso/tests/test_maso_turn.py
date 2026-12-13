import json
import queue
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from covey.core.harness import CONSULT, LEAD, LOOK, PROXY, READ, TOOL_LIMIT, RunCallbacks, RunInputs, RunRequest
from covey.core.steer import SteerNotReady, SteerRefused


class MasoTurnTest(unittest.TestCase):
    def test_system_prompt_is_persisted_before_first_plain_user_message(self):
        from covey_maso import bridge

        with tempfile.TemporaryDirectory() as directory:
            ctx = SimpleNamespace(options={"maso_port": 19009}, workdir=Path(directory), model="default",
                                  timeout=5, session_path=Path(directory) / "maso_session")
            requests = []
            contexts = []
            events = queue.Queue()

            @contextmanager
            def subscribe(port, path):
                yield events

            def send(port, method, path, body):
                requests.append((method, path, body))
                if path == "/api/sessions":
                    return {"session_id": "session", "agent_id": "root"}
                if method == "PUT":
                    return body
                contexts.append((ctx.session_path.parent / "maso-turn-session.txt").read_text())
                input_id = body["message_id"]
                for kind, data in [
                    ("message_injected", {"injected": [{"id": input_id}]}),
                    ("post_llm_response", {"id": "reply", "content": "answer"}),
                    ("turn_end", {"outcome": "completed", "message_id": "reply"}),
                    ("agent_end", {"stop_reason": "completed", "last_message": "answer"}),
                ]:
                    events.put((kind, {"agent_id": "root", **data}))
                return {"message": {"id": input_id, "agent_id": "root"}}

            backend = bridge.MasoBackend()
            caps = backend.capabilities(ctx)
            self.assertTrue(caps.system_instructions)
            self.assertTrue(caps.resume_interrupted)
            self.assertTrue(caps.steering)
            self.assertTrue(caps.steer_reads)
            self.assertTrue(caps.read_only)
            self.assertTrue(caps.collab)
            self.assertFalse(caps.command_stop)
            with patch.object(bridge, "subscribe", subscribe), patch.object(bridge, "send_json", send):
                first = backend.run(RunRequest(ctx, "first context", instructions="Bridge rules", user_message="first"))
                resumed = backend.run(RunRequest(ctx, "next context", first.session_id,
                                                 instructions="Bridge rules", user_message="second"))

            session = "/api/sessions/session"
            self.assertEqual([(method, path) for method, path, _ in requests],
                             [("POST", "/api/sessions"), ("PUT", session + "/extra-system-prompt"),
                              ("POST", session + "/messages"), ("POST", session + "/messages")])
            system_prompt = requests[1][2]["extra_system_prompt"]
            self.assertIn("Bridge rules", system_prompt)
            self.assertIn(str(ctx.session_path.parent / "maso-turn-session.txt"), system_prompt)
            self.assertEqual([body["content"] for _, _, body in requests[2:]], ["first", "second"])
            self.assertEqual(contexts, ["first context", "next context"])
            self.assertEqual((first.text, resumed.text), ("answer", "answer"))

    def test_root_usage_counts_each_request_once_and_excludes_workers(self):
        from covey_maso.bridge import Turn
        turn = Turn("root", "input")
        turn.receive("message_injected", {"agent_id": "root", "injected": [{"id": "input"}]})
        for agent, msg, inp, out in [("root", "x", 12, 5), ("root", "x", 12, 5),
                                     ("worker", "y", 500, 600), ("root", "z", 20, 8)]:
            turn.receive("post_llm_response", {"agent_id": agent, "id": msg, "content": "",
                         "usage": {"prompt_tokens": inp, "completion_tokens": out}})
        self.assertEqual(turn.usage(), {"input_tokens": 32, "output_tokens": 13})

    def test_only_this_input_and_completed_root_can_finish(self):
        from covey_maso.bridge import Turn
        turn = Turn("root", "input")
        def event(kind, agent="root", **data):
            return turn.receive(kind, {"agent_id": agent, **data})
        event("message_injected", injected=[{"id": "older"}])
        event("turn_end", outcome="completed", message_id="old-reply")
        self.assertIsNone(event("agent_end", stop_reason="completed", last_message="old"))
        event("message_injected", injected=[{"id": "input"}])
        event("turn_end", agent="child", outcome="completed", message_id="child-reply")
        self.assertIsNone(event("agent_end", agent="child", stop_reason="completed", last_message="child"))
        event("post_llm_response", id="root-reply", content="mine")
        event("turn_end", outcome="completed", message_id="root-reply")
        self.assertEqual(event("agent_end", stop_reason="completed", last_message="mine"), ("root-reply", "mine"))

    def test_lead_proxy_and_non_consult_mcp_turns_refused_before_connecting(self):
        from covey_maso.bridge import MasoBackend
        for opts in ({TOOL_LIMIT: LEAD}, {TOOL_LIMIT: PROXY}, {"mcp_config": {"mcpServers": {"b": {}}}}):
            ctx = SimpleNamespace(options={"maso_port": 19009, **opts})
            with self.subTest(opts=opts), self.assertRaisesRegex(ValueError, "普通话题和只读模式"):
                MasoBackend().run(RunRequest(ctx, "hi"))

    def test_native_steer_queues_next_turn_emits_steer_read_and_preserves_boundary(self):
        from covey_maso import bridge

        with tempfile.TemporaryDirectory() as directory:
            ctx = SimpleNamespace(options={"maso_port": 19009}, workdir=Path(directory), model="default",
                                  timeout=5, session_path=Path(directory) / "maso_session")
            events = queue.Queue()
            controls = []
            emitted = []
            published = []
            steer_posts = []

            @contextmanager
            def subscribe(port, path):
                yield events

            def send(port, method, path, body):
                if path == "/api/sessions":
                    return {"session_id": "s1", "agent_id": "root"}
                input_id = body["message_id"]
                events.put(("message_injected", {"agent_id": "root", "injected": [{"id": input_id}], "ts": 10.0}))
                events.put(("turn_start", {"agent_id": "root", "ts": 10.1}))
                events.put(("tool_use", {"agent_id": "root", "tool_call_id": "c1", "tool": "Bash",
                                         "args": {"command": "sleep 1"}, "ts": 10.2}))
                return {"message": {"id": input_id, "agent_id": "root"}}

            def post_status(port, path, body, timeout=10):
                steer_posts.append((path, body))
                sid = body["message_id"]
                events.put(("tool_result", {"agent_id": "root", "tool_call_id": "c1", "success": True, "ts": 11.0}))
                events.put(("message_injected", {"agent_id": "root", "injected": [{"id": sid}], "ts": 11.1}))
                events.put(("turn_start", {"agent_id": "root", "ts": 11.2}))
                events.put(("post_llm_response", {"agent_id": "root", "id": "m-final", "content": "steered reply", "ts": 11.5}))
                events.put(("turn_end", {"agent_id": "root", "outcome": "completed", "message_id": "m-final", "ts": 11.6}))
                events.put(("agent_end", {"agent_id": "root", "stop_reason": "completed", "last_message": "steered reply", "ts": 11.7}))
                return 202, {"status": "queued", "placement": "pending", "message": {"id": sid, "agent_id": "root"}}

            def on_control(ctrl):
                controls.append(ctrl)
                # Before initial POST /messages completes, steer must raise SteerNotReady without sending HTTP.
                with self.assertRaises(SteerNotReady):
                    ctrl.steer("too early", "ev-early")

            def on_event(kind, data, _ctrl=None):
                emitted.append((kind, data))
                if kind == "tool" and data.get("status") == "running" and controls:
                    controls[0].steer("补充要求：加上回归验证", "ev-steer-1")

            callbacks = RunCallbacks(
                event=on_event,
                control=on_control,
                verified_reply=lambda reply: published.append(reply),
            )
            run_uuid = "11111111-2222-4333-8444-555555555555"
            with patch.dict("os.environ", {"COVEY_EXTENSIONS": "covey_maso"}), \
                 patch.object(bridge, "subscribe", subscribe), \
                 patch.object(bridge, "send_json", send), \
                 patch.object(bridge, "_post_status", post_status):
                from covey.core import extensions
                extensions.load()
                res = bridge.MasoBackend().run(
                    RunRequest(ctx, "initial prompt", inputs=RunInputs(threading.Event(), run_id=run_uuid), callbacks=callbacks)
                )

            self.assertFalse(res.is_error)
            self.assertEqual(res.text, "steered reply")
            self.assertEqual(len(steer_posts), 1)
            self.assertEqual(steer_posts[0][1]["send_timing"], "next_turn")
            self.assertIn("加上回归验证", steer_posts[0][1]["content"])
            self.assertIn(("steer_read", {"event_id": "ev-steer-1"}), emitted)
            verified = [r for r in published if r is not None][-1]
            self.assertEqual(verified.boundary, (run_uuid, steer_posts[0][1]["message_id"]))
            with self.assertRaises(SteerRefused):
                controls[0].steer("after close", "ev-late")

    def test_steer_http_rejection_raises_steer_refused_and_close_cleans_pending(self):
        from covey_maso import bridge

        ctrl = bridge.MasoControl(19009, "/api/sessions/s1", "root", "run-1")
        ctrl.mark_ready()
        with patch.object(bridge, "_post_status", return_value=(410, {"detail": "agent_not_active"})):
            with self.assertRaises(SteerRefused):
                ctrl.steer("hello", "ev-1")
        self.assertEqual(ctrl.steers, {})

        # Simulate an unconsumed pending steer cleaned up on abort/close.
        deleted = []
        ctrl.steers["st-pending"] = "ev-2"
        with patch.object(bridge, "send_json", side_effect=lambda p, m, path, b: deleted.append((m, path)) or {}):
            ctrl.close()
        self.assertEqual(deleted[0], ("DELETE", "/api/sessions/s1/messages/pending/st-pending?agent_id=root"))
        self.assertEqual(deleted[1], ("POST", "/api/sessions/s1/control"))

    def test_consult_and_read_enforce_strict_readonly_agent_and_never_reuse_writable_session(self):
        from covey_maso import bridge

        with tempfile.TemporaryDirectory() as directory:
            maso_home = Path(directory) / "maso-home"
            topic_dir = Path(directory) / "topic"
            topic_dir.mkdir()
            calls = []
            events = queue.Queue()

            @contextmanager
            def subscribe(port, path):
                yield events

            def send(port, method, path, body):
                calls.append((method, path, body))
                if method == "PUT" and path == f"/api/sub-agents/{bridge.READ_ONLY_AGENT}":
                    return body
                if path == "/api/sessions":
                    return {"session_id": "ro-sess", "agent_id": "ro-root"}
                if method == "PUT":
                    return body
                input_id = body["message_id"]
                for kind, data in [
                    ("message_injected", {"injected": [{"id": input_id}]}),
                    ("post_llm_response", {"id": "r1", "content": "readonly answer"}),
                    ("turn_end", {"outcome": "completed", "message_id": "r1"}),
                    ("agent_end", {"stop_reason": "completed", "last_message": "readonly answer"}),
                ]:
                    events.put((kind, {"agent_id": "ro-root", **data}))
                return {"message": {"id": input_id, "agent_id": "root" if False else "ro-root"}}

            # 1) CONSULT ignores inherited mcp_config and incoming writable session_id.
            consult_ctx = SimpleNamespace(
                options={"maso_port": 19009, TOOL_LIMIT: CONSULT, "mcp_config": {"mcpServers": {"bridge": {}}}},
                workdir=Path(directory), model="gpt-6-astra", timeout=5,
                sessions_dir=maso_home, session_path=topic_dir / "maso_session",
            )
            with patch.object(bridge, "subscribe", subscribe), patch.object(bridge, "send_json", send):
                res = bridge.MasoBackend().run(RunRequest(consult_ctx, "consult question", session_id="writable:root"))

            self.assertFalse(res.is_error, f"unexpected error: {res}")
            self.assertEqual(res.text, "readonly answer")
            self.assertEqual(res.session_id, "ro-sess:ro-root")
            card_text = (maso_home / "agents" / bridge.READ_ONLY_AGENT / "agent-card.yaml").read_text()
            self.assertIn("only_allowed_tools: true", card_text)
            create_body = next(b for m, p, b in calls if m == "POST" and p == "/api/sessions")
            self.assertEqual(create_body["agent_name"], bridge.READ_ONLY_AGENT)
            self.assertEqual(create_body["runtime_options"], bridge.READ_ONLY_RUNTIME_OPTIONS)

            # 2) READ on a topic that already has a writable pointer runs in CoveyReadOnly without overwriting writable pointer.
            calls.clear()
            read_ctx = SimpleNamespace(
                options={"maso_port": 19009, TOOL_LIMIT: READ},
                workdir=Path(directory), model="default", timeout=5,
                sessions_dir=maso_home, session_path=topic_dir / "maso_session",
            )
            reported_sessions = []
            with patch.object(bridge, "subscribe", subscribe), patch.object(bridge, "send_json", send):
                res_read = bridge.MasoBackend().run(
                    RunRequest(read_ctx, "member read question", session_id="writable:main",
                               callbacks=RunCallbacks(session=reported_sessions.append))
                )
            self.assertEqual(res_read.text, "readonly answer")
            self.assertEqual(reported_sessions, ["writable:main"])
            self.assertEqual(res_read.session_id, "writable:main")

            # 3) LOOK also enforces strict CoveyReadOnly agent.
            calls.clear()
            look_ctx = SimpleNamespace(
                options={"maso_port": 19009, TOOL_LIMIT: LOOK},
                workdir=Path(directory), model="default", timeout=5,
                sessions_dir=maso_home, session_path=topic_dir / "maso_session",
            )
            with patch.object(bridge, "subscribe", subscribe), patch.object(bridge, "send_json", send):
                res_look = bridge.MasoBackend().run(RunRequest(look_ctx, "look progress"))
            self.assertEqual(res_look.text, "readonly answer")
            look_create = next(b for m, p, b in calls if m == "POST" and p == "/api/sessions")
            self.assertEqual(look_create["agent_name"], bridge.READ_ONLY_AGENT)

    def test_session_digest_formats_maso_history_read_only(self):
        from covey_maso import bridge

        history_payload = {
            "messages": [
                {"role": "user", "content": "排查 web_sync 的卡顿原因"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "Read", "arguments": json.dumps({"file_path": "covey/app/web_sync.py"})}}
                ]},
                {"role": "assistant", "content": "已确认 state_dir 在本地 APFS 上。"},
            ]
        }
        ctx = SimpleNamespace(options={"maso_port": 19009})
        with patch.object(bridge, "get", return_value=history_payload) as mocked_get:
            digest = bridge.MasoBackend().session_digest(ctx, "sess-1:agent-1")
        mocked_get.assert_called_once_with(19009, "/api/sessions/sess-1/history?limit=80&agent_id=agent-1")
        self.assertIn("[收到] 排查 web_sync 的卡顿原因", digest)
        self.assertIn("[工具] read: covey/app/web_sync.py", digest)
        self.assertIn("[回复] 已确认 state_dir 在本地 APFS 上。", digest)
        self.assertEqual(bridge.MasoBackend().session_digest(ctx, "bad-pointer"), "")

    def test_turn_emits_live_progress_tools_streaming_tokens_and_subagents(self):
        from covey_maso.bridge import Turn

        emitted = []
        turn = Turn("root", "in-1", emit=lambda kind, data: emitted.append((kind, data)))
        turn.receive("message_injected", {"agent_id": "root", "injected": [{"id": "in-1"}], "ts": 100.0})
        turn.receive("turn_start", {"agent_id": "root", "turn": 1, "ts": 101.0})
        turn.receive("context_stats", {"agent_id": "root", "context_window": 1048576, "ts": 101.1})
        turn.receive("llm_token", {"agent_id": "root", "reasoning": "thinking", "content": "", "ts": 102.0})
        turn.receive("llm_token", {"agent_id": "root", "content": "先查下代码", "content_offset": 0, "ts": 102.2})
        turn.receive("post_llm_response", {
            "agent_id": "root", "id": "m1", "content": "先查下代码", "has_tool_calls": True,
            "usage": {"prompt_tokens": 1000, "completion_tokens": 50, "cached_tokens": 200}, "ts": 102.5,
        })
        turn.receive("tool_use", {
            "agent_id": "root", "tool_call_id": "tc-1", "tool": "Bash",
            "args": {"command": "pytest -q", "description": "运行单测"}, "ts": 103.0,
        })
        turn.receive("agent_start", {"agent_id": "worker-1", "agent_name": "代码检索员", "ts": 103.2})
        turn.receive("tool_use", {
            "agent_id": "worker-1", "tool_call_id": "tc-w1", "tool": "Read",
            "args": {"file_path": "/repo/app/runs.py"}, "ts": 103.5,
        })
        turn.receive("tool_result", {
            "agent_id": "worker-1", "tool_call_id": "tc-w1", "tool": "Read",
            "success": True, "ts": 104.0,
        })
        turn.receive("agent_end", {"agent_id": "worker-1", "agent_name": "代码检索员",
                                   "stop_reason": "completed", "ts": 104.2})
        turn.receive("tool_result", {
            "agent_id": "root", "tool_call_id": "tc-1", "tool": "Bash",
            "success": True, "meta": {"exit_code": 0}, "ts": 105.0,
        })
        turn.receive("turn_start", {"agent_id": "root", "turn": 2, "ts": 105.2})
        turn.receive("llm_token", {"agent_id": "root", "content": "已完成", "content_offset": 0, "ts": 106.0})
        turn.receive("llm_token", {"agent_id": "root", "content": "排查。", "content_offset": 3, "ts": 106.5})
        turn.receive("post_llm_response", {
            "agent_id": "root", "id": "m2", "content": "已完成排查。", "has_tool_calls": False,
            "usage": {"prompt_tokens": 1200, "completion_tokens": 30, "cached_tokens": 800}, "ts": 106.6,
        })
        turn.receive("turn_end", {"agent_id": "root", "outcome": "completed", "message_id": "m2", "ts": 106.7})
        ans = turn.receive("agent_end", {"agent_id": "root", "stop_reason": "completed",
                                         "last_message": "已完成排查。", "ts": 106.8})
        self.assertEqual(ans, ("m2", "已完成排查。"))

        kinds = [k for k, _ in emitted]
        self.assertIn("model_request", kinds)
        self.assertIn("first_token", kinds)
        self.assertIn("model_reasoning", kinds)
        self.assertIn("model_output", kinds)
        self.assertIn("progress_note", kinds)
        self.assertIn("agent_state", kinds)

        # Verify first_token recorded against turn_start (102.0 - 101.0 = 1.0s)
        ttft_events = [d for k, d in emitted if k == "first_token"]
        self.assertEqual(len(ttft_events), 1)
        self.assertAlmostEqual(ttft_events[0]["ttft_seconds"], 1.0)
        self.assertEqual(ttft_events[0]["ttft_source"], "maso_delta")

        # Verify pre-tool text became a progress_note
        notes = [d for k, d in emitted if k == "progress_note"]
        self.assertEqual(notes[0]["text"], "先查下代码")

        # Verify root bash tool and subagent read tool events
        tool_events = [d for k, d in emitted if k == "tool"]
        root_start = next(d for d in tool_events if d["id"] == "tc-1" and d["status"] == "running")
        root_end = next(d for d in tool_events if d["id"] == "tc-1" and d["status"] == "done")
        self.assertEqual(root_start["name"], "bash")
        self.assertEqual(root_start["detail"], "运行单测 · pytest -q")
        self.assertEqual(root_end["exit_code"], 0)
        child_start = next(d for d in tool_events if d["id"] == "tc-w1" and d["status"] == "running")
        self.assertEqual(child_start["child_id"], "worker-1")
        self.assertEqual(child_start["name"], "read")
        self.assertEqual(child_start["detail"], "/repo/app/runs.py")

        # Verify subagent lifecycle events
        agent_events = [d for k, d in emitted if k == "agent_state"]
        self.assertEqual([d["status"] for d in agent_events], ["running", "completed"])
        self.assertEqual(agent_events[0]["name"], "代码检索员")

        # Verify live token_usage updates include cache_read_tokens and context_window
        usage_events = [d for k, d in emitted if k == "token_usage"]
        self.assertEqual(len(usage_events), 2)
        self.assertEqual(usage_events[-1]["input_tokens"], 2200)
        self.assertEqual(usage_events[-1]["output_tokens"], 80)
        self.assertEqual(usage_events[-1]["cache_read_tokens"], 1000)
        self.assertEqual(usage_events[-1]["context_tokens"], 1230)
        self.assertEqual(usage_events[-1]["context_window"], 1048576)

        # Verify final streamed answer_snapshot matches final text
        snapshots = [d["text"] for k, d in emitted if k == "answer_snapshot"]
        self.assertEqual(snapshots[-1], "已完成排查。")

    def test_root_token_usage_carries_actual_model_when_reported(self):
        from covey_maso.bridge import Turn
        emitted = []
        turn = Turn("main", "req-m", emit=lambda k, d: emitted.append((k, d)))
        turn.receive("message_injected", {"agent_id": "main", "injected": [{"id": "req-m"}], "ts": 10.0})
        turn.receive("post_llm_response", {
            "agent_id": "main", "id": "m1", "content": "done",
            "model": "gemini-4-carbon_reasoning_medium",
            "usage": {"prompt_tokens": 500, "completion_tokens": 25, "cached_tokens": 400},
        })
        turn.receive("post_llm_response", {
            "agent_id": "sub-1", "agent_name": "explorer", "id": "s1", "content": "found",
            "model": "gemini-4-neon_reasoning_low",
            "usage": {"prompt_tokens": 200, "completion_tokens": 20, "cached_tokens": 100},
        })
        usage_events = [d for k, d in emitted if k == "token_usage"]
        self.assertEqual(len(usage_events), 1)
        self.assertEqual(usage_events[0]["model"], "gemini-4-carbon_reasoning_medium")
        sub_events = [d for k, d in emitted if k == "subtask_usage"]
        self.assertEqual(sub_events[-1]["agents"]["sub-1"]["model"], "gemini-4-neon_reasoning_low")

    def test_subagent_emits_description_summary_and_subtask_usage_without_polluting_root(self):
        from covey_maso.bridge import Turn

        emitted = []
        turn = Turn("root", "in-1", emit=lambda kind, data: emitted.append((kind, data)))
        turn.receive("message_injected", {"agent_id": "root", "injected": [{"id": "in-1"}], "ts": 200.0})
        turn.receive("agent_start", {
            "agent_id": "worker-2", "agent_name": "测试分析师",
            "prompt": "只读分析测试覆盖率", "parent_agent_id": "root", "ts": 201.0,
        })
        turn.receive("post_llm_response", {
            "agent_id": "worker-2", "agent_name": "测试分析师", "id": "sub-msg-1",
            "content": "覆盖率 92%",
            "usage": {"prompt_tokens": 800, "completion_tokens": 120, "cached_tokens": 300},
            "ts": 202.0,
        })
        turn.receive("agent_end", {
            "agent_id": "worker-2", "agent_name": "测试分析师",
            "stop_reason": "completed", "last_message": "分析结论：核心路径全覆盖", "ts": 203.0,
        })
        self.assertIsNone(turn.usage())  # Root usage stays untouched
        agent_events = [d for k, d in emitted if k == "agent_state"]
        self.assertEqual(agent_events[0].get("description"), "只读分析测试覆盖率")
        self.assertEqual(agent_events[-1].get("status"), "completed")
        self.assertEqual(agent_events[-1].get("summary"), "分析结论：核心路径全覆盖")
        sub_usages = [d for k, d in emitted if k == "subtask_usage"]
        self.assertEqual(len(sub_usages), 1)
        self.assertEqual(sub_usages[0]["agents"]["worker-2"]["input_tokens"], 800)
        self.assertEqual(sub_usages[0]["agents"]["worker-2"]["output_tokens"], 120)
        self.assertEqual(sub_usages[0]["agents"]["worker-2"]["cache_read_tokens"], 300)

    def test_root_waits_for_async_subagents_and_captures_task_prompt(self):
        from covey_maso.bridge import Turn

        emitted = []
        turn = Turn("root", "in-1", emit=lambda kind, data: emitted.append((kind, data)))
        turn.receive("message_injected", {"agent_id": "root", "injected": [{"id": "in-1"}], "ts": 300.0})
        turn.receive("tool_use", {
            "agent_id": "root", "tool_call_id": "c-task", "tool": "Task",
            "args": {"description": "check readme", "tasks": [{"subagent_name": "readme_checker", "prompt": "统计 README 行数"}]},
            "ts": 301.0,
        })
        turn.receive("agent_start", {"agent_id": "readme_checker-1a2b", "agent_name": "readme_checker", "ts": 301.5})
        turn.receive("post_llm_response", {"agent_id": "root", "id": "m-wait", "content": "等待子 Agent 返回。", "ts": 302.0})
        turn.receive("turn_end", {"agent_id": "root", "outcome": "completed", "message_id": "m-wait", "ts": 302.1})
        # Root goes IDLE while subagent is still running -> must NOT finish yet!
        self.assertIsNone(turn.receive("agent_end", {
            "agent_id": "root", "stop_reason": "completed", "last_message": "等待子 Agent 返回。", "ts": 302.2,
        }))
        # Subagent runs tool, reports via SendMessage, finishes
        turn.receive("tool_use", {
            "agent_id": "readme_checker-1a2b", "agent_name": "readme_checker", "tool_call_id": "sub-c1",
            "tool": "SendMessage", "args": {"agent_id": "root", "message": "README 共 188 行"}, "ts": 305.0,
        })
        turn.receive("agent_end", {
            "agent_id": "readme_checker-1a2b", "agent_name": "readme_checker", "stop_reason": "completed", "ts": 306.0,
        })
        # Subagent wakes root via message_injected (even multiple times) -> must NOT raise identity_mismatch
        turn.receive("message_injected", {"agent_id": "root", "injected": [{"id": "wake-msg-1"}], "ts": 306.5})
        turn.receive("message_injected", {"agent_id": "root", "injected": [{"id": "wake-msg-2"}], "ts": 306.8})
        turn.receive("post_llm_response", {"agent_id": "root", "id": "m-final", "content": "子 Agent 统计 README 共 188 行。", "ts": 308.0})
        turn.receive("turn_end", {"agent_id": "root", "outcome": "completed", "message_id": "m-final", "ts": 308.1})
        ans = turn.receive("agent_end", {
            "agent_id": "root", "stop_reason": "completed", "last_message": "子 Agent 统计 README 共 188 行。", "ts": 308.2,
        })
        self.assertEqual(ans, ("m-final", "子 Agent 统计 README 共 188 行。"))
        agent_events = [d for k, d in emitted if k == "agent_state"]
        self.assertEqual(agent_events[0].get("description"), "统计 README 行数")
        self.assertEqual(agent_events[-1].get("status"), "completed")
        self.assertEqual(agent_events[-1].get("summary"), "README 共 188 行")

    def test_run_emits_trace_finished_on_completion_and_failure(self):
        from covey_maso import bridge
        from covey.core.harness import RunCallbacks, RunRequest

        with tempfile.TemporaryDirectory() as directory:
            ctx = SimpleNamespace(options={"maso_port": 19009}, workdir=Path(directory), model="default",
                                  timeout=5, session_path=Path(directory) / "maso_session")
            emitted = []
            events = queue.Queue()

            @contextmanager
            def subscribe(port, path):
                yield events

            def send(port, method, path, body):
                if path == "/api/sessions":
                    return {"session_id": "sess1", "agent_id": "root"}
                if path.endswith("/control"):
                    return {"ok": True}
                input_id = body["message_id"]
                events.put(("message_injected", {"agent_id": "root", "injected": [{"id": input_id}]}))
                events.put(("agent_error", {"agent_id": "root"}))
                return {"message": {"id": input_id, "agent_id": "root"}}

            callbacks = RunCallbacks(event=lambda kind, data, ctrl=None: emitted.append(kind))
            with patch.object(bridge, "subscribe", subscribe), patch.object(bridge, "send_json", send):
                res = bridge.MasoBackend().run(RunRequest(ctx, "hi", callbacks=callbacks))
            self.assertTrue(res.is_error)
            self.assertIn("trace_finished", emitted)


if __name__ == "__main__":
    unittest.main()
