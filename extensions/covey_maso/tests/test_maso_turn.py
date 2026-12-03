import queue
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class MasoTurnTest(unittest.TestCase):
    def test_system_prompt_is_persisted_before_first_plain_user_message(self):
        from covey_maso import bridge
        from covey.core.harness import RunRequest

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
            self.assertTrue(backend.capabilities(ctx).system_instructions)
            # A stopped turn's session stays: MASO goes on answering in it after action=abort.
            self.assertTrue(backend.capabilities(ctx).resume_interrupted)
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

    def test_restricted_turns_refused_before_connecting(self):
        from covey_maso.bridge import MasoBackend
        from covey.core.harness import RunRequest
        for limit in ("read", "consult", "lead", "proxy", "look"):
            ctx = SimpleNamespace(options={"tool_limit": limit})
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "普通话题"):
                MasoBackend().run(RunRequest(ctx, "hi"))

    def test_turn_emits_live_progress_tools_streaming_tokens_and_subagents(self):
        from covey_maso.bridge import Turn

        emitted = []
        turn = Turn("root", "in-1", emit=lambda kind, data: emitted.append((kind, data)))
        turn.receive("message_injected", {"agent_id": "root", "injected": [{"id": "in-1"}], "ts": 100.0})
        turn.receive("turn_start", {"agent_id": "root", "turn": 1, "ts": 101.0})
        turn.receive("context_stats", {"agent_id": "root", "context_window": 1048576, "ts": 101.1})
        # Reasoning + pre-tool commentary -> tool_use converts commentary to progress_note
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
        # Sub-agent spawned during turn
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
        # Root tool finishes and second turn streams final reply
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
