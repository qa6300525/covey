"""编号总账 (app/web/web_ledger.py): every number from 1 to the latest lands in exactly one row, and the kind of a topic is
read from its topic.json alone; the page gets the counts (app/web/web_sync.py push_ledger, data contract v98), and a topic it
holds that no pass takes any more is deleted even when no sent.json said the page had it (pass_once's sweep)."""
from __future__ import annotations

import datetime
import json
import unittest
from pathlib import Path
from unittest import mock

from support.records import state_dir, write_job, write_topic

from covey.app.web import web_ledger
from covey.app.web import web_sync as app_sync
from covey.app.web.web_ledger import TopicFacts
from covey.app.web.web_sync import WebSync
from covey.core import http_upstream, projects, web_sync
from covey.core.jobs import job_file
from covey.core.state import write_private_text

from test_web_sync import OTHER, T0, TOPIC, WebCase

OWNER = "oc_owner"
PID = "0123456789ab"


def fact(topic, number, kind=web_ledger.PRIVATE):
    return TopicFacts(topic, number, kind)


class CountTest(unittest.TestCase):
    def test_each_number_in_one_row_and_the_rows_add_up_to_the_latest(self):
        facts = [
            fact("board", 1), fact("old", 2), fact("archived", 3), fact("empty", 4), fact("lead", 5, web_ledger.LEAD),
            fact("group", 6, web_ledger.GROUP), fact("proxy", 7, web_ledger.PROXY), fact("lost", 8),
            fact("before", 0), fact("butler", 0, web_ledger.BUTLER), fact("later", 11),
        ]
        ledger = web_ledger.count(facts, 10, on_page={"board", "before", "butler", "lead"},
                                  in_directory={"old", "archived"},
                                  with_jobs={"board", "old", "archived", "lead", "group", "proxy", "lost", "before"})
        self.assertEqual(dict(ledger.rows), {
            "board": (1,), "archive": (2, 3), "lead": (5,), "empty": (4,), "outside": (6, 7), "unlisted": (8,),
            "missing": (9, 10)})
        self.assertEqual(ledger.total(), 10)  # T11 was made after the counter was read: the next count has it.
        self.assertEqual(dict(ledger.outside), {"group": 1, "proxy": 1})
        self.assertEqual(ledger.old_on_board, 1)  # The butler is on the page too, but no topic from before numbering.

    def test_a_number_two_topics_share_counts_once(self):
        ledger = web_ledger.count([fact("b", 1), fact("a", 1)], 1, on_page={"a"}, in_directory=set(), with_jobs=set())
        self.assertEqual(dict(ledger.rows)["board"], (1,))
        self.assertEqual(ledger.total(), 1)

    def test_the_item_carries_counts_only(self):
        ledger = web_ledger.count([fact("a", 1), fact("g", 2, web_ledger.ANSWER_ONLY)], 3, on_page={"a"},
                                  in_directory=set(), with_jobs={"a", "g"})
        self.assertEqual(ledger.as_item(), {
            "latest": 3, "rows": {"board": 1, "archive": 0, "lead": 0, "empty": 0, "outside": 1, "unlisted": 0, "missing": 1},
            "outside": {"answer_only": 1}, "old_on_board": 0})


class FactsTest(unittest.TestCase):
    def test_the_kind_comes_from_the_file_not_from_the_process(self):
        state = state_dir(self)
        lead = projects.lead_topic_id(OWNER, PID)
        write_topic(state, topic_id="a" * 64, chat_id=OWNER, topic_number=1)
        write_topic(state, topic_id="b" * 64, chat_id="oc_group", topic_number=2)
        write_topic(state, topic_id="c" * 64, chat_id="oc_other", topic_number=3, answer_only=True)
        write_topic(state, topic_id="d" * 64, chat_id="oc_contact", topic_number=4, proxy={"contact": "x"})
        write_topic(state, topic_id=lead, chat_id=OWNER, topic_number=5, project={"id": PID, "role": projects.LEAD})
        write_topic(state, topic_id="e" * 64, chat_id=OWNER, main_thread=True)
        write_topic(state, topic_id="f" * 64, chat_id=OWNER, project={"id": PID, "role": projects.LEAD})  # Not the lead id of its project.
        (Path(state) / "topics" / ("0" * 64)).mkdir(parents=True)  # A folder with no topic.json: nothing to count.
        facts = {topic: (each.number, each.kind) for topic, each in web_ledger.read_facts(state, OWNER).items()}
        self.assertEqual(facts, {
            "a" * 64: (1, web_ledger.PRIVATE), "b" * 64: (2, web_ledger.GROUP), "c" * 64: (3, web_ledger.ANSWER_ONLY),
            "d" * 64: (4, web_ledger.PROXY), lead: (5, web_ledger.LEAD), "e" * 64: (0, web_ledger.BUTLER),
            "f" * 64: (0, web_ledger.PRIVATE)})

    def test_a_topic_read_once_is_not_read_again(self):
        state = state_dir(self)
        write_topic(state, topic_id="a" * 64, chat_id=OWNER, topic_number=1)
        known = web_ledger.read_facts(state, OWNER)
        write_topic(state, topic_id="b" * 64, chat_id=OWNER, topic_number=2)
        with mock.patch.object(web_ledger, "read_object", wraps=web_ledger.read_object) as read:
            facts = web_ledger.read_facts(state, OWNER, known)
        self.assertEqual(sorted(facts), ["a" * 64, "b" * 64])
        self.assertEqual([Path(call.args[0]).parent.name for call in read.call_args_list], ["b" * 64])

    def test_take_tells_an_archived_topic_from_an_empty_one(self):
        state = state_dir(self)
        for letter, number in (("a", 1), ("b", 2), ("c", 3)):
            write_topic(state, topic_id=letter * 64, chat_id=OWNER, topic_number=number)
        (Path(state) / "topics" / "counter.json").write_text('{"next": 4}\n')
        write_job(state, "hot", topic_id="a" * 64, chat_id=OWNER)
        with mock.patch.object(web_ledger.job_archive, "archived_topic_ids", return_value={"b" * 64}):
            ledger, facts = web_ledger.take(state, OWNER, on_page={"a" * 64}, in_directory=set())
        self.assertEqual({row: numbers for row, numbers in ledger.rows if numbers},
                         {"board": (1,), "unlisted": (2,), "empty": (3,)})
        self.assertEqual(len(facts), 3)


class PageTest(WebCase):
    def fresh(self):
        sync = WebSync(self.runtime, self.env)
        sync.client.opener = http_upstream.opener(direct=True)
        return sync

    def age(self, topic, days=31):
        """The topic's only task last moved ``days`` before T0: out of the TOPIC_DAYS window."""
        path = job_file(self.state, f"k-{topic[:4]}")
        old = datetime.datetime.fromtimestamp(T0 - days * 86400, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        write_private_text(path, json.dumps({**json.loads(path.read_text()), "updated_at": old}))

    def ledgers(self):
        return [item["data"] for item in self.web.items("settings") if item["key"] == web_sync.LEDGER_KEY]

    def deleted(self):
        return [row["key"] for batch in self.web.upserts for row in batch["deleted"] if row["type"] == "topic"]

    def test_a_topic_the_page_kept_that_no_sent_json_knows_is_deleted_by_the_next_process(self):
        self.topic()
        self.topic(OTHER, number=8, title="对账")
        self.sync.push_once(T0)
        self.assertIn(OTHER, {item["key"] for item in self.web.items("topic")})
        self.age(OTHER)
        (self.state / "web" / "sent.json").unlink()  # Lost, or a day old: the next process cannot tell what the page has.
        again = self.fresh()
        for step in range(1, 4):
            again.push_once(T0 + step)
        self.assertIn(OTHER, self.deleted())
        self.assertNotIn(TOPIC, self.deleted())
        self.assertIn(TOPIC, {item["key"] for item in self.web.items("topic")})

    def test_the_page_gets_the_counts_once_they_move_and_an_older_page_none(self):
        self.topic()
        self.topic(OTHER, number=8, title="对账")
        (self.state / "topics" / "counter.json").write_text('{"next": 9}\n')
        self.web.contract = web_sync.LEDGER_FROM - 1
        self.sync = self.fresh()
        for step in range(3):
            self.sync.push_once(T0 + step)
        self.assertEqual(self.ledgers(), [], "an older page refuses the key: nothing sent")
        self.web.contract = web_sync.LEDGER_FROM
        self.sync = self.fresh()
        for step in range(3, 6):
            self.sync.push_once(T0 + step)
        found = self.ledgers()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["latest"], 8)
        self.assertEqual(found[0]["rows"]["board"], 2)
        self.assertEqual(found[0]["rows"]["missing"], 6)
        self.assertEqual(sum(found[0]["rows"].values()), 8)
        for step in range(6, 9):
            self.sync.push_once(T0 + step + app_sync.LEDGER_SECONDS)
        self.assertEqual(len(self.ledgers()), 1, "nothing moved: not pushed again")

    def test_hundreds_of_deletions_go_in_batches_the_page_takes(self):
        self.topic()
        self.sync.push_once(T0)
        before = len(self.web.upserts)
        with mock.patch.object(web_sync, "BATCH_ITEMS", 2):
            self.sync.post_deletions([(0, [{"type": "topic", "key": key * 32} for key in "efg"])], False)
        self.assertEqual([len(batch["deleted"]) for batch in self.web.upserts[before:]], [2, 1])


if __name__ == "__main__":
    unittest.main()
