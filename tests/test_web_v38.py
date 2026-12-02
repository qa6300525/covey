"""Data contract v38 of the web page (docs/web.md): the owner takes an ordinary topic into a project from the page
(``project_join``: dragged onto the project, or 移到专项… on a phone), as app/project_members.py join_topic does it with ``by``
owner, the lead told 主人把话题「…」归进了这个专项."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from covey.app import project_facts, project_lead, project_members, web_ops  # noqa: E402
from covey.core import project_proposals, projects, web_sync  # noqa: E402
from covey.core.state import read_object  # noqa: E402
from covey.core.topics import topic_file  # noqa: E402
from support.records import write_topic  # noqa: E402
from test_project_lead import LEAD, PID  # noqa: E402
from test_web_sync import BUTLER, CHAT, OTHER, TOPIC, Ctx, WebCase  # noqa: E402

OTHER_PID = "f6e5d4c3b2a1"


class JoinCase(WebCase):
    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        self.topic()  # T7「整理账单」, an ordinary topic of the private chat.
        self.marked = []
        self.env.tidy = SimpleNamespace(show_joined=lambda topic, pid: self.marked.append((topic, pid)))

    def target(self, state, topic, chat):
        if topic not in (TOPIC, OTHER, LEAD, BUTLER) or chat != CHAT:
            return None
        return self.app, Ctx(topic, state), {}

    def run_op(self, op_id, topic=TOPIC, project=PID, **payload):
        self.web.op("project_join", len(self.web.outbox) + 1, op_id, topic, project=project, **payload)
        self.sync.inbox_once()
        return self.web.acks[-1]

    def receipts(self):
        return [read_object(path) for path in sorted(project_lead.inbox_dir(self.state, PID).glob("*.json"))]

    def assert_untouched(self):
        self.assertIsNone(projects.topic_project(self.state, TOPIC))
        self.assertNotIn(TOPIC, projects.read_record(self.state, PID).get("threads") or ())
        self.assertEqual(self.receipts(), [])
        self.assertEqual(self.marked, [])


class ProjectJoinTest(JoinCase):
    def test_an_ordinary_topic_joins_as_the_owners_and_the_lead_is_told(self):
        ack = self.run_op("op-j1")
        self.assertEqual((ack["state"], ack["message"]), ("done", "已收进专项「迁移账单」，负责人会看到"))
        found = projects.topic_project(self.state, TOPIC)
        self.assertEqual((found.id, found.role), (PID, projects.MEMBER))
        record = projects.read_record(self.state, PID)
        self.assertIn(TOPIC, record["threads"])
        self.assertEqual({k: record["joins"][-1][k] for k in ("topic", "by", "why")}, {"topic": TOPIC, "by": "owner", "why": web_ops.WEB_JOIN_WHY})
        [receipt] = self.receipts()
        self.assertEqual((receipt["kind"], receipt["thread"]), (project_members.JOINED, TOPIC))
        self.assertEqual(receipt["text"], "主人把话题「整理账单」归进了这个专项：在网页上收进来")
        self.assertEqual(self.marked, [(TOPIC, PID)])  # Its cards in Feishu say 已归进 · 移出.
        self.assertIn("主人收进", project_facts.join_lines(self.state, record)[0][0])

    def test_a_topic_already_in_the_project_says_so_and_does_nothing_more(self):
        self.run_op("op-j2")
        ack = self.run_op("op-j3")
        self.assertEqual((ack["state"], ack["message"]), ("done", "这个话题已经在专项「迁移账单」里了"))
        self.assertEqual(len(self.receipts()), 1)

    def test_a_topic_the_owner_took_out_before_he_may_take_in_himself(self):
        self.run_op("op-j4")
        self.assertTrue(project_members.leave_topic(self.state, PID, TOPIC))
        project_proposals.change_topic(self.state, TOPIC, lambda flags: flags.update(never_auto=True, left=[{"project": PID, "at": 1.0}]))
        ack = self.run_op("op-j5")
        self.assertEqual(ack["state"], "done", ack)
        self.assertEqual(projects.topic_project(self.state, TOPIC).id, PID)
        self.assertTrue(project_proposals.never_auto(self.state, TOPIC))  # 整理专项 still keeps it out of its own joins.
        self.assertEqual([r["kind"] for r in self.receipts()], [project_members.JOINED, project_members.LEFT, project_members.JOINED])

    def test_a_stopped_project_takes_it_in(self):
        projects.update(self.state, PID, lambda r: r.update(state=projects.PAUSED, state_reason=projects.OWNER_STOP))
        self.assertEqual(self.run_op("op-j6")["state"], "done")
        self.assertEqual(projects.topic_project(self.state, TOPIC).id, PID)


class RefusedTest(JoinCase):
    def assert_refused(self, ack, words):
        self.assertEqual(ack["state"], "failed", ack)
        self.assertIn(words, ack["message"])
        self.assert_untouched()

    def test_a_project_that_is_done(self):
        projects.update(self.state, PID, lambda r: r.update(state=projects.DONE))
        self.assert_refused(self.run_op("op-r1"), "专项「迁移账单」已经做完了，不能再收话题")

    def test_a_project_that_is_cancelled(self):
        projects.update(self.state, PID, lambda r: r.update(state=projects.CANCELLED))
        self.assert_refused(self.run_op("op-r2"), "专项「迁移账单」已经取消了，不能再收话题")

    def test_a_topic_of_another_project(self):
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="对账报表", goal="目标", project_id=OTHER_PID))
        write_topic(self.state, {"topic_id": TOPIC}, topic_id=TOPIC, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(OTHER_PID, projects.MEMBER))
        projects.add_member(self.state, OTHER_PID, TOPIC)
        ack = self.run_op("op-r3")
        self.assertEqual((ack["state"], ack["message"]), ("failed", "这个话题已经在专项「对账报表」里，网页上不能在专项之间移动"))
        self.assertEqual(projects.topic_project(self.state, TOPIC).id, OTHER_PID)
        self.assertNotIn(TOPIC, projects.read_record(self.state, PID).get("threads") or ())
        self.assertEqual(self.receipts(), [])

    def test_a_lead_the_butler_and_topics_not_his(self):
        self.assert_refused(self.run_op("op-r4", topic=LEAD), "这是专项「迁移账单」的负责人话题，不能收进专项")
        self.butler_topic()
        self.assert_refused(self.run_op("op-r5", topic=BUTLER), "管家的对话不能收进专项")
        self.assert_refused(self.run_op("op-r6", topic="e" * 32), "这个话题不认识")
        self.assert_refused(self.run_op("op-r7", topic=None), "没有话题编号")
        self.assert_refused(self.run_op("op-r8", project="nosuchproject1"), "这个专项不认识")
        write_topic(self.state, {"topic_id": TOPIC}, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", proxy=True)
        self.assert_refused(self.run_op("op-r9"), "代答话题不能收进专项")

    def test_only_the_owner(self):
        self.runtime.access.is_owner = lambda open_id: False
        self.assert_refused(self.run_op("op-r10"), "只有主人能把话题收进专项")

    def test_the_operation_is_known_to_the_page(self):
        self.assertIn("project_join", web_sync.KINDS)
        self.assertLessEqual(len("project_join"), 16)  # The page's outbox keeps kind in varchar(16).
        self.assertIn("owner", projects.JOIN_BY)
        self.assertEqual(read_object(topic_file(self.state, TOPIC)).get("project"), None)


if __name__ == "__main__":
    import unittest

    unittest.main()
