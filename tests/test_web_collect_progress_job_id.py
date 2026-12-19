"""Tests for FEAT-024: web_collect emits optional progress.job_id for running/stopping turns and handover."""
import unittest

from tests.test_web_sync import CHAT, T0, TOPIC, WebCase, write_job


class WebCollectProgressJobIdTest(WebCase):
    def by(self):
        return {(item["type"], item["key"]): item["data"] for item in self.web.items()}

    def test_progress_carries_job_id_across_stop_and_queued_handover(self):
        """When a stopping task hands over immediately to a queued task, the topic stays running while
        progress.job_id advances and progress.stopping clears for the new job."""
        self.topic(status="running", lines=(("user", "做一下"),))
        self.sync.push_once(T0)
        prog_initial = self.by()[("topic", TOPIC)]["progress"]
        self.assertEqual(prog_initial["job_id"], 7)
        self.assertNotIn("stopping", prog_initial)

        write_job(self.state, f"k-{TOPIC[:4]}", status="cancel_requested", cancel_requested_by="web")
        self.sync.collector.touch(TOPIC)
        self.sync.push_once(T0 + 1)
        prog_stopping = self.by()[("topic", TOPIC)]["progress"]
        self.assertEqual((prog_stopping["job_id"], prog_stopping.get("stopping")), (7, True))

        write_job(self.state, f"k-{TOPIC[:4]}", status="cancelled")
        write_job(self.state, "k-next", topic_id=TOPIC, chat_id=CHAT, job_id=8, status="running", model="opus")
        self.sync.collector.touch(TOPIC)
        self.sync.push_once(T0 + 2)
        topic = self.by()[("topic", TOPIC)]
        self.assertEqual((topic["tone"], topic["progress"]["job_id"], topic["progress"].get("stopping")),
                         ("running", 8, None))

    def test_progress_omits_job_id_for_non_positive_or_non_int_values(self):
        """Valid positive int job_id is emitted, while malformed or non-positive values are omitted."""
        self.topic(status="running", lines=(("user", "做一下"),))
        self.sync.push_once(T0)
        self.assertEqual(self.by()[("topic", TOPIC)]["progress"]["job_id"], 7)
        for bad in ("7", 0, -3, True, None):
            self.topic(status="running", lines=(("user", "做一下"),))
            write_job(self.state, f"k-{TOPIC[:4]}", job_id=bad)
            self.sync.collector.touch(TOPIC)
            self.sync.push_once(T0 + 10)
            self.assertNotIn("job_id", self.by()[("topic", TOPIC)]["progress"], f"bad job_id={bad!r}")


if __name__ == "__main__":
    unittest.main()
