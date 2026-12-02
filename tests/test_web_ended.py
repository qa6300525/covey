"""终结 on the web page's 看板 (core/web_ended.py): an ended topic holds until a newer task."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from covey.core import web_ended
from covey.core.jobs import upsert_job_record


class WebEndedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    def job(self, number, topic="a" * 32, chat="oc_chat"):
        upsert_job_record(self.state, f"m{number}", job_id=number, topic_id=topic, chat_id=chat, status="failed")

    def test_an_end_holds_until_a_newer_task_and_is_per_chat(self):
        topic = "a" * 32
        self.job(7)
        web_ended.mark(self.state, "oc_chat", topic, time.time())
        self.assertEqual(web_ended.entry(self.state, "oc_chat", topic)["job"], 7)
        self.assertTrue(web_ended.holds(web_ended.entry(self.state, "oc_chat", topic), {"job_id": 7}))
        self.assertIn(topic, web_ended.active(self.state, "oc_chat"))
        self.assertEqual(web_ended.active(self.state, "oc_other"), {})
        self.job(8)  # The owner's next word, or a retry: the topic is back.
        self.assertFalse(web_ended.holds(web_ended.entry(self.state, "oc_chat", topic), {"job_id": 8}))
        self.assertNotIn(topic, web_ended.active(self.state, "oc_chat"))

    def test_only_a_stop_a_stuck_turn_or_a_result_ends(self):
        self.assertEqual(web_ended.ENDABLE, {"stopped", "stuck", "result"})
        self.assertFalse(web_ended.holds({}, {"job_id": 1}))


if __name__ == "__main__":
    unittest.main()
