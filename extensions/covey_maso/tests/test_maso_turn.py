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
