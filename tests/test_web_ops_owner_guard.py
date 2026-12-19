"""Owner-only authorization guards for web write operations (FEAT-027 block 1):
``forget``, ``reopen``, ``tidy``, and ``tidy_decide`` must reject non-owners without mutating
state, allow the verified owner, and preserve steward ``coordinating`` delegation guardrails."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from covey.core import project_memory, project_proposals, projects  # noqa: E402
from test_project_lead import PID  # noqa: E402
from test_web_sync import T0  # noqa: E402
from test_web_v34 import V34Case  # noqa: E402


class _FakeTidy:
    def __init__(self):
        self.started: list[tuple[str, str]] = []
        self.decided: list[tuple[str, str]] = []
        self.stamp = 1
        self.data = {"proposals": [{"id": "p1", "state": "pending"}]}

    def start(self, *, origin="", scope=""):
        self.started.append((origin, scope))
        return project_proposals.STARTED_WORDS

    def web_decide(self, proposal, choice):
        self.decided.append((proposal, choice))
        self.stamp += 1
        return True, "已拆出专项「A」"

    def web_panel(self):
        return self.stamp, self.data


class WebOpsOwnerGuardTest(V34Case):
    def setUp(self):
        super().setUp()
        self.fake_tidy = _FakeTidy()
        self.env.tidy = self.fake_tidy
        patch = mock.patch.dict(os.environ, {project_proposals.ENV: "suggest"})
        patch.start()
        self.addCleanup(patch.stop)

    def test_forget_refuses_non_owner_and_allows_owner(self):
        entry, _ = project_memory.add(self.state, PID, "只在主干验证后发布", "constraint", "owner")

        for non_owner in (False, None, "yes"):
            self.runtime.access.is_owner = lambda open_id, ans=non_owner: ans
            ack = self.run_op("forget", f"fg-deny-{non_owner}", project=PID, entry_id=entry["id"])
            self.assertEqual(ack["state"], "failed", ack)
            self.assertIn("主人", ack["message"])
            self.assertEqual([e["id"] for e in project_memory.live(self.state, self.reload())], [entry["id"]])
            self.assertEqual(project_memory.tombstones(self.state, self.reload()), [])

        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        ack = self.run_op("forget", "fg-allow", project=PID, entry_id=entry["id"])
        self.assertEqual(ack["state"], "done", ack)
        self.assertIn("已作废", ack["message"])
        self.assertEqual(project_memory.live(self.state, self.reload()), [])
        self.assertEqual(len(project_memory.tombstones(self.state, self.reload())), 1)

        # Also allows project_key passed via payload for owner.
        entry2, _ = project_memory.add(self.state, PID, "保留灰度开关", "constraint", "owner")
        ack2 = self.run_op("forget", "fg-allow-payload", project_key=PID, entry_id=entry2["id"])
        self.assertEqual(ack2["state"], "done", ack2)
        self.assertEqual(project_memory.live(self.state, self.reload()), [])

    def test_reopen_refuses_non_owner_and_preserves_steward_coordinating_guard(self):
        projects.update(self.state, PID, lambda r: r.update(state=projects.PAUSED, state_reason="idle",
                                                            idle={"at": T0, "days": 7}))
        # Non-owner is refused on an ordinary project without mutating state.
        self.runtime.access.is_owner = lambda open_id: False
        ack = self.run_op("reopen", "ro-deny-plain", project=PID)
        self.assertEqual(ack["state"], "failed", ack)
        self.assertIn("主人", ack["message"])
        self.assertEqual(self.reload()["state"], projects.PAUSED)

        # Owner can reopen an ordinary paused or done project.
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        ack = self.run_op("reopen", "ro-allow-paused", project=PID)
        self.assertEqual(ack["state"], "done", ack)
        self.assertEqual(self.reload()["state"], projects.ACTIVE)

        projects.update(self.state, PID, lambda r: r.update(state=projects.DONE))
        ack = self.run_op("reopen", "ro-allow-done", project=PID)
        self.assertEqual(ack["state"], "done", ack)
        self.assertEqual(self.reload()["state"], projects.ACTIVE)

        # Steward historical / expired delegation remains read-only even for the owner.
        for tag, fields in (
            ("empty", {"state": projects.PAUSED, "state_reason": projects.OWNER_STOP, "coordinating": {}, "expired": False}),
            ("expired", {"state": projects.PAUSED, "state_reason": projects.OWNER_STOP,
                         "coordinating": {"abcdef123456": "sig"}, "expired": True}),
        ):
            projects.update(self.state, PID, lambda r, f=fields: r.update(f))
            ack = self.run_op("reopen", f"ro-steward-ro-{tag}", project=PID)
            self.assertEqual(ack["state"], "failed", ack)
            self.assertIn("历史幕僚长委托只供回顾", ack["message"])
            self.assertEqual(self.reload()["state"], projects.PAUSED)

        # Active steward delegation: non-owner refused, owner allowed.
        projects.update(self.state, PID, lambda r: r.update(
            state=projects.PAUSED, state_reason=projects.OWNER_STOP,
            coordinating={"abcdef123456": "sig"}, expired=False,
        ))
        self.runtime.access.is_owner = lambda open_id: False
        ack = self.run_op("reopen", "ro-steward-deny", project=PID)
        self.assertEqual(ack["state"], "failed", ack)
        self.assertIn("主人", ack["message"])
        self.assertEqual(self.reload()["state"], projects.PAUSED)

        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        ack = self.run_op("reopen", "ro-steward-allow", project=PID)
        self.assertEqual(ack["state"], "done", ack)
        self.assertEqual(self.reload()["state"], projects.ACTIVE)
        self.assertEqual(self.reload()["coordinating"], {"abcdef123456": "sig"})

    def test_tidy_refuses_non_owner_and_allows_owner(self):
        self.runtime.access.is_owner = lambda open_id: False
        ack = self.run_op("tidy", "td-deny", scope="账单")
        self.assertEqual(ack["state"], "failed", ack)
        self.assertIn("主人", ack["message"])
        self.assertEqual(self.fake_tidy.started, [])

        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        ack = self.run_op("tidy", "td-allow", scope="账单")
        self.assertEqual(ack["state"], "done", ack)
        self.assertEqual(ack["message"], project_proposals.STARTED_WORDS)
        self.assertEqual(self.fake_tidy.started, [("web", "账单")])

    def test_tidy_decide_refuses_non_owner_and_allows_owner(self):
        self.runtime.access.is_owner = lambda open_id: False
        ack = self.run_op("tidy_decide", "tdd-deny", proposal="p1", choice="ok")
        self.assertEqual(ack["state"], "failed", ack)
        self.assertIn("主人", ack["message"])
        self.assertEqual(self.fake_tidy.decided, [])

        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        ack = self.run_op("tidy_decide", "tdd-allow", proposal="p1", choice="ok")
        self.assertEqual(ack["state"], "done", ack)
        self.assertEqual(ack["message"], "已拆出专项「A」")
        self.assertEqual(self.fake_tidy.decided, [("p1", "ok")])


if __name__ == "__main__":
    unittest.main()
