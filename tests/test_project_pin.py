"""Tests for project pinning (置顶专项): core/projects.py, project_loop idle/room exemption, web_ops & web_collect."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from covey.app import project_loop, web_collect, web_ops
from covey.core import projects, web_sync


class _FakeAccess:
    def __init__(self, owner=True, chat="oc_owner"):
        self._owner = owner
        self._chat = chat

    def is_owner(self, open_id):
        return self._owner

    def owner_chat(self):
        return self._chat


class _FakeRuntime:
    def __init__(self, owner=True, chat="oc_owner"):
        self.access = _FakeAccess(owner=owner, chat=chat)
        self.owner_open_id = "ou_owner"
        self.logs = []

    def log(self, msg):
        self.logs.append(msg)


class _FakeEnv:
    def __init__(self, state_dir, runtime=None):
        self.state_dir = state_dir
        self.topics = None
        self.runtime = runtime or _FakeRuntime()


class ProjectPinTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.env_patch = mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"})
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        self.tmp.cleanup()

    def _make_project(self, pid="proj0001", name="长期专项", created_at=1000.0, chat_id="oc_owner"):
        rec = projects.new_record(chat_id=chat_id, name=name, project_id=pid, now=created_at)
        projects.create(self.state, rec)
        return rec

    def test_expire_preserves_group_and_skips_automatic_work(self):
        from covey.app import tidy_facts

        pid = self._make_project()["id"]
        before = projects.update(self.state, pid, lambda p: p.update(lane="main", pinned_at=123, threads=["topic1"]))
        env = _FakeEnv(self.state)
        ops = web_ops.Ops(env)
        collector = web_collect.Collector(env)
        row = {"kind": "project_expire", "project_key": pid}
        for expired in (True, False):
            result, msg = ops.run({**row, "payload": {"expired": expired}})
            self.assertEqual(result, web_ops.DONE, msg)
            self.assertEqual(projects.read_record(self.state, pid), {**before, "expired": True} if expired else before)
            item = collector.project_items(self.state, "oc_owner")[0]
            self.assertEqual(item["data"].get("expired", False), expired)
            self.assertEqual(projects.active_count(self.state), int(not expired))
            self.assertEqual(bool(project_loop.quietest(self.state)), not expired)
            self.assertEqual(bool(tidy_facts.live_projects(self.state, "oc_owner")), not expired)
        self.assertEqual(ops.run({**row, "payload": {"expired": "false"}})[0], web_ops.FAILED)

    def test_core_set_pin_unpin_and_undo(self):
        rec = self._make_project()
        self.assertIsNone(projects.pinned_at(rec))
        self.assertFalse(projects.is_pinned(rec))

        saved, changed = projects.set_pin(self.state, rec["id"], True, now=2000.0)
        self.assertTrue(changed)
        self.assertEqual(projects.pinned_at(saved), 2000.0)
        self.assertTrue(projects.is_pinned(saved))

        # Re-pinning keeps the original pinned_at and reports changed=False.
        saved2, changed2 = projects.set_pin(self.state, rec["id"], True, now=3000.0)
        self.assertFalse(changed2)
        self.assertEqual(projects.pinned_at(saved2), 2000.0)

        # Unpin removes pinned_at.
        saved3, changed3 = projects.set_pin(self.state, rec["id"], False, now=3500.0)
        self.assertTrue(changed3)
        self.assertIsNone(projects.pinned_at(saved3))
        self.assertNotIn("pinned_at", saved3)

        # Unpinning again is a no-op.
        _, changed4 = projects.set_pin(self.state, rec["id"], False, now=3600.0)
        self.assertFalse(changed4)

        # Undo restores previous pinned_at when within skew.
        saved5, changed5 = projects.set_pin(self.state, rec["id"], True, at=2000.0, now=3600.0)
        self.assertTrue(changed5)
        self.assertEqual(projects.pinned_at(saved5), 2000.0)

        # Future at beyond PIN_SKEW falls back to now.
        projects.set_pin(self.state, rec["id"], False, now=3600.0)
        saved6, changed6 = projects.set_pin(self.state, rec["id"], True, at=99999.0, now=3600.0)
        self.assertTrue(changed6)
        self.assertEqual(projects.pinned_at(saved6), 3600.0)

    def test_project_loop_rest_and_make_room_skip_pinned(self):
        rec = self._make_project(pid="projpin1", name="常驻专项", created_at=1000.0)
        projects.set_pin(self.state, rec["id"], True, now=1500.0)

        loop = project_loop.ProjectLoop(_FakeRuntime(), None, _FakeEnv(self.state))
        far_future = 1000.0 + 30 * 86400
        loop.rest(projects.read_record(self.state, rec["id"]), self.state, far_future)
        after = projects.read_record(self.state, rec["id"])
        self.assertEqual(after["state"], projects.ACTIVE)
        self.assertFalse(projects.folded(after))

        # make_room / room_possible skip pinned projects even at MAX_ACTIVE.
        with mock.patch.object(projects, "MAX_ACTIVE", 1):
            self.assertFalse(project_loop.room_possible(self.state, now=far_future))
            room = project_loop.make_room(self.state, now=far_future)
            self.assertFalse(room.ok)
            self.assertEqual(projects.read_record(self.state, rec["id"])["state"], projects.ACTIVE)

        # Unpinning allows make_room and rest to fold it again.
        projects.set_pin(self.state, rec["id"], False, now=far_future)
        with mock.patch.object(projects, "MAX_ACTIVE", 1):
            self.assertTrue(project_loop.room_possible(self.state, now=far_future))
            room = project_loop.make_room(self.state, now=far_future)
            self.assertTrue(room.ok)
            self.assertTrue(projects.folded(projects.read_record(self.state, rec["id"])))

    def test_web_ops_project_pin_and_web_collect_emits_pinned_at(self):
        self.assertIn("project_pin", web_sync.KINDS)
        rec = self._make_project(pid="projweb1", name="长期项目", created_at=1000.0)
        rt = _FakeRuntime(owner=True, chat="oc_owner")
        env = _FakeEnv(self.state, rt)
        ops = web_ops.Ops(env)

        state, msg = ops.run({"kind": "project_pin", "project_key": rec["id"], "payload": {"pinned": True}})
        self.assertEqual(state, web_ops.DONE)
        self.assertEqual(msg, "已置顶专项")

        collector = web_collect.Collector(env)
        items = collector.project_items(self.state, "oc_owner")
        self.assertEqual(len(items), 1)
        self.assertGreater(items[0]["data"].get("pinned_at", 0), 0)

        state2, msg2 = ops.run({"kind": "project_pin", "project_key": rec["id"], "payload": {"pinned": False}})
        self.assertEqual(state2, web_ops.DONE)
        self.assertEqual(msg2, "已取消置顶专项")

        items2 = collector.project_items(self.state, "oc_owner", force=True)
        self.assertNotIn("pinned_at", items2[0]["data"])

        # Bad payload rejected.
        bad_state, _ = ops.run({"kind": "project_pin", "project_key": rec["id"], "payload": {"pinned": "yes"}})
        self.assertEqual(bad_state, web_ops.FAILED)

        # Non-owner rejected.
        non_owner_ops = web_ops.Ops(_FakeEnv(self.state, _FakeRuntime(owner=False, chat="oc_owner")))
        denied_state, _ = non_owner_ops.run({"kind": "project_pin", "project_key": rec["id"], "payload": {"pinned": True}})
        self.assertEqual(denied_state, web_ops.FAILED)


if __name__ == "__main__":
    unittest.main()
