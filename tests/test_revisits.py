"""到点回来看 (COVEY_REVISIT=1, app/revisits.py, core/revisits.py): a topic ends its turn with ``revisit`` in its checkpoint
and the Bridge queues one turn of it at that time; a look that found nothing new is not told; the owner sees and takes
back what waits on the 看板. Before T604 a topic that waited on CI or a training could only poll inside one turn, holding
a slot the whole time. Off, nothing of it runs."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context, make_job
from support.records import state_dir, write_topic
from support.world import UnifiedCase
from covey.app import revisits
from covey.app.runs import Runs
from covey.app.turn_delivery import TurnDelivery
from covey.app.web_collect import later_and_drafts
from covey.cards.board import REVISIT_KIND, board_card
from covey.core import projects
from covey.core import revisits as records
from covey.core.board_read import ended_at
from covey.core.jobs import find_job_record, job_key, upsert_job_record
from covey.core.state import write_json
from covey.core.topic_seen import read_seen, record_reads
from covey.core.topics import set_topic_project

ON = {records.SWITCH: "1"}
MINUTE = 60


class RecordTest(unittest.TestCase):
    def test_the_field_is_read_within_bounds_and_anything_else_is_none(self):
        self.assertEqual(records.wanted({"revisit": {"minutes": 30, "look": " 看 CI\n#12 "}}),
                         {"minutes": 30.0, "look": "看 CI #12"})
        self.assertEqual(records.wanted({"revisit": {"minutes": "45"}}), {"minutes": 45.0, "look": ""})
        self.assertEqual(records.wanted({"revisit": {"minutes": 0.5}})["minutes"], records.MIN_MINUTES)
        self.assertEqual(records.wanted({"revisit": {"minutes": 10 ** 6}})["minutes"], records.MAX_MINUTES)
        for bad in ({}, {"revisit": 30}, {"revisit": {"minutes": True}}, {"revisit": {"minutes": "soon"}},
                    {"revisit": {"look": "x"}}, {"revisit": {"minutes": float("nan")}}, None):
            self.assertIsNone(records.wanted(bad), bad)
        self.assertTrue(records.unchanged({"unchanged": True}))
        self.assertFalse(records.unchanged({"unchanged": "true"}))
        # Optional external-task progress (string or {done, total, label?}) is cleaned and bounded.
        self.assertEqual(records.wanted({"revisit": {"minutes": 10, "look": "看评测", "progress": "  34/77 \n 已过半  "}}),
                         {"minutes": 10.0, "look": "看评测", "progress": "34/77 已过半"})
        self.assertEqual(records.wanted({"revisit": {"minutes": 10, "progress": {"done": 34, "total": 77, "label": " 评测 "}}}),
                         {"minutes": 10.0, "look": "", "progress": {"done": 34, "total": 77, "label": "评测"}})
        self.assertEqual(len(records.wanted({"revisit": {"minutes": 10, "progress": "x" * 200}})["progress"]), records.PROGRESS_CHARS)
        for bad_prog in ("   ", 123, True, {"done": -1, "total": 10}, {"done": 1, "total": 0}, {"done": True, "total": 5}, {"done": float("nan"), "total": 5}, {"done": 10 ** 309, "total": 100}, {"done": 1, "total": 10 ** 309}):
            self.assertNotIn("progress", records.wanted({"revisit": {"minutes": 10, "progress": bad_prog}}), bad_prog)
        self.assertIn("revisit.progress", revisits.REVISIT_RULE)

    def test_common_duration_time_and_look_aliases_are_accepted(self):
        # T231 job #9723 shape: after_seconds + reason.
        self.assertEqual(
            records.wanted({"revisit": {"after_seconds": 900, "reason": " 检查 Sandbox 2.0\n和编码集 "}}),
            {"minutes": 15.0, "look": "检查 Sandbox 2.0 和编码集"},
        )
        self.assertEqual(
            records.wanted({"revisit": {"after_secs": 360, "what": "补跑收尾", "progress": {"done": 3, "total": 4}}}),
            {"minutes": 6.0, "look": "补跑收尾", "progress": {"done": 3, "total": 4}},
        )
        self.assertEqual(records.wanted({"revisit": {"after_minutes": 20, "check": "核验终态"}}),
                         {"minutes": 20.0, "look": "核验终态"})
        self.assertEqual(records.wanted({"revisit": {"in_minutes": 5, "note": "看四箱"}}),
                         {"minutes": 5.0, "look": "看四箱"})
        self.assertEqual(records.wanted({"revisit": {"minutes": 10, "look": "优先看这个", "reason": "忽略这个"}}),
                         {"minutes": 10.0, "look": "优先看这个"})
        # ISO-8601 absolute timestamps (at / after / due_at) and epoch timestamps.
        # 2026-12-21T21:00:00+08:00 == 1797858000.0
        base = 1797858000.0
        self.assertEqual(
            records.wanted({"revisit": {"at": "2026-12-21T21:15:00+08:00", "reason": "看聚合"}}, now=base),
            {"minutes": 15.0, "look": "看聚合"},
        )
        self.assertEqual(
            records.wanted({"revisit": {"after": "2026-12-21T13:12:00Z", "what": "看节点"}}, now=base),
            {"minutes": 12.0, "look": "看节点"},
        )
        self.assertEqual(
            records.wanted({"revisit": {"at": base + 600, "reason": "epoch秒"}}, now=base),
            {"minutes": 10.0, "look": "epoch秒"},
        )
        # Past ISO time clamps to MIN_MINUTES rather than being silently dropped.
        self.assertEqual(
            records.wanted({"revisit": {"at": "2026-12-21T20:59:30+08:00", "reason": "刚过点"}}, now=base)["minutes"],
            records.MIN_MINUTES,
        )
        # Invalid or ambiguous alias values remain None.
        for bad in (
            {"revisit": {"after_seconds": True}},
            {"revisit": {"after_seconds": "soon"}},
            {"revisit": {"minutes": "soon", "after_seconds": 600}},
            {"revisit": {"after": 15}},  # Bare number under 'after' is ambiguous (seconds vs minutes).
            {"revisit": {"at": "tomorrow"}},
            {"revisit": {"at": 15}},  # Not an epoch timestamp.
        ):
            self.assertIsNone(records.wanted(bad, now=base), bad)

    def test_trigger_now_pulls_matching_pending_forward_and_guards_set_at_and_state(self):
        state = state_dir(self)
        first = records.change(state, "t1", lambda _: records.armed(
            "t1", "chat", {"minutes": 30, "look": "看训练", "progress": {"done": 12, "total": 50}}, by="k1", round_=2, now=100.0))
        self.assertEqual(first["progress"], {"done": 12, "total": 50})
        self.assertFalse(records.trigger_now(state, "t1", 99.0, now=120.0))  # Mismatched set_at.
        self.assertEqual(records.read(state, "t1")["due_at"], 1900.0)
        woken = []
        fake_revisits = SimpleNamespace(wake=lambda: woken.append(True))
        self.assertTrue(revisits.trigger_now(state, "t1", 100.0, now=120.0, revisits=fake_revisits))
        self.assertEqual(records.read(state, "t1")["due_at"], 120.0)
        self.assertEqual(woken, [True])
        # Already FIRED is not touched.
        records.change(state, "t1", lambda data: {**data, "state": records.FIRED})
        self.assertFalse(records.trigger_now(state, "t1", 100.0, now=130.0))
        # Cancelled record is not touched.
        records.cancel(state, "t1", 100.0)
        self.assertFalse(records.trigger_now(state, "t1", 100.0, now=140.0))

    def test_one_record_a_topic_the_owner_takes_back_only_the_one_he_saw(self):
        state = state_dir(self)
        first = records.change(state, "t1", lambda _: records.armed("t1", "chat", {"minutes": 5, "look": ""}, by="k1",
                                                                     round_=1, now=100.0))
        self.assertEqual((first["due_at"], first["state"]), (400.0, records.PENDING))
        records.change(state, "t1", lambda _: records.armed("t1", "chat", {"minutes": 9, "look": ""}, by="k2", round_=1,
                                                            now=200.0))
        self.assertFalse(records.cancel(state, "t1", 100.0))  # The one he saw was replaced: the newer one stays.
        self.assertEqual(records.read(state, "t1")["set_by"], "k2")
        self.assertTrue(records.cancel(state, "t1", 200.0))
        self.assertEqual((records.read(state, "t1"), records.records(state)), ({}, []))
        self.assertTrue(records.is_revisit(records.message_id({"topic_id": "t1" * 10, "set_at": 1.5, "tries": 2})))
        self.assertFalse(records.is_revisit("om_x"))


class RevisitCase(UnifiedCase):
    """The Bridge with one started ordinary topic in chat ``chat`` and the switch on; its first turn queued as ``first``."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, ON)
        env.start()
        self.addCleanup(env.stop)
        self.state = self.ctx.state_dir
        self.receive("src", "盯一下训练")
        app, ctx = self.route("src")
        app.submission.start_workspace(ctx, "chat", ctx.workspace_name)
        self.first = self.app.runtime.jobs.queue.get_nowait()
        self.topic = ctx.topic_id

    def end(self, job, status="done", **checkpoint):
        """``job`` ended with ``status`` and ``checkpoint``, out of the registry, as its runner leaves it."""
        path = self.root / f"checkpoint-{job.job_id}.json"
        write_json(path, checkpoint, ensure_ascii=False)
        now = time.time()
        upsert_job_record(self.state, job_key(job.message_id, job.job_id), status=status, checkpoint_path=str(path),
                          timings={"backend_requested": now - 5, "execution_finished": now})
        self.app.runtime.unregister_reply_job(job)
        revisits.after_runner(self.app.runtime.log, self.state, job)

    def record(self):
        return records.read(self.state, self.topic)

    def saved(self, job):
        return find_job_record(self.state, job_key(job.message_id, job.job_id))

    def restarted(self):
        """The Bridge again over this state directory, its sends and cards mocked as UnifiedCase mocks the first."""
        app, ctx = self.bridge()
        for name in ("send_message", "send_text", "recall", "react", "unreact"):
            setattr(app.messenger, name, mock.Mock(return_value=""))
        for harness_app in app.apps.values():
            harness_app.submission.selection_card = mock.Mock()
            harness_app.cards.create_streaming_reply = mock.Mock(return_value=None)
            harness_app.harness.started = True
            harness_app.models.prepare_submission_context = lambda ctx: ctx
        return app, ctx

    def tick(self, app=None, ctx=None, after=0):
        (app or self.app).revisits.tick(ctx or self.ctx, now=time.time() + after)


class FlowTest(RevisitCase):
    def test_a_turn_asks_the_bridge_queues_one_turn_at_its_time_and_the_watch_goes_on_until_a_look_reports(self):
        self.end(self.first, revisit={"minutes": 30, "look": "看训练 loss"})
        saved = self.record()
        self.assertEqual((saved["state"], saved["round"], saved["minutes"], saved["look"]), (records.PENDING, 1, 30, "看训练 loss"))
        self.assertAlmostEqual(saved["due_at"], time.time() + 30 * MINUTE, delta=60)
        self.tick(after=29 * MINUTE)
        self.assertTrue(self.app.runtime.jobs.queue.empty())  # Not yet.
        self.tick(after=31 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.assertTrue(self.app.runtime.jobs.queue.empty())
        fired = self.record()
        self.assertEqual((fired["state"], fired["message"], turn.message_id, turn.topic_id),
                         (records.FIRED, turn.message_id, fired["message"], self.topic))
        self.assertTrue(records.is_revisit(turn.message_id))
        self.assertIn("看训练 loss", turn.user_text)
        self.assertIn('"unchanged": true', turn.user_text)
        self.assertIn('"minutes":30', turn.user_text)
        self.tick(after=40 * MINUTE)
        self.assertTrue(self.app.runtime.jobs.queue.empty())  # One at a time: its turn is out.
        # Nothing new, look again in 10 minutes: the next round, the topic's result seen as the one before was.
        record_reads(self.state, {self.topic: ended_at(self.saved(self.first))})
        self.end(turn, revisit={"minutes": 10, "look": "看训练 loss"}, unchanged=True)
        again = self.record()
        self.assertEqual((again["state"], again["round"], again["minutes"]), (records.PENDING, 2, 10))
        self.assertEqual(read_seen(self.state)[self.topic], ended_at(self.saved(turn)))
        self.tick(after=11 * MINUTE)
        last = self.app.runtime.jobs.queue.get_nowait()
        self.end(last)  # It finished and asked for no more: the watch ends.
        self.assertEqual(self.record(), {})
        logs = "\n".join(self.logs)
        self.assertIn("revisit set topic=", logs)
        self.assertIn("revisit queued topic=", logs)
        self.assertIn("revisit ended topic=", logs)

    def test_revisit_turn_with_after_seconds_alias_continues_watch_and_unrecognized_revisit_logs_warning(self):
        self.end(self.first, revisit={"minutes": 6, "look": "第一轮看进度"})
        self.tick(after=7 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.end(turn, revisit={"after_seconds": 900, "reason": "检查 Sandbox 2.0 与编码集进度"})
        saved = self.record()
        self.assertEqual((saved["state"], saved["round"], saved["minutes"], saved["look"]),
                         (records.PENDING, 2, 15.0, "检查 Sandbox 2.0 与编码集进度"))
        self.tick(after=16 * MINUTE)
        next_turn = self.app.runtime.jobs.queue.get_nowait()
        self.end(next_turn, revisit={"foo": "bar"})
        self.assertEqual(self.record(), {})
        logs = "\n".join(self.logs)
        self.assertIn("revisit ignored topic=", logs)
        self.assertIn("unrecognized revisit (foo)", logs)

    def test_a_busy_topic_waits_and_a_stopped_look_ends_the_watch(self):
        self.end(self.first, revisit={"minutes": 5})
        self.receive("next", "顺便问一句", root="src")  # The owner's own turn in the topic, still open.
        self.tick(after=6 * MINUTE)
        self.assertEqual(self.record()["state"], records.PENDING)
        owner_turn = self.app.runtime.jobs.queue.get_nowait()
        self.end(owner_turn)  # Asked for nothing: the revisit set before stays.
        self.assertEqual(self.record()["round"], 1)
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.end(turn, status="cancelled", revisit={"minutes": 25})
        self.assertEqual(self.record(), {})

    def test_trigger_now_on_a_busy_topic_survives_the_in_flight_owner_turn_and_fires_after_it(self):
        self.end(self.first, revisit={"minutes": 30, "look": "看训练"})
        set_at = self.record()["set_at"]
        self.receive("next", "顺便问一句", root="src")  # In-flight ordinary turn makes the topic busy.
        owner_turn = self.app.runtime.jobs.queue.get_nowait()
        self.assertTrue(revisits.trigger_now(self.state, self.topic, set_at))
        self.tick(after=1)
        self.assertTrue(self.app.runtime.jobs.queue.empty())  # Still busy: waits for owner_turn.
        self.end(owner_turn)  # Ordinary turn finishes after due_at was pulled to now: must NOT drop the triggered revisit.
        saved = self.record()
        self.assertEqual(saved.get("state"), records.PENDING)
        self.tick(after=2)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.assertTrue(records.is_revisit(turn.message_id))
        self.assertIn("看训练", turn.user_text)

    def test_a_turn_marked_but_never_queued_is_queued_again_after_a_restart(self):
        self.end(self.first, revisit={"minutes": 5})
        records.change(self.state, self.topic, lambda data: {**data, "state": records.FIRED, "tries": 1,
                                                             "fired_at": time.time() - 3600,
                                                             "message": records.message_id({**data, "tries": 1})})
        app, ctx = self.restarted()  # The Bridge stopped between the mark and the queue.
        with mock.patch.dict(os.environ, ON):
            self.tick(app, ctx)
            self.assertEqual(self.record()["state"], records.PENDING)
            self.tick(app, ctx)
        turn = app.runtime.jobs.queue.get_nowait()
        self.assertEqual((self.record()["tries"], turn.message_id), (2, self.record()["message"]))

    def test_a_finished_look_waiting_for_the_owner_leaves_no_running_revisit(self):
        self.end(self.first, revisit={"minutes": 5})
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.end(turn, status="waiting_user", requires_user=True, question="是否继续？",
                 revisit={"minutes": 5})
        self.assertEqual(self.record(), {})
        self.assertEqual(self.saved(turn)["status"], "waiting_user")
        self.assertTrue(json.loads(Path(self.saved(turn)["checkpoint_path"]).read_text())["requires_user"])
        self.assertEqual(revisits.board_rows(self.state, "chat", str), [])
        self.assertNotIn("revisit", later_and_drafts(self.state, self.topic))

    def test_a_restarted_bridge_clears_a_finished_question_but_keeps_a_live_look(self):
        self.end(self.first, revisit={"minutes": 5})
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        app, ctx = self.restarted()
        self.tick(app, ctx, after=7 * MINUTE)
        self.assertEqual(self.record()["state"], records.FIRED)
        upsert_job_record(self.state, job_key(turn.message_id, turn.job_id), status="waiting_user")
        self.tick(app, ctx, after=7 * MINUTE)
        self.assertEqual(self.record()["state"], records.FIRED)
        with mock.patch.object(revisits, "after_runner"):
            self.end(turn, status="waiting_user", requires_user=True, question="是否继续？")
        self.tick(app, ctx, after=7 * MINUTE)
        self.assertEqual(self.record(), {})
        self.assertEqual(self.saved(turn)["status"], "waiting_user")
        self.assertTrue(app.runtime.jobs.queue.empty())
        self.assertNotIn("revisit", later_and_drafts(self.state, self.topic))

    def test_a_finished_retry_question_settles_the_original_revisit(self):
        self.end(self.first, revisit={"minutes": 5})
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        key = job_key(turn.message_id, turn.job_id)
        upsert_job_record(self.state, key, auto_retry_state="queued")
        self.end(turn, status="failed")
        retry = "auto-retry-question"
        upsert_job_record(self.state, retry, message_id=retry, job_id=999, topic_id=self.topic,
                          chat_id="chat", retry_of=key, status="waiting_user")
        self.tick(after=7 * MINUTE)
        self.assertEqual(self.record()["state"], records.FIRED)
        upsert_job_record(self.state, retry, timings={"execution_finished": time.time()})
        tail = find_job_record(self.state, retry)
        self.assertEqual(revisits.lineage(self.state, tail), (turn.message_id, tail, False))
        self.tick(after=7 * MINUTE)
        self.assertEqual(self.record(), {})
        self.assertEqual(find_job_record(self.state, retry)["status"], "waiting_user")

    def test_a_finished_question_does_not_clear_a_replacement_revisit(self):
        self.end(self.first, revisit={"minutes": 5})
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        replacement = records.armed(self.topic, "chat", {"minutes": 20, "look": "看新任务"},
                                    by="new-request", round_=1)
        records.change(self.state, self.topic, lambda _: replacement)
        self.end(turn, status="waiting_user", requires_user=True)
        self.assertEqual(self.record()["set_by"], "new-request")
        self.assertEqual(self.record()["state"], records.PENDING)

    def test_a_quiet_look_leaves_a_result_not_seen_unseen(self):
        self.end(self.first, revisit={"minutes": 5})
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.end(turn, revisit={"minutes": 5}, unchanged=True)  # The owner never read the first turn's result.
        self.assertNotIn(self.topic, read_seen(self.state))

    def test_replacing_the_pending_look_does_not_refill_its_rounds(self):
        self.end(self.first, revisit={"minutes": 5})
        records.change(self.state, self.topic, lambda data: {**data, "round": records.MAX_ROUND})
        self.receive("second", "晚点再看", root="src")
        job = self.app.runtime.jobs.queue.get_nowait()
        self.end(job, revisit={"minutes": 10})
        self.assertEqual(self.record()["round"], records.MAX_ROUND)
        self.assertEqual(self.record()["minutes"], 10)
        self.tick(after=11 * MINUTE)
        self.end(self.app.runtime.jobs.queue.get_nowait(), revisit={"minutes": 3})
        self.assertEqual(self.record(), {})

    def test_the_rounds_in_a_row_are_bounded(self):
        self.end(self.first, revisit={"minutes": 5})
        records.change(self.state, self.topic, lambda data: {**data, "round": records.MAX_ROUND})
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.end(turn, revisit={"minutes": 5}, unchanged=True)
        self.assertEqual(self.record(), {})
        self.assertIn("(the last one in a row)", "\n".join(self.logs))

    def test_the_board_lists_it_and_the_owners_cancel_takes_it_back(self):
        self.end(self.first, revisit={"minutes": 30, "look": "看 CI"})
        self.app.digest.link = lambda ctx, chat, text, cards=None: text
        view = self.app.digest.board_view(self.ctx, "chat")
        [row] = view["revisits"]
        self.assertEqual((row["topic"], row["look"], row["fired"]), (self.topic, "看 CI", False))
        card = json.dumps(board_card(view), ensure_ascii=False)
        self.assertIn("Covey 定时回看", card)
        self.assertIn("Covey 将于", card)
        self.assertIn("自动回看：看 CI", card)
        self.assertNotIn("约好回来看", card)
        self.assertIn(REVISIT_KIND, card)
        raw = {"kind": REVISIT_KIND, "topic": self.topic, "set_at": row["set_at"]}
        self.assertEqual(self.app.digest.claim(self.ctx, {"chat_id": "chat"}, raw, False), "owner_only")
        self.assertEqual(self.record()["state"], records.PENDING)
        self.assertEqual(self.app.digest.claim(self.ctx, {"chat_id": "chat"}, raw, True), "board_revisit_cancel")
        self.assertEqual(self.record(), {})
        self.assertNotIn("revisits", self.app.digest.board_view(self.ctx, "chat"))

    def test_a_topic_that_became_a_projects_loses_its_revisit_at_the_next_look_and_is_not_shown_meanwhile(self):
        """The owner, 2026-11-23: T675 asked for a look at 14:48, was taken into a project at 15:23, and "该回来看了" hung on the page
        for good: the record was never removed and nothing filtered on ``ordinary``."""
        self.end(self.first, revisit={"minutes": 5, "look": "看 CI"})
        self.assertEqual(len(revisits.board_rows(self.state, "chat", str)), 1)
        set_topic_project(self.state, self.topic, "abc123def456", projects.MEMBER)
        self.assertEqual(revisits.board_rows(self.state, "chat", str), [])  # Hidden before anything removes it.
        self.assertNotEqual(self.record(), {})
        self.tick(after=6 * MINUTE)
        self.assertTrue(self.app.runtime.jobs.queue.empty())  # Never woken as an ordinary topic.
        self.assertEqual(self.record(), {})
        self.assertIn("revisit removed topic=", "\n".join(self.logs))

    def test_a_project_topics_fired_record_is_removed_too_and_an_ordinary_topics_stays(self):
        self.end(self.first, revisit={"minutes": 5})
        records.change(self.state, self.topic, lambda data: {**data, "state": records.FIRED, "fired_at": time.time()})
        self.tick(after=MINUTE)
        self.assertEqual(self.record()["state"], records.FIRED)
        set_topic_project(self.state, self.topic, "abc123def456", projects.MEMBER)
        self.tick(after=MINUTE)
        self.assertEqual(self.record(), {})

    def test_dropping_for_a_project_removes_the_record_once_says_so_and_does_nothing_with_the_switch_off(self):
        self.end(self.first, revisit={"minutes": 5})
        said = []
        with mock.patch.dict(os.environ, {records.SWITCH: ""}):
            self.assertFalse(revisits.drop_for_project(self.state, self.topic, said.append))
        self.assertNotEqual(self.record(), {})
        self.assertTrue(revisits.drop_for_project(self.state, self.topic, said.append))
        self.assertFalse(revisits.drop_for_project(self.state, self.topic, said.append))
        self.assertEqual(self.record(), {})
        self.assertEqual(len(said), 1)
        self.assertIn("joined a project", said[0])

    def owner_turn(self):
        self.owner_turns = getattr(self, "owner_turns", 0) + 1
        self.receive(f"next{self.owner_turns}", "顺便问一句", root="src")
        return self.app.runtime.jobs.queue.get_nowait()

    def test_the_owner_moving_on_past_the_time_clears_the_revisit_only_for_a_turn_that_ended_done(self):
        """The line between 保留 and 清除: its time has passed, the owner went through the topic himself since (a turn that ended done and
        asked for none), and the revisit was still pending. Before its time it stays: what it waits on is outside the topic."""
        self.end(self.first, revisit={"minutes": 5, "look": "看 CI"})
        records.change(self.state, self.topic, lambda data: {**data, "set_at": data["set_at"] - 600, "due_at": time.time() - 60})
        self.end(self.owner_turn(), status="failed")  # Not a round he finished: it stays.
        self.assertEqual(self.record()["state"], records.PENDING)
        self.end(self.owner_turn(), status="cancelled")
        self.assertNotEqual(self.record(), {})
        self.end(self.owner_turn())
        self.assertEqual(self.record(), {})
        self.assertIn("the owner moved on past its time", "\n".join(self.logs))

    def test_a_revisit_that_is_not_due_stays_when_the_owner_moves_on_and_a_new_one_replaces_an_overdue_one(self):
        self.end(self.first, revisit={"minutes": 30, "look": "看训练"})
        self.end(self.owner_turn())
        self.assertEqual(self.record()["look"], "看训练")
        records.change(self.state, self.topic, lambda data: {**data, "set_at": data["set_at"] - 600, "due_at": time.time() - 60})
        self.end(self.owner_turn(), revisit={"minutes": 10, "look": "换成看 CI"})
        self.assertEqual((self.record()["look"], self.record()["state"]), ("换成看 CI", records.PENDING))

    def test_a_fired_revisit_stays_when_the_owner_moves_on_and_a_turn_from_before_it_was_set_does_not_clear_it(self):
        self.end(self.first, revisit={"minutes": 5})
        records.change(self.state, self.topic, lambda data: {**data, "state": records.FIRED, "due_at": time.time() - 60})
        self.end(self.owner_turn())
        self.assertEqual(self.record()["state"], records.FIRED)  # Its turn is out: that turn's end settles it.
        records.change(self.state, self.topic, lambda data: {**data, "state": records.PENDING, "set_at": time.time() + 3600})
        self.end(self.owner_turn())
        self.assertNotEqual(self.record(), {})  # Set after that turn ended.

    def test_a_project_topics_turn_that_ends_removes_what_an_older_release_left(self):
        self.end(self.first, revisit={"minutes": 5})
        set_topic_project(self.state, self.topic, "abc123def456", projects.MEMBER)
        self.end(self.owner_turn())
        self.assertEqual(self.record(), {})


    def test_only_an_ordinary_topics_turns_have_the_rule(self):
        job = make_job(topic_id=self.topic, chat_id="chat")
        self.assertIn("revisit", Runs._revisit_note(self.ctx, job))
        write_topic(self.state, {"proxy": {"contact": "user:x"}}, topic_id="p" * 64)
        self.assertEqual(Runs._revisit_note(self.ctx, make_job(topic_id="p" * 64, chat_id="chat")), "")
        self.assertFalse(revisits.ordinary(self.state, "p" * 64, "chat"))

    def test_force_stop_and_switch_config_preserves_pending_revisit(self):
        """FEAT-059②: stopping a topic turn (before or past due_at) and switching topic config keeps its PENDING revisit."""
        from covey.app.binding import switch_topic
        from covey.core.topics import read_topic

        self.end(self.first, revisit={"minutes": 30, "look": "看训练收敛"})
        before = self.record()
        self.assertEqual(before["state"], records.PENDING)

        # Stopping an owner turn before due_at must not drop the pending revisit.
        self.end(self.owner_turn(), status="cancelled")
        self.assertEqual((self.record()["set_at"], self.record()["state"]), (before["set_at"], records.PENDING))

        # Rebinding the topic via switch_topic (changing model/effort) must keep the pending revisit intact.
        _, ctx = self.route("src")
        topic = read_topic(ctx)
        form = {"harness_id": topic["harness_id"], "binding_revision": topic.get("binding_revision", 1), "job_id": self.first.job_id}
        switch_topic(self.app.topics, ctx, "chat", form, topic["harness_id"], "alt-model", "high")
        after_switch = self.record()
        self.assertEqual((after_switch["set_at"], after_switch["state"], after_switch["look"]),
                         (before["set_at"], records.PENDING, "看训练收敛"))

        # Even if an owner turn is stopped after due_at, the pending revisit survives and fires on the next tick.
        records.change(self.state, self.topic, lambda data: {**data, "set_at": data["set_at"] - 600, "due_at": time.time() - 60})
        self.end(self.owner_turn(), status="cancelled")
        self.assertEqual(self.record()["state"], records.PENDING)
        self.tick(after=1)
        woken = self.app.runtime.jobs.queue.get_nowait()
        self.assertTrue(records.is_revisit(woken.message_id))
        self.assertIn("看训练收敛", woken.user_text)


class OffTest(RevisitCase):
    def test_off_nothing_is_read_written_or_said(self):
        with mock.patch.dict(os.environ, {records.SWITCH: ""}):
            self.assertEqual(self.app.revisits.threads(), ())
            self.end(self.first, revisit={"minutes": 5})
            self.assertFalse((self.state / records.FOLDER).exists())
            self.assertEqual(Runs._revisit_note(self.ctx, make_job(topic_id=self.topic, chat_id="chat")), "")
            self.app.digest.link = lambda ctx, chat, text, cards=None: text
            self.assertNotIn("revisits", self.app.digest.board_view(self.ctx, "chat"))
        self.assertEqual([name for name, _ in self.app.revisits.threads()], ["revisits"])


class SilentTest(unittest.TestCase):
    """A look that found nothing new and goes on is kept back: no answer, no relay to the top level."""

    def setUp(self):
        env = mock.patch.dict(os.environ, ON)
        env.start()
        self.addCleanup(env.stop)
        self.root = state_dir(self)
        self.ctx = make_context(self.root, topic_id="t" * 64)
        self.ctx.state_dir.mkdir(parents=True)
        self.message = records.message_id({"topic_id": "t" * 64, "set_at": 100.0, "tries": 1})
        records.change(self.ctx.state_dir, "t" * 64, lambda _: {
            **records.armed("t" * 64, "chat", {"minutes": 5, "look": ""}, by="k", round_=1, now=100.0),
            "state": records.FIRED, "message": self.message, "tries": 1})

    def job(self, message=None, **checkpoint):
        path = self.root / "checkpoint.json"
        write_json(path, checkpoint)
        return make_job(job_id=7, chat_id="chat", topic_id="t" * 64, message_id=message or self.message,
                        checkpoint_path=str(path))

    @staticmethod
    def turn(status="done"):
        return SimpleNamespace(status=status, status_message="", final_text="没有变化。",
                               verified_delivery=SimpleNamespace(text="没有变化。", fingerprint="f1"),
                               verified_outcome=SimpleNamespace(status="completed", notice=lambda: "", error_code=""),
                               outcome=None, allow_resume=True)

    def silent(self, job, turn=None):
        return revisits.silent(SimpleNamespace(job=job, turn=turn or self.turn(), ctx=self.ctx, runtime=mock.Mock()))

    def test_only_a_quiet_look_that_goes_on(self):
        self.assertTrue(self.silent(self.job(unchanged=True, revisit={"minutes": 5})))
        self.assertTrue(self.silent(self.job(unchanged=True, revisit={"after_seconds": 600, "reason": "再看"})))
        self.assertFalse(self.silent(self.job(unchanged=True)))  # The last look reports.
        self.assertFalse(self.silent(self.job(revisit={"minutes": 5})))  # Something changed.
        self.assertFalse(self.silent(self.job(message="om_owner", unchanged=True, revisit={"minutes": 5})))
        self.assertFalse(self.silent(self.job(unchanged=True, revisit={"minutes": 5}), self.turn("failed")))
        with mock.patch.dict(os.environ, {records.SWITCH: "0"}):
            self.assertFalse(self.silent(self.job(unchanged=True, revisit={"minutes": 5})))

    def test_its_reply_is_kept_and_not_relayed(self):
        cards = mock.Mock()
        cards.render_stream_final = lambda job, text, **kwargs: "✅ " + text
        cards.exceeds_stream_card_limit = lambda text: False
        cards.body_cut.return_value = False
        send_text, relay = mock.Mock(return_value=True), mock.Mock()
        delivery = TurnDelivery(self.job(unchanged=True, revisit={"minutes": 5}), self.ctx, self.turn(), prefix="p",
                                cards=cards, runtime=mock.Mock(), artifacts=mock.Mock(), questions=mock.Mock(),
                                steering=mock.Mock(), record_job_state=mock.Mock(), send_text=send_text, relay=relay)
        with mock.patch.object(TurnDelivery, "texts", return_value=("没有变化。", "没有变化。", False)), \
                mock.patch("covey.app.turn_delivery.close_streaming_reply_async"):
            delivery.deliver(None)
        self.assertTrue(delivery.silent and delivery.quiet_revisit)
        send_text.assert_not_called()
        relay.assert_not_called()


if __name__ == "__main__":
    unittest.main()
