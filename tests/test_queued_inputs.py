"""Editable queued user inputs (core/queued_inputs.py + app/web_ops.py): Codex-style queued messages."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from covey.core import queued_inputs
from test_web_sync import CHAT, TOPIC, WebCase


class QueuedInputsTest(WebCase):
    def test_queue_while_running_is_editable_removable_steerable_and_auto_drains(self):
        self.topic(status="running")
        running = SimpleNamespace(job_id=7)
        self.jobs[TOPIC] = [running]
        stages = {7: "running"}
        self.app.steering.steer_stage = lambda job: stages[job.job_id]

        # 1. Enqueue two messages while running -> persisted in queued-inputs, NOT yet in history or job queue.
        self.web.op("say", 1, "op-q1", TOPIC, text="第一条排队消息", queue=True)
        self.web.op("say", 2, "op-q2", TOPIC, text="第二条排队消息", queue=True)
        self.sync.inbox_once()
        self.assertEqual([r["state"] for r in self.web.acks[:2]], ["done", "done"])
        self.assertEqual(self.app.queued, [])
        self.assertEqual(self.app.steered, [])
        items = queued_inputs.list_items(self.state, TOPIC)
        self.assertEqual([(i["id"], i["text"]) for i in items], [("q-op-q1", "第一条排队消息"), ("q-op-q2", "第二条排队消息")])

        # 2. Edit first item before it runs.
        self.web.op("queue_edit", 3, "op-q3", TOPIC, item_id="q-op-q1", text="第一条修改后的内容")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(queued_inputs.list_items(self.state, TOPIC)[0]["text"], "第一条修改后的内容")

        # 3. Steer second item immediately into the running job.
        self.web.op("queue_steer", 4, "op-q4", TOPIC, item_id="q-op-q2")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(self.app.steered, [(7, "web-op-q4", "第二条排队消息")])
        self.assertEqual([i["id"] for i in queued_inputs.list_items(self.state, TOPIC)], ["q-op-q1"])

        # 4. Add a third item and delete it.
        self.web.op("say", 5, "op-q5", TOPIC, text="不想发了", queue=True)
        self.web.op("queue_remove", 6, "op-q6", TOPIC, item_id="q-op-q5")
        self.sync.inbox_once()
        self.assertEqual([i["id"] for i in queued_inputs.list_items(self.state, TOPIC)], ["q-op-q1"])

        # 5. Once running job finishes normally (status="done"), inbox_once auto-drains the head item.
        self.jobs[TOPIC] = []
        self.topic(status="done")
        self.sync.inbox_once()
        self.assertEqual(queued_inputs.list_items(self.state, TOPIC), [])
        self.assertEqual(self.app.queued, [(TOPIC, "web-q-op-q1", "第一条修改后的内容")])

    def test_auto_drain_holds_when_topic_waits_for_owner_answer_or_was_stopped_by_owner(self):
        self.topic(status="waiting_user")
        self.question()
        queued_inputs.enqueue_item(self.state, TOPIC, "q-hold-1", "等答完再发")
        self.sync.inbox_once()
        self.assertEqual([i["id"] for i in queued_inputs.list_items(self.state, TOPIC)], ["q-hold-1"])
        self.assertEqual(self.app.queued, [])

        # Owner-stopped turn also pauses auto-drain so queued items stay safely editable.
        from covey.core.jobs import upsert_job_record
        (self.state / "questions").mkdir(exist_ok=True)
        for p in (self.state / "questions").glob("*.json"):
            p.unlink()
        upsert_job_record(self.state, f"k-{TOPIC[:4]}", status="cancelled", cancel_requested_by="web")
        self.sync.inbox_once()
        self.assertEqual([i["id"] for i in queued_inputs.list_items(self.state, TOPIC)], ["q-hold-1"])
        self.assertEqual(self.app.queued, [])


if __name__ == "__main__":
    unittest.main()
