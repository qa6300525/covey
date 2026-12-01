import unittest
from types import SimpleNamespace


class MasoTurnTest(unittest.TestCase):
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

    def test_empty_backend_cmd_does_not_crash_availability_preflight(self):
        import tempfile
        from pathlib import Path
        from covey.app import availability

        maso_ctx = SimpleNamespace(backend_cmd=[], options={"maso_port": 19009}, workdir=".", model="default")
        self.assertEqual(availability.local_check("maso", maso_ctx)["status"], "configured")
        self.assertEqual(availability.check_or_raise("maso", maso_ctx)["status"], "configured")

        empty_cli_ctx = SimpleNamespace(backend_cmd=[], options={}, workdir=".", model="default")
        res = availability.local_check("codex", empty_cli_ctx)
        self.assertEqual((res["status"], res["reason"]), ("unavailable", "executable_missing"))

        with tempfile.TemporaryDirectory() as tmp:
            runtime = SimpleNamespace(availability_health=None)
            gateway = SimpleNamespace(runtime=runtime, harnesses={"maso": SimpleNamespace(context=maso_ctx)})
            availability.sample(gateway, SimpleNamespace(state_dir=Path(tmp)))
            self.assertEqual(runtime.availability_health["preflight"]["maso"]["status"], "configured")
