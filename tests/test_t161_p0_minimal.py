"""Regression tests for T161 minimal P0 fixes (exit cleanup isolation, atomic tidy split rollback, and MASO council read-only)."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context
from covey.app import model_council, runner
from covey.app.tidy_apply import Applier
from covey.core import project_proposals as proposals
from covey.core import projects
from covey.core.harness import READ, TOOL_LIMIT, RunResult
from covey.core.state import write_json
from covey.core.topics import topic_file


class T161MinimalP0Test(unittest.TestCase):
    def test_runner_finish_writes_done_and_exit_even_when_intermediate_step_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "run"
            run_dir.mkdir()
            logs = []
            gateway = SimpleNamespace(runtime=SimpleNamespace(log=logs.append))
            steering = SimpleNamespace(
                settle_held_at_end=mock.Mock(side_effect=RuntimeError("boom in settle_held"))
            )
            app = SimpleNamespace(
                harness=SimpleNamespace(context=SimpleNamespace(state_dir=root, workdir=root, topic_id="t1", chat_id="c1")),
                steering=steering,
            )
            job = SimpleNamespace(interrupted=False, job_id=1, chat_id="c1", topic_id="t1", workdir=root)
            setup = SimpleNamespace(
                gateway=gateway, app=app, job=job, ctx=app.harness.context,
                started=0.0, previous_timing=None, previous_card_locks=None,
            )
            inbox = SimpleNamespace(
                before=0, stop=threading.Event(),
                thread=SimpleNamespace(join=lambda timeout=5: None),
                woken=(None, None),
            )
            with mock.patch.object(runner, "_wait_background"), \
                 mock.patch.object(runner.runner_ipc, "release_wake"), \
                 mock.patch.object(runner.runner_ipc, "take_inbox", side_effect=RuntimeError("boom in take_inbox")), \
                 mock.patch.object(runner, "context_for_job", return_value=app.harness.context), \
                 mock.patch.object(runner.timing, "end"), \
                 mock.patch.object(runner.timing, "flush"), \
                 mock.patch.object(runner.timing, "configure"), \
                 mock.patch.object(runner, "configure_card_locks"):
                runner._finish(setup, run_dir, inbox, "finished")

            self.assertTrue((run_dir / "done.json").is_file())
            self.assertTrue((run_dir / "exit.json").is_file())
            self.assertEqual(json.loads((run_dir / "exit.json").read_text())["status"], "finished")
            self.assertTrue(any("take_inbox" in line for line in logs))
            self.assertTrue(any("settle_held" in line for line in logs))


    def test_tidy_split_rolls_back_topics_to_original_project_when_create_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            pid = "projorig01"
            t1, t2 = "aa11bb22cc33dd44", "ee55ff6677889900"
            for idx, tid in enumerate((t1, t2), start=1):
                write_json(topic_file(state, tid), {
                    "topic_id": tid, "chat_id": "oc_1", "topic_number": idx,
                    "project": {"id": pid, "role": projects.MEMBER},
                })
            rec = projects.new_record(chat_id="oc_1", name="原专项", goal="g", project_id=pid,
                                      origin={"kind": "direct", "topic_id": t1})
            rec["threads"] = [t1, t2]
            projects.create(state, rec)

            runtime = SimpleNamespace(log=lambda _: None)
            env = SimpleNamespace(state_dir=state, runtime=runtime, projects=SimpleNamespace(gather=lambda **_: ""))
            applier = Applier(runtime, SimpleNamespace(), SimpleNamespace(), env)
            ctx = SimpleNamespace(state_dir=state, profile="p")
            proposal = {
                "id": "prop1", "kind": proposals.SPLIT, "project": pid,
                "name": "新子专项", "goal": "sub", "topics": [t1, t2],
            }
            with mock.patch("covey.app.project_loop.make_room", return_value=SimpleNamespace(ok=True, words="")):
                ok, msg = applier.apply(ctx, "oc_1", proposal)

            self.assertFalse(ok)
            self.assertEqual(msg, "没拆成")
            after = projects.read_record(state, pid)
            self.assertEqual(set(after.get("threads") or ()), {t1, t2})
            for tid in (t1, t2):
                found = projects.topic_project(state, tid)
                self.assertIsNotNone(found)
                self.assertEqual((found.id, found.role), (pid, projects.MEMBER))

    def test_council_guest_turn_passes_read_tool_limit_to_maso_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            captured = []

            class FakeMasoBackend:
                def run(self, request):
                    captured.append(dict(request.context.options or {}))
                    return RunResult("guest view", "s1:a1", False)

            import dataclasses
            base_ctx = dataclasses.replace(
                make_context(state),
                options={"maso_port": 19009, "mcp_config": {"mcpServers": {"b": {}}}},
            )
            maso_app = SimpleNamespace(harness=SimpleNamespace(backend=FakeMasoBackend(), context=base_ctx))
            env = SimpleNamespace(topics=SimpleNamespace(apps={"maso": maso_app}))

            ok, text, code, sid = model_council.run_council_guest_turn(
                env, state, "c1", 0,
                {"key": "maso:seed", "harness": "maso", "model": "seed", "label": "MASO"},
                "sys", "question", workdir=state,
            )
            self.assertTrue(ok)
            self.assertEqual(text, "guest view")
            self.assertEqual(code, "")
            self.assertEqual(sid, "s1:a1")
            self.assertEqual(captured, [{"maso_port": 19009, TOOL_LIMIT: READ}])


if __name__ == "__main__":
    unittest.main()
