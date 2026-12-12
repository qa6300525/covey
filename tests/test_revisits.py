"""到点回来看 (COVEY_REVISIT=1, app/panels/revisits.py, core/revisits.py): a topic ends its turn with ``revisit`` in its checkpoint
and the Bridge queues one turn of it at that time; a look that found nothing new is not told; the owner sees and takes
back what waits on the 看板. Before T604 a topic that waited on CI or a training could only poll inside one turn, holding
a slot the whole time. Off, nothing of it runs."""
from __future__ import annotations

import json
import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support import make_context, make_job
from support.records import state_dir, write_topic
from support.world import UnifiedCase
from covey.app.panels import revisits
from covey.app.turns.runs import Runs
from covey.app.turns.turn_delivery import TurnDelivery
from covey.cards.board import REVISIT_KIND, board_card
from covey.core import projects, turn_source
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

    def test_a_row_of_looks_lasts_days_and_still_ends(self):
        # T1127: 24 in a row was half a day of half-hourly looks, short of a training watched for days.
        self.assertGreaterEqual(records.MAX_ROUND * 60, 7 * 24 * 60)  # Hourly looks for a week.
        self.assertLess(records.MAX_ROUND, 1000)  # A guard against a watch that never ends all the same.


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
        fired = self.record()
        self.assertEqual((fired["state"], fired["message"], turn.message_id, turn.topic_id),
                         (records.FIRED, turn.message_id, fired["message"], self.topic))
        self.assertTrue(records.is_revisit(turn.message_id))
        self.assertEqual(turn_source.kind(turn), turn_source.BRIDGE_WAKE)
        self.assertEqual((turn.turn_source["asserted_by"], turn_source.level(turn)),
                         (turn_source.PARTY_BRIDGE, turn_source.LEVEL_AGENT))
        self.assertFalse(projects.wake_turn(turn))
        self.assertIn("看训练 loss", turn.user_text)
        self.assertIn('"unchanged": true', turn.user_text)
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
        self.end(turn, status="cancelled")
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

    def test_busy_aligns_with_waiting_on_for_questions_set_aside_launch_card_and_orphan(self):
        from covey.core.store import invalidate_directory

        self.end(self.first, revisit={"minutes": 5, "look": "等结果"})
        qdir = self.state / "questions"
        q_token = "a" * 16
        q_path = qdir / f"{q_token}.json"

        # 1. Pending owner question blocks firing even when all jobs ended.
        write_json(q_path, {
            "token": q_token, "topic_id": self.topic, "chat_id": "chat", "job_key": "k_done",
            "status": "pending", "question_message_id": "om_q1", "created_at": time.time(),
        })
        invalidate_directory(qdir)
        self.assertTrue(self.app.revisits.busy(self.state, self.topic, "chat"))
        self.tick(after=6 * MINUTE)
        self.assertTrue(self.app.runtime.jobs.queue.empty())

        # 2. Triage held / submitting / uncertain / unshown question also blocks firing.
        for extra in (
            {"status": "pending", "display_pending": True, "triage": {"state": "held"}},
            {"status": "submitting"},
            {"status": "uncertain"},
            {"status": "pending", "display_pending": True},
        ):
            with self.subTest(extra=extra):
                write_json(q_path, {
                    "token": q_token, "topic_id": self.topic, "chat_id": "chat", "job_key": "k_done",
                    "created_at": time.time(), **extra,
                })
                invalidate_directory(qdir)
                self.assertTrue(self.app.revisits.busy(self.state, self.topic, "chat"))

        # 3. Orphaned native_live_question whose owning job already finished does NOT block firing.
        done_key = job_key("om_live_done", 77)
        upsert_job_record(self.state, done_key, job_id=77, topic_id=self.topic, chat_id="chat",
                          message_id="om_live_done", status="done")
        write_json(q_path, {
            "token": q_token, "topic_id": self.topic, "chat_id": "chat", "job_key": done_key,
            "status": "pending", "native_live_question": True, "question_message_id": "om_live",
            "created_at": time.time(),
        })
        invalidate_directory(qdir)
        self.assertFalse(self.app.revisits.busy(self.state, self.topic, "chat"))

        # 4. Plain waiting_user job (no question record) blocks firing.
        q_path.unlink()
        invalidate_directory(qdir)
        wait_key = job_key("om_wait", 78)
        upsert_job_record(self.state, wait_key, job_id=78, topic_id=self.topic, chat_id="chat",
                          message_id="om_wait", status="waiting_user")
        self.assertTrue(self.app.revisits.busy(self.state, self.topic, "chat"))

        # 5. set_aside question on that waiting_user job does NOT block firing.
        write_json(q_path, {
            "token": q_token, "topic_id": self.topic, "chat_id": "chat", "job_key": wait_key,
            "job_id": 78, "status": "set_aside", "created_at": time.time(),
            "questions": [{"id": "q1", "question": "要继续吗？"}],
        })
        invalidate_directory(qdir)
        self.assertFalse(self.app.revisits.busy(self.state, self.topic, "chat"))
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.assertEqual(turn_source.kind(turn), turn_source.BRIDGE_WAKE)
        self.end(turn)

        # 6. waiting_workspace with clickable launch card blocks firing.
        ws_key = job_key("om_ws", 79)
        upsert_job_record(self.state, ws_key, job_id=79, topic_id=self.topic, chat_id="chat",
                          message_id="om_ws", status="waiting_workspace")
        form_dir = self.state / "launch-forms"
        write_json(form_dir / "f1.json", {
            "topic_id": self.topic, "chat_id": "chat", "status": "ready", "message_id": "om_launch",
            "updated_at": "2026-12-06T09:00:00Z",
        })
        invalidate_directory(form_dir)
        self.assertTrue(self.app.revisits.busy(self.state, self.topic, "chat"))

    def test_non_revisit_bridge_wake_does_not_drop_overdue_revisit_as_owner_move_on(self):
        self.end(self.first, revisit={"minutes": 5, "look": "看 CI"})
        records.change(self.state, self.topic, lambda data: {**data, "set_at": data["set_at"] - 600, "due_at": time.time() - 60})
        now = time.time()
        bg_mid = "bg-3f9a2c-1"
        bg_key = job_key(bg_mid, 88)
        cp_path = self.root / "checkpoint-bg.json"
        write_json(cp_path, {"phase": "已处理长命令"})
        bg_source = turn_source.make(turn_source.BRIDGE_WAKE, asserted_by=turn_source.PARTY_BRIDGE,
                                     origin={"chat": "chat", "topic": self.topic})
        upsert_job_record(self.state, bg_key, job_id=88, topic_id=self.topic, chat_id="chat", message_id=bg_mid,
                          status="done", checkpoint_path=str(cp_path), turn_source=bg_source,
                          timings={"backend_requested": now - 5, "execution_finished": now})
        revisits.settle(self.app.runtime.log, self.state, find_job_record(self.state, bg_key))
        self.assertEqual(self.record()["state"], records.PENDING)

    def test_legacy_unstamped_revisit_record_still_settles_quietly(self):
        self.end(self.first, revisit={"minutes": 5, "look": "看训练"})
        legacy_mid = records.message_id({**self.record(), "tries": 1})
        records.change(self.state, self.topic, lambda data: {**data, "state": records.FIRED, "tries": 1,
                                                             "fired_at": time.time() - 10, "message": legacy_mid})
        cp_path = self.root / "checkpoint-legacy.json"
        write_json(cp_path, {"unchanged": True, "revisit": {"minutes": 10, "look": "看训练"}})
        now = time.time()
        legacy_key = job_key(legacy_mid, 91)
        # No turn_source field: simulates a revisit turn queued by an earlier release.
        upsert_job_record(self.state, legacy_key, job_id=91, topic_id=self.topic, chat_id="chat",
                          message_id=legacy_mid, status="done", checkpoint_path=str(cp_path),
                          timings={"backend_requested": now - 5, "execution_finished": now})
        rec = find_job_record(self.state, legacy_key)
        self.assertTrue(revisits.quiet_turn(self.state, rec))
        revisits.settle(self.app.runtime.log, self.state, rec)
        self.assertEqual((self.record()["state"], self.record()["round"]), (records.PENDING, 2))
        self.assertTrue(revisits.quiet_turn(self.state, rec))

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

    def test_a_quiet_look_leaves_a_result_not_seen_unseen(self):
        self.end(self.first, revisit={"minutes": 5})
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.end(turn, revisit={"minutes": 5}, unchanged=True)  # The owner never read the first turn's result.
        self.assertNotIn(self.topic, read_seen(self.state))

    def test_the_rounds_in_a_row_are_bounded(self):
        self.end(self.first, revisit={"minutes": 5})
        records.change(self.state, self.topic, lambda data: {**data, "round": records.MAX_ROUND})
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.assertIn(revisits.LAST.format(n=records.MAX_ROUND), turn.user_text)  # Told no look comes after it.
        self.end(turn, revisit={"minutes": 5}, unchanged=True)
        self.assertEqual(self.record(), {})
        self.assertIn("(the last one in a row)", "\n".join(self.logs))

    def test_a_look_before_the_last_is_not_told_it_is_the_last(self):
        self.end(self.first, revisit={"minutes": 5})
        records.change(self.state, self.topic, lambda data: {**data, "round": records.MAX_ROUND - 1})
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.assertNotIn("最后一次", turn.user_text)
        self.end(turn, revisit={"minutes": 5}, unchanged=True)
        self.assertEqual(self.record()["round"], records.MAX_ROUND)  # The next one is the last.

    def test_the_board_lists_it_and_an_old_cancel_button_changes_nothing(self):
        """T898: the 取消 beside a row of 到点回来看 was taken off; a click on an older card's says where and leaves the revisit."""
        self.end(self.first, revisit={"minutes": 30, "look": "看 CI"})
        self.app.digest.link = lambda ctx, chat, text, cards=None: text
        view = self.app.digest.board_view(self.ctx, "chat")
        [row] = view["revisits"]
        self.assertEqual((row["topic"], row["look"], row["fired"]), (self.topic, "看 CI", False))
        card = json.dumps(board_card(view), ensure_ascii=False)
        self.assertIn("在等什么", card)
        self.assertIn("Covey 将于", card)
        self.assertIn("自动回看：看 CI", card)
        self.assertNotIn("约好回来看", card)
        self.assertNotIn(REVISIT_KIND, card)
        raw = {"kind": REVISIT_KIND, "topic": self.topic, "set_at": row["set_at"]}
        self.assertEqual(self.app.digest.claim(self.ctx, {"chat_id": "chat"}, raw, False), "owner_only")
        self.assertEqual(self.app.digest.claim(self.ctx, {"chat_id": "chat"}, raw, True), "board_retired")
        self.assertEqual(self.record()["state"], records.PENDING)  # Still set: the topic's own checkpoint changes it.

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
        with mock.patch.dict(os.environ, {records.SWITCH: "0"}):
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

    def test_a_turn_the_owner_stopped_himself_takes_the_revisit_away_and_none_fires(self):
        """T990: the owner stopped the topic's next turn on its card, and the revisit set before woke the topic at its time all
        the same. A stop of someone else's (the Bridge's own, a guard's) leaves it."""
        self.end(self.first, revisit={"minutes": 5, "look": "看 CI"})
        turn = self.owner_turn()
        upsert_job_record(self.state, job_key(turn.message_id, turn.job_id), cancel_requested_by="guard")
        self.end(turn, status="cancelled")
        self.assertEqual(self.record()["state"], records.PENDING)
        turn = self.owner_turn()
        upsert_job_record(self.state, job_key(turn.message_id, turn.job_id), cancel_requested_by="card")
        self.end(turn, status="cancelled")
        self.assertEqual(self.record(), {})
        self.assertIn("the owner stopped the topic", "\n".join(self.logs))
        self.tick(after=6 * MINUTE)
        self.assertTrue(self.app.runtime.jobs.queue.empty())

    def test_a_stop_whose_end_no_bridge_saw_keeps_the_revisit_from_firing(self):
        self.end(self.first, revisit={"minutes": 5})
        turn = self.owner_turn()
        now = time.time()
        upsert_job_record(self.state, job_key(turn.message_id, turn.job_id), status="cancelled", cancel_requested_by="web",
                          timings={"backend_requested": now - 5, "execution_finished": now})
        self.app.runtime.unregister_reply_job(turn)  # after_runner never ran for it.
        self.assertEqual(self.record()["state"], records.PENDING)
        self.tick(after=6 * MINUTE)
        self.assertTrue(self.app.runtime.jobs.queue.empty())
        self.assertEqual(self.record(), {})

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
        self.assertIn(revisits.REVISIT_RULE, Runs._revisit_note(self.ctx, job))
        write_topic(self.state, {"proxy": {"contact": "user:x"}}, topic_id="p" * 64)
        self.assertEqual(Runs._revisit_note(self.ctx, make_job(topic_id="p" * 64, chat_id="chat")), "")
        self.assertFalse(revisits.ordinary(self.state, "p" * 64, "chat"))


class OffTest(RevisitCase):
    def test_off_nothing_is_read_written_or_said(self):
        with mock.patch.dict(os.environ, {records.SWITCH: "0"}):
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
        self.assertTrue(self.silent(self.job(unchanged=True, revisit={"minutes": 5})))  # Legacy unstamped revisit.
        stamped = self.job(unchanged=True, revisit={"minutes": 5})
        stamped.turn_source = turn_source.make(turn_source.BRIDGE_WAKE, asserted_by=turn_source.PARTY_BRIDGE)
        self.assertTrue(self.silent(stamped))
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
                mock.patch("covey.app.turns.turn_delivery.close_streaming_reply_async"):
            delivery.deliver(None)
        self.assertTrue(delivery.silent and delivery.quiet_revisit)
        send_text.assert_not_called()
        relay.assert_not_called()

    def test_auto_retry_of_revisit_with_unchanged_is_also_silent(self):
        from covey.core.jobs import job_key
        from support.records import write_job

        state = self.ctx.state_dir
        orig_key = job_key(self.message, 7)
        write_job(state, orig_key, message_id=self.message, job_id=7, topic_id="t" * 64, chat_id="chat",
                  status="failed", auto_retry_state="queued")
        retry_msg = "auto-retry-7-1"
        write_job(state, job_key(retry_msg, 8), message_id=retry_msg, job_id=8, topic_id="t" * 64, chat_id="chat",
                  status="running", retry_of=orig_key)
        retry_job = self.job(message=retry_msg, unchanged=True, revisit={"minutes": 5})
        retry_job.job_id = 8
        self.assertTrue(self.silent(retry_job))
        # Deliver on the auto-retry turn holds back reply and relay, matching quiet_turn().
        cards = mock.Mock()
        cards.render_stream_final = lambda job, text, **kwargs: "✅ " + text
        cards.exceeds_stream_card_limit = lambda text: False
        cards.body_cut.return_value = False
        send_text, relay = mock.Mock(return_value=True), mock.Mock()
        delivery = TurnDelivery(retry_job, self.ctx, self.turn(), prefix="p",
                                cards=cards, runtime=mock.Mock(), artifacts=mock.Mock(), questions=mock.Mock(),
                                steering=mock.Mock(), record_job_state=mock.Mock(), send_text=send_text, relay=relay)
        with mock.patch.object(TurnDelivery, "texts", return_value=("没有变化。", "没有变化。", False)), \
                mock.patch("covey.app.turns.turn_delivery.close_streaming_reply_async"):
            delivery.deliver(None)
        self.assertTrue(delivery.silent and delivery.quiet_revisit)
        send_text.assert_not_called()
        relay.assert_not_called()
        # A retry turn whose checkpoint has no next revisit (or belongs to an owner message) is not silenced.
        end_retry = self.job(message=retry_msg, unchanged=True)
        end_retry.job_id = 8
        self.assertFalse(self.silent(end_retry))
        owner_orig = job_key("om_owner_orig", 9)
        write_job(state, owner_orig, message_id="om_owner_orig", job_id=9, topic_id="t" * 64, chat_id="chat",
                  status="failed", auto_retry_state="queued")
        write_job(state, job_key("auto-retry-9-1", 10), message_id="auto-retry-9-1", job_id=10, topic_id="t" * 64,
                  chat_id="chat", status="running", retry_of=owner_orig)
        owner_retry = self.job(message="auto-retry-9-1", unchanged=True, revisit={"minutes": 5})
        owner_retry.job_id = 10
        self.assertFalse(self.silent(owner_retry))


if __name__ == "__main__":
    unittest.main()


class RuleHintTest(unittest.TestCase):
    """Where a row of revisits ends and a 周期任务 begins (T1127), said only where a topic can hand one to the butler."""

    def test_the_hint_is_there_only_with_schedules_and_a_butler_to_hand_them_to(self):
        from covey.app.butler import butler_asks
        from covey.core import schedules

        with mock.patch.object(butler_asks, "enabled", return_value=True):
            with mock.patch.dict(os.environ, {schedules.SWITCH: "1"}):
                self.assertEqual(revisits.revisit_rule(), revisits.REVISIT_RULE + revisits.SCHEDULE_HINT)
                self.assertIn("周期任务", revisits.revisit_rule())
            with mock.patch.dict(os.environ, {schedules.SWITCH: "0"}):
                self.assertEqual(revisits.revisit_rule(), revisits.REVISIT_RULE)
        with mock.patch.object(butler_asks, "enabled", return_value=False):
            self.assertEqual(revisits.revisit_rule(), revisits.REVISIT_RULE)
        self.assertIn("不在同一轮里接着守着", revisits.REVISIT_RULE)


class LingerTest(unittest.TestCase):
    """写了回看却不结束 (T1127): a running turn whose checkpoint asked for a revisit and that runs on is reminded once."""

    TOPIC = "c3" * 32

    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, ON))
        self.state = state_dir(self)
        write_topic(self.state, topic_id=self.TOPIC, chat_id="chat")
        self.checkpoint = self.state / "cp.json"
        self.write()
        self.ctx = make_context(self.state, state_dir=self.state, topic_id=self.TOPIC)
        self.job = make_job(topic_id=self.TOPIC, chat_id="chat", message_id="om_watch", job_id=9,
                            checkpoint_path=str(self.checkpoint), tool_trace=object())
        self.steer = mock.Mock(return_value={"status": "sent"})
        self.event = mock.Mock()
        self.steering = True
        self.interaction = SimpleNamespace(
            steering=SimpleNamespace(deliver_steer=self.steer), structured_harness_event=self.event,
            harness=SimpleNamespace(backend=SimpleNamespace(
                capabilities=lambda ctx: SimpleNamespace(steering=self.steering))))
        self.logs = []
        self.now = 1000.0
        self.enterContext(mock.patch.object(revisits.background, "start",
                                            side_effect=lambda kind, target, *args: target(*args)))

    def write(self, **checkpoint):
        write_json(self.checkpoint, {"phase": "盯训练", **checkpoint}, ensure_ascii=False)

    def facts(self, **fields):
        return SimpleNamespace(**{"waiting": False, "alive": True, **fields})

    def linger(self):
        found = revisits.linger(self.ctx, self.job, self.interaction, self.logs.append)
        if found is not None:
            found.clock = lambda: self.now
        return found

    def run_for(self, linger, seconds, step=revisits.LINGER_LOOK, **facts):
        end = self.now + seconds
        while self.now < end:
            self.now += step
            linger.check(self.facts(**facts))

    def test_a_turn_that_asked_for_a_revisit_and_runs_on_is_reminded_once_to_end(self):
        linger = self.linger()
        self.run_for(linger, 20 * MINUTE)  # Working, no revisit asked for yet: nothing.
        self.write(revisit={"minutes": 30, "look": "看训练 loss"})
        self.run_for(linger, revisits.LINGER - 2 * revisits.LINGER_LOOK)  # Wrapping up: not yet.
        self.steer.assert_not_called()
        self.run_for(linger, 3 * revisits.LINGER_LOOK)
        (ctx, job, text, mid), kwargs = self.steer.call_args
        self.assertEqual((job, mid, kwargs), (self.job, "linger_" + job_key("om_watch", 9),
                                              {"record_history": False, "internal": True}))
        for words in ("30 分钟", "看训练 loss", "结束这一轮", "还有正事没做完"):
            self.assertIn(words, text)
        note = self.event.call_args.args[3]
        self.assertEqual((note["id"], note["title"]), ("revisit-linger-9", revisits.BRIDGE_NOTE))
        self.assertIn("已提醒它交代现状后结束这一轮", note["text"])
        self.run_for(linger, 3 * 3600)  # It went on for hours: never said twice.
        self.assertEqual(self.steer.call_count, 1)
        self.assertIn("revisit linger reminder sent job=#9", "\n".join(self.logs))

    def test_a_revisit_taken_back_a_question_or_a_wait_for_the_owner_counts_afresh_or_not_at_all(self):
        linger = self.linger()
        self.write(revisit={"minutes": 30})
        self.run_for(linger, revisits.LINGER - 2 * revisits.LINGER_LOOK)
        self.write(revisit={"minutes": 30}, requires_user=True, question="选哪个？")
        self.run_for(linger, 2 * revisits.LINGER)  # It asks the owner: such a turn sets no revisit.
        self.write(revisit={"minutes": 30})
        self.run_for(linger, revisits.LINGER - 2 * revisits.LINGER_LOOK)
        self.run_for(linger, 2 * revisits.LINGER, waiting=True)  # A native question waits for the owner.
        self.run_for(linger, revisits.LINGER, alive=False)  # Its process is ending.
        self.steer.assert_not_called()

    def test_the_checkpoint_is_read_at_most_every_look(self):
        linger = self.linger()
        with mock.patch.object(revisits, "read_checkpoint", wraps=revisits.read_checkpoint) as read:
            self.run_for(linger, 10 * revisits.LINGER_LOOK, step=2)
        self.assertLessEqual(read.call_count, 11)

    def test_a_reminder_the_turn_cannot_take_is_logged_and_not_tried_again(self):
        from covey.core.steer import SteerRefused

        self.steer.side_effect = SteerRefused("任务不在运行")
        linger = self.linger()
        self.write(revisit={"minutes": 30})
        self.run_for(linger, 2 * revisits.LINGER)
        self.assertEqual(self.steer.call_count, 1)
        self.event.assert_not_called()
        self.assertIn("revisit linger reminder not sent job=#9: SteerRefused", "\n".join(self.logs))

    def test_only_turns_whose_revisit_would_be_set_on_a_harness_that_takes_words_mid_turn(self):
        from covey.core import butler, turn_source

        self.assertIsNotNone(self.linger())
        self.assertIsNone(revisits.linger(self.ctx, self.job, None, self.logs.append))
        self.steering = False
        self.assertIsNone(self.linger())  # Its Harness takes no supplement.
        self.steering = True
        self.job.turn_source = turn_source.make(turn_source.ASK, asserted_by="topic", collab="c1")
        self.assertIsNone(self.linger())  # A 协作 ask sets no revisit.
        self.job.turn_source = {}
        for topic in (butler.butler_topic_id("chat"), "p" * 64):
            write_topic(self.state, {"proxy": {"contact": "user:x"}} if topic == "p" * 64 else {}, topic_id=topic,
                        chat_id="chat")
            self.job.topic_id = topic
            self.assertIsNone(self.linger(), topic)
        self.job.topic_id = self.TOPIC
        with mock.patch.dict(os.environ, {records.SWITCH: "0"}):
            self.assertIsNone(self.linger())

    def test_the_task_monitor_of_a_turn_watches_for_it(self):
        from covey.app.turns import worker

        kwargs = dict(cards=mock.Mock(), runtime=SimpleNamespace(log=self.logs.append), record_job_state=mock.Mock(),
                      send_text=mock.Mock(), prefix="p")
        facts = self.facts(progress=None)
        with mock.patch.object(revisits.Linger, "check") as check, \
                mock.patch.object(worker.unstick, "check") as unstick:
            worker._task_monitor(self.ctx, self.job, interaction=self.interaction, **kwargs).watch(facts)
            check.assert_called_once_with(facts)
            unstick.assert_called_once()
            worker._task_monitor(self.ctx, self.job, **kwargs).watch(facts)  # No Interaction: no reminder.
            self.assertEqual((check.call_count, unstick.call_count), (1, 2))
