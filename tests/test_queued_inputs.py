"""Editable queued user inputs (core/queued_inputs.py + app/web_ops.py): Codex-style queued messages."""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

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

    def test_edit_resend_truncates_history_clears_queue_retires_question_and_prunes_stale_turns(self):
        self.topic(status="done", lines=(
            ("user", "第一句"),
            ("assistant", "第一答"),
            ("user", "第二句"),
            ("assistant", "第二答"),
        ))
        self.question()
        queued_inputs.enqueue_item(self.state, TOPIC, "q-old-1", "旧轨迹排队")
        self.sync.push_once(1795750000.0)
        self.runtime.access.is_owner = lambda uid: True
        self.web.outbox.append({
            "seq": 1, "op_id": "op-edit-1", "kind": "edit_resend", "topic_key": TOPIC,
            "project_key": "", "payload": {"seq": 1, "text": "修改后的第一句"},
        })
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        # Queued inputs from discarded trajectory are cleared and open question is cancelled.
        self.assertEqual(queued_inputs.list_items(self.state, TOPIC), [])
        # Stale turns > seq=1 were pruned via /sync/upsert deleted payload.
        deleted = [d for batch in self.web.upserts for d in batch.get("deleted", [])]
        deleted_keys = {d["key"] for d in deleted if d["type"] == "turn"}
        self.assertTrue({f"{TOPIC}:2", f"{TOPIC}:3", f"{TOPIC}:4"}.issubset(deleted_keys))
        self.assertEqual(self.app.queued[-1][2], "修改后的第一句")


class EditResendHistoryTest(WebCase):
    """T86 体检第 3 条: edit_resend wrote the archived rows back into history.jsonl (the archive kept: read twice from then
    on), dropped the rows of other kinds and put an empty line between every two."""

    def setUp(self):
        super().setUp()
        import gzip
        self.topic(status="done", lines=(("user", "第三句"), ("assistant", "第三答"), ("user", "第四句"), ("assistant", "第四答")))
        self.hist = self.state / "topics" / TOPIC / "history.jsonl"
        archive = self.hist.parent / "history.jsonl.archive"
        archive.mkdir()
        old = [{"time": "2026-11-20T10:00:00+08:00", "role": "user", "content": "第一句"},
               {"time": "2026-11-20T10:01:00+08:00", "role": "assistant", "content": "第一答"},
               {"time": "2026-11-20T10:02:00+08:00", "role": "user", "content": "第二句"},
               {"time": "2026-11-20T10:03:00+08:00", "role": "assistant", "content": "第二答"}]
        with gzip.open(archive / "0001.jsonl.gz", "wt", encoding="utf-8") as handle:
            handle.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in old)
        lines = self.hist.read_text(encoding="utf-8").splitlines(keepends=True)
        marker = json.dumps({"time": "2026-11-21T09:00:00+08:00", "type": "session_resume", "role": "system"}) + "\n"
        self.hist.write_text(marker + "".join(lines), encoding="utf-8")
        self.runtime.access.is_owner = lambda uid: True

    def edit(self, seq, text="改过的第四句", op="op-edit-h"):
        self.web.outbox.append({"seq": len(self.web.outbox) + 1, "op_id": op, "kind": "edit_resend", "topic_key": TOPIC,
                                "project_key": "", "payload": {"seq": seq, "text": text}})
        self.sync.inbox_once()
        return self.web.acks[-1]

    def chat_rows(self):
        from covey.core.history_storage import history_lines
        rows = [json.loads(line) for line in history_lines(self.hist) if line.strip()]
        return [(row["role"], row["content"]) for row in rows if row.get("role") in ("user", "assistant")]

    def test_the_cut_keeps_the_archive_once_and_the_main_files_rows_as_written(self):
        self.assertEqual(self.edit(7)["state"], "done")  # The 4th question: 2 archived turns, then 第三句 第三答 第四句.
        self.assertEqual(self.chat_rows(), [("user", "第一句"), ("assistant", "第一答"), ("user", "第二句"),
                                            ("assistant", "第二答"), ("user", "第三句"), ("assistant", "第三答"),
                                            ("user", "改过的第四句")])
        text = self.hist.read_text(encoding="utf-8")
        self.assertNotIn("\n\n", text)
        self.assertNotIn("第一句", text)  # Still in the archive alone.
        self.assertIn("session_resume", text)  # A row of another kind before the cut stays.
        self.assertEqual(self.app.queued[-1][2], "改过的第四句")

    def test_an_answer_is_not_edited_and_nothing_is_cut(self):
        before = self.hist.read_text(encoding="utf-8")
        self.assertEqual(self.edit(8)["state"], "failed")
        self.assertEqual(self.hist.read_text(encoding="utf-8"), before)

    def test_an_archived_question_is_not_cut_into(self):
        before = self.hist.read_text(encoding="utf-8")
        ack = self.edit(3)
        self.assertEqual(ack["state"], "failed")
        self.assertIn("归档", ack["message"])
        self.assertEqual(self.hist.read_text(encoding="utf-8"), before)

    def test_edit_resend_clears_rollover_compact_pi_pointer_and_future_gist_and_topic_memory(self):
        from covey.core import topic_gist, topic_memory
        from covey.core.state import epoch_seconds, write_json

        tdir = self.hist.parent
        # Determine cutoff_time from the kept row just before seq=7 (第三答).
        rows = [json.loads(line) for line in self.hist.read_text(encoding="utf-8").splitlines() if line.strip()]
        kept_ts = epoch_seconds(rows[2]["time"])  # 第三答
        self.assertIsNotNone(kept_ts)
        write_json(tdir / "handoff" / "rollover.json", {"version": 1, "at": kept_ts + 50, "context_tokens": 250000})
        write_json(tdir / "compact-next.json", {"version": 1, "at": kept_ts + 50})
        (tdir / "pi_session_id").write_text("pi-old-session\n", encoding="utf-8")
        topic_gist.save(self.state, TOPIC, {"essence": "未来轮次产生的要点"}, now=kept_ts + 100)
        topic_memory.add(self.state, TOPIC, "早期保留的约定", now=kept_ts - 10)
        topic_memory.add(self.state, TOPIC, "未来轮次产生的记忆", now=kept_ts + 100)

        self.assertEqual(self.edit(7)["state"], "done")
        self.assertFalse((tdir / "handoff" / "rollover.json").exists())
        self.assertFalse((tdir / "compact-next.json").exists())
        self.assertFalse((tdir / "pi_session_id").exists())
        self.assertEqual(topic_gist.read(self.state, TOPIC), {})
        live_texts = [m["text"] for m in topic_memory.live(self.state, TOPIC)]
        self.assertEqual(live_texts, ["早期保留的约定"])


class QueuedInputFailureTest(WebCase):
    """A queued input that makes no task is never lost, never sent twice, and is not retried forever."""

    def setUp(self):
        super().setUp()
        self.topic(status="done")
        queued_inputs.enqueue_item(self.state, TOPIC, "q-a", "第一条", now=100.0)
        queued_inputs.enqueue_item(self.state, TOPIC, "q-b", "第二条", now=101.0)
        self.calls = 0
        # No wait between the tries here; test_a_failed_item_waits_before_its_next_try has the waits.
        waits = mock.patch.object(queued_inputs, "RETRY_SECONDS", (0, 0))
        waits.start()
        self.addCleanup(waits.stop)

    def fail_with(self, outcome):
        """enqueue_chat_job raises ``outcome`` (an exception) or returns it, counting the calls."""
        def enqueue(ctx, content, chat, message, **fields):
            self.calls += 1
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        self.app.submission.enqueue_chat_job = enqueue

    def succeed(self):
        self.app.submission.enqueue_chat_job = self.app.enqueue

    def drain(self):
        return self.sync.ops.drain_queued_inputs(self.state, CHAT)

    def history_rows(self, message):
        path = self.state / "topics" / TOPIC / "history.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [r for r in rows if r.get("message_id") == message]

    def test_a_raise_puts_the_item_back_at_the_head_unchanged(self):
        self.fail_with(RuntimeError("boom"))
        self.assertEqual(self.drain(), [])
        items = queued_inputs.list_items(self.state, TOPIC)
        self.assertEqual([i["id"] for i in items], ["q-a", "q-b"])
        head = items[0]
        self.assertEqual((head["text"], head["created_at"], head["updated_at"]), ("第一条", 100.0, 100.0))
        self.assertEqual((head["attempts"], head["last_error"]), (1, "RuntimeError"))
        self.assertEqual(len([line for line in self.logs if "item=q-a failed (1/3)" in line]), 1)

    def test_a_topic_mismatch_keeps_the_item(self):
        self.app.submission.event_context = lambda base, event: SimpleNamespace(
            state_dir=self.state, topic_id="other", history_path=self.state / "other.jsonl")
        self.assertEqual(self.drain(), [])
        self.assertEqual(self.app.queued, [])
        head = queued_inputs.list_items(self.state, TOPIC)[0]
        self.assertEqual((head["id"], head["attempts"], head["last_error"]), ("q-a", 1, "话题对不上"))

    def test_success_after_a_failure_submits_once_with_one_history_row(self):
        self.fail_with(RuntimeError("boom"))  # enqueue_chat_job failed after the history row was written.
        self.drain()
        self.assertEqual(len(self.history_rows("web-q-a")), 1)
        self.assertEqual(queued_inputs.list_items(self.state, TOPIC)[0]["attempts"], 1)
        self.succeed()
        self.assertEqual(self.drain(), [TOPIC])
        self.assertEqual(self.app.queued, [(TOPIC, "web-q-a", "第一条")])
        self.assertEqual(len(self.history_rows("web-q-a")), 1)
        self.assertEqual([i["id"] for i in queued_inputs.list_items(self.state, TOPIC)], ["q-b"])

    def test_a_raise_after_the_task_was_registered_does_not_put_it_back(self):
        def enqueue(ctx, content, chat, message, **fields):
            self.jobs[TOPIC] = [SimpleNamespace(job_id=9, message_id=message)]
            raise RuntimeError("card failed")
        self.app.submission.enqueue_chat_job = enqueue
        self.assertEqual(self.drain(), [TOPIC])
        self.assertEqual([i["id"] for i in queued_inputs.list_items(self.state, TOPIC)], ["q-b"])

    def test_three_failures_stop_the_auto_drain_but_keep_the_item(self):
        self.fail_with(RuntimeError("boom"))
        for _ in range(5):
            self.drain()
        self.assertEqual(self.calls, 3)
        items = queued_inputs.list_items(self.state, TOPIC)
        self.assertEqual([i["id"] for i in items], ["q-a", "q-b"])
        self.assertTrue(queued_inputs.stuck(items[0]))
        self.assertEqual(len([line for line in self.logs if "item=q-a failed" in line]), 3)
        self.assertEqual(len([line for line in self.logs if "paused" in line]), 1)
        self.assertEqual(len(self.history_rows("web-q-a")), 1)
        # The page still shows it, without the new fields; an edit lets the auto-drain try it again.
        self.assertEqual(set(queued_inputs.web_view(items)[0]), {"id", "text", "created_at", "updated_at"})
        queued_inputs.update_item(self.state, TOPIC, "q-a", "第一条改过")
        self.assertEqual(queued_inputs.attempts_of(queued_inputs.list_items(self.state, TOPIC)[0]), 0)
        self.succeed()
        self.assertEqual(self.drain(), [TOPIC])
        self.assertEqual(self.app.queued, [(TOPIC, "web-q-a", "第一条改过")])

    def test_a_failed_item_waits_before_its_next_try(self):
        self.fail_with(RuntimeError("boom"))
        with mock.patch.object(queued_inputs, "RETRY_SECONDS", (15, 60)):
            for _ in range(4):
                self.drain()
            self.assertEqual(self.calls, 1)  # The passes right after the failure leave it alone.
            head = queued_inputs.list_items(self.state, TOPIC)[0]
            self.assertEqual((head["id"], head["attempts"]), ("q-a", 1))
            failed = head["last_failed_at"]
            self.assertTrue(queued_inputs.waiting(head, now=failed + 14))
            self.assertFalse(queued_inputs.waiting(head, now=failed + 15))
            self.assertIsNone(queued_inputs.pop_head(self.state, TOPIC, skip_stuck=True, now=failed + 14))
            self.assertEqual(queued_inputs.pop_head(self.state, TOPIC, skip_stuck=True, now=failed + 15)["id"], "q-a")

    def test_a_refused_submission_is_not_tried_again_by_itself(self):
        self.fail_with(None)  # enqueue_chat_job made no task and has told the owner why.
        for _ in range(4):
            self.drain()
        self.assertEqual(self.calls, 1)
        items = queued_inputs.list_items(self.state, TOPIC)
        self.assertEqual([i["id"] for i in items], ["q-a", "q-b"])
        self.assertTrue(queued_inputs.stuck(items[0]))
        self.assertEqual(len([line for line in self.logs if "paused" in line]), 1)

    def test_a_failed_steer_puts_the_item_back_where_it_was(self):
        queued_inputs.enqueue_item(self.state, TOPIC, "q-c", "第三条", now=102.0)
        self.jobs[TOPIC] = [SimpleNamespace(job_id=7)]  # A turn runs: the auto-drain holds.

        def broken(state, chat, row, payload):
            raise ValueError("这个话题现在不能收话")
        self.sync.ops.say = broken
        before = queued_inputs.list_items(self.state, TOPIC)
        self.web.op("queue_steer", 1, "op-s1", TOPIC, item_id="q-b")
        self.sync.inbox_once()
        self.assertNotEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(queued_inputs.list_items(self.state, TOPIC), before)

    def test_an_old_file_without_the_new_fields_reads_and_drains(self):
        path = queued_inputs.queue_path(self.state, TOPIC)
        path.write_text(json.dumps([{"id": "q-old", "text": "旧格式", "created_at": 5, "updated_at": 5}]), encoding="utf-8")
        items = queued_inputs.list_items(self.state, TOPIC)
        self.assertEqual(queued_inputs.attempts_of(items[0]), 0)
        self.assertFalse(queued_inputs.stuck(items[0]))
        self.assertEqual(self.drain(), [TOPIC])
        self.assertEqual(self.app.queued, [(TOPIC, "web-q-old", "旧格式")])

    def test_an_unreadable_file_is_set_aside_not_overwritten(self):
        path = queued_inputs.queue_path(self.state, TOPIC)
        path.write_text("[{broken", encoding="utf-8")
        queued_inputs.take_corrupt()
        self.assertEqual(queued_inputs.list_items(self.state, TOPIC), [])
        kept = list(path.parent.glob("queued-inputs.json.corrupt-*"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), "[{broken")
        queued_inputs.enqueue_item(self.state, TOPIC, "q-new", "新的一条")
        self.assertEqual([i["id"] for i in queued_inputs.list_items(self.state, TOPIC)], ["q-new"])
        self.assertEqual(kept[0].read_text(encoding="utf-8"), "[{broken")
        self.assertEqual(queued_inputs.take_corrupt(), kept)
        self.assertEqual(queued_inputs.take_corrupt(), [])


class SubagentsHoldTheQueueTest(WebCase):
    """While only a topic's @-model subagents run, what the owner says waits for their handover (第 17 条, v37)."""

    def setUp(self):
        super().setUp()
        from covey.app import invited_subagents

        self.mc = invited_subagents
        for table in (invited_subagents._TOPIC_SUBAGENTS, invited_subagents._TOPIC_BATCHES):
            patch = mock.patch.dict(table, {}, clear=True)
            patch.start()
            self.addCleanup(patch.stop)
        self.topic(status="done")  # The main model's last turn ended; nothing of it is queued or runs.

    def running(self):
        self.mc._TOPIC_SUBAGENTS[TOPIC] = {"at-op-1"}
        self.mc._TOPIC_BATCHES[TOPIC] = 1

    def test_say_is_queued_not_a_turn_beside_the_subagents(self):
        self.running()
        self.web.op("say", 1, "op-s1", TOPIC, text="顺便把文档也改了")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertIn("子 Agent 还在做，已加入待发队列", self.web.acks[-1]["message"])
        self.assertEqual(self.app.queued, [])
        self.assertEqual([(i["id"], i["text"]) for i in queued_inputs.list_items(self.state, TOPIC)],
                         [("q-op-s1", "顺便把文档也改了")])

    def test_say_with_now_and_send_now_start_a_turn(self):
        self.running()
        self.web.op("say", 1, "op-n1", TOPIC, text="现在就做", now=True)
        self.sync.inbox_once()
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-n1", "现在就做")])
        queued_inputs.enqueue_item(self.state, TOPIC, "q-wait", "排着的")
        self.web.op("queue_steer", 2, "op-n2", TOPIC, item_id="q-wait")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(self.app.queued[-1], (TOPIC, "web-op-n2", "排着的"))  # Not queued again behind the handover.
        self.assertEqual(queued_inputs.list_items(self.state, TOPIC), [])

    def test_the_queue_waits_for_the_handover_then_drains(self):
        queued_inputs.enqueue_item(self.state, TOPIC, "q-1", "等交接后再发")
        self.running()
        self.sync.inbox_once()
        self.assertEqual(self.app.queued, [])  # A subagent runs.
        self.mc._TOPIC_SUBAGENTS.clear()  # It ended; its batch waits up to HANDOFF_GRACE before the handover.
        self.sync.inbox_once()
        self.assertEqual(self.app.queued, [])
        self.mc._batch_ended(TOPIC)  # Handed over (or all were stopped and there was none to make).
        self.assertFalse(self.mc.holds_queue(TOPIC))
        self.sync.inbox_once()
        self.assertEqual(self.app.queued, [(TOPIC, "web-q-1", "等交接后再发")])

    def test_the_topic_says_only_its_subagents_run(self):
        from covey.core import subagents as core_subagents
        from test_web_sync import T0

        core_subagents.save_invited_subagent(self.state, {
            "thread_id": "at-op-1", "topic_id": TOPIC, "name": "@Gemini", "status": "running", "started_at": int(T0),
            "last_activity_at": int(T0), "ended_at": 0, "time_limit": 900, "source": "invited"}, [])

        def topic_now():
            self.web.upserts.clear()
            self.sync.collector.touch(TOPIC)
            self.sync.push_once(T0 + len(self.web.acks) + 1)
            return next(each["data"] for each in self.web.items("topic") if each["key"] == TOPIC)

        self.running()
        data = topic_now()
        self.assertEqual((data["tone"], data["state"], data["subagents_live"], data.get("subagents_only")),
                         ("running", "在做", 1, True))
        self.assertEqual(data["subagents"][0]["time_limit"], 900)

        self.question()  # 等你 comes first.
        data = topic_now()
        self.assertEqual((data["tone"], data["subagents_live"]), ("waiting", 1))
        self.assertNotIn("subagents_only", data)

    def test_a_running_main_turn_takes_the_say_as_before(self):
        self.running()
        self.jobs[TOPIC] = [SimpleNamespace(job_id=7)]
        self.web.op("say", 1, "op-r1", TOPIC, text="补一句")
        self.sync.inbox_once()
        self.assertEqual(self.app.steered, [(7, "web-op-r1", "补一句")])
        self.assertEqual(queued_inputs.list_items(self.state, TOPIC), [])


if __name__ == "__main__":
    unittest.main()
