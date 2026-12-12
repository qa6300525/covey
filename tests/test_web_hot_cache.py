"""Incremental caching for running leads and hot-path deduplication in web sync
(app/web/web_collect.py, app/web/web_pairing.py, app/web/web_turns.py, app/web/web_sync.py).

Verifies both:
1. Fail-before-fix invariants: running leads reuse settled history prefixes and dressed turn items
   without re-pairing or re-hashing unchanged turns, append-turn only pairs the tail, lead_starts
   avoids kept_json deepcopies, topic_items skips unnecessary owner-send scans and worktree prefix
   recomputes, ended turns avoid duplicate checkpoint reads and expired-step shaping, ordered
   histories skip Fenwick tree construction, and running steps reuse memoized rows.
2. Field-by-field equivalence between a warm incremental Collector and a brand-new cold Collector
   across edge cases: rewind, withdraw, edit (prefix & tail), queued user reordering, collaboration
   interleaving, memory notes & memory_words updates, artifact upload/re-upload, expired steps,
   report notes/style changes, member starts/renames, member_ends, handovers, image uploads,
   ordinary running topics, and butler multi-track conversations.
"""
from __future__ import annotations

import copy
import json
import os
import time
import unittest
from unittest import mock

from support.records import write_job, write_topic

from covey.app.butler import butler_asks
from covey.app.project import project_lead
from covey.app.steer import source_watch
from covey.app.web import web_collect as app_collect, web_images, web_pairing, web_switch, web_turns
from covey.app.web.web_collect import Collector
from covey.core import (
    butler_tracks,
    checkpoint as core_checkpoint,
    collab_records,
    memstore,
    owner_send as owner_send_records,
    progress as turn_progress,
    projects,
)
from covey.core.checkpoint import UPLOADS, artifact_key
from covey.core.history_storage import append_history
from covey.core.jobs import job_key, topic_job_records
from covey.core.state import write_json
from covey.core.topics import topic_file
from covey.core.trace_store import save_trace
from test_project_lead import LEAD
from test_web_sync import BUTLER, CHAT, PID, T0, TOPIC, WebCase


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(ts))


class HotCacheCase(WebCase):
    """Shared fixtures for building realistic lead and ordinary conversations."""

    def setUp(self):
        super().setUp()
        proj_patch = mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_COLLAB": "1", "COVEY_REVISIT": "1"})
        proj_patch.start()
        self.addCleanup(proj_patch.stop)

    def _cold_items(self, topic: str, now: float, *, images=None) -> list:
        """Build ``topic_items`` from scratch using a fresh cold Collector (reference oracle)."""
        cold = Collector(self.env, None, self.logs.append, images=images)
        cold.look_begins(CHAT, now)
        cold.read_board(self.state, CHAT, now)
        records = sorted(
            topic_job_records(self.state, topic, chat_id=CHAT, readonly=True),
            key=app_collect.board_read.job_number,
        )
        return cold.topic_items(self.state, CHAT, topic, records, now)

    def _warm_items(self, collector: Collector, topic: str, now: float) -> list:
        collector.look_begins(CHAT, now)
        if collector.board is None:
            collector.read_board(self.state, CHAT, now)
        records = sorted(
            topic_job_records(self.state, topic, chat_id=CHAT, readonly=True),
            key=app_collect.board_read.job_number,
        )
        return collector.topic_items(self.state, CHAT, topic, records, now)

    def _seed_lead(self, turns: int = 12, members: int = 4) -> tuple[str, list[str], float]:
        member_ids = [f"m{i:031x}" for i in range(members)]
        rec = projects.new_record(chat_id=CHAT, name="热点专项", project_id=PID, now=T0)
        rec["threads"] = member_ids
        rec["notes"] = [
            {
                "id": "n-rep",
                "at": T0 + 60,
                "kind": "milestone",
                "text": "阶段一结论同步",
                "job": f"{projects.WAKE_PREFIX}3",
                "report": True,
            }
        ]
        write_json(projects.record_path(self.state, PID), rec)
        write_topic(
            self.state,
            topic_id=LEAD,
            chat_id=CHAT,
            harness_id="claude",
            model="opus",
            workspace_name="ws1",
            project={"id": PID, "role": projects.LEAD},
        )
        hist = self.state / "topics" / LEAD / "history.jsonl"
        for i in range(1, turns + 1):
            ts = T0 + i * 20
            is_wake = (i % 2 == 1)
            mid = f"{projects.WAKE_PREFIX}{i}" if is_wake else f"om_l{i}"
            jkey = f"lk-{i:03d}"
            write_job(
                self.state,
                jkey,
                topic_id=LEAD,
                chat_id=CHAT,
                job_id=i,
                message_id=mid,
                status="done",
                harness_id="claude",
                model="opus",
                created_at=_iso(ts),
                updated_at=_iso(ts + 10),
                timings={"received": ts, "dispatched": ts + 0.1, "backend_requested": ts + 0.2, "execution_finished": ts + 9.5},
            )
            append_history(
                hist,
                "user",
                f"[Bridge 唤醒] 第 {i} 轮巡检" if is_wake else f"请检查第 {i} 项",
                {"message_id": mid, "time": _iso(ts)},
            )
            append_history(
                hist,
                "assistant",
                f"调度记录：第 {i} 轮完成" if is_wake else f"第 {i} 项已完成",
                {"job_id": i, "time": _iso(ts + 9.5)},
            )
        for idx, member in enumerate(member_ids):
            mts = T0 + (idx + 1) * 20 + 5
            write_topic(
                self.state,
                topic_id=member,
                chat_id=CHAT,
                harness_id="claude",
                topic_number=100 + idx,
                origin={"title": f"成员任务 {idx}"},
                project={"id": PID, "role": projects.MEMBER},
            )
            write_job(
                self.state,
                f"mk-{idx:03d}",
                topic_id=member,
                chat_id=CHAT,
                job_id=1,
                message_id=f"mm-{idx}",
                status="done",
                created_at=_iso(mts),
                updated_at=_iso(mts + 4),
                timings={"received": mts, "dispatched": mts + 0.1},
            )
        project_lead.add_receipt(
            self.state,
            PID,
            "thread_end",
            "T100 的任务 #1 完成：处理完毕",
            thread=member_ids[0],
            at=T0 + 55,
        )
        # Active running lead turn at tail
        run_id = turns + 1
        run_ts = T0 + run_id * 20
        run_key = f"lk-{run_id:03d}"
        write_job(
            self.state,
            run_key,
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=run_id,
            message_id=f"om_l{run_id}",
            status="running",
            harness_id="claude",
            model="opus",
            created_at=_iso(run_ts),
            updated_at=_iso(run_ts + 2),
            timings={"received": run_ts, "dispatched": run_ts + 0.1, "backend_requested": run_ts + 0.2},
        )
        append_history(hist, "user", "继续推进下一项", {"message_id": f"om_l{run_id}", "time": _iso(run_ts)})
        save_trace(
            self.state,
            run_key,
            {
                "steps": {
                    "s1": {"title": "进展说明", "detail": "已核对进展", "status": "note", "started": run_ts + 1},
                    "s2": {"title": "读取文件", "detail": "covey/app/web/web_collect.py", "status": "running", "started": run_ts + 1.5},
                },
                "step_order": ["s1", "s2"],
            },
        )
        return run_key, member_ids, run_ts + 5


class FailBeforeFixTest(HotCacheCase):
    """Tests that fail on the pre-optimization baseline and verify every optimization invariant."""

    def test_running_lead_reuses_settled_history_and_skips_repairing_and_rehashing(self):
        run_key, _, now = self._seed_lead(turns=20, members=5)
        collector = Collector(self.env, None, self.logs.append)
        first = self._warm_items(collector, LEAD, now)
        self.assertEqual(first, self._cold_items(LEAD, now))

        # Running turn advances trace & job updated_at on next tick; settled turns must not re-pair or re-hash.
        save_trace(
            self.state,
            run_key,
            {
                "steps": {
                    "s1": {"title": "进展说明", "detail": "第二步推进中", "status": "note", "started": now},
                    "s2": {"title": "执行命令", "detail": "跑单测 · unittest", "status": "running", "started": now + 0.5},
                },
                "step_order": ["s1", "s2"],
            },
        )
        write_job(
            self.state,
            run_key,
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=21,
            message_id="om_l21",
            status="running",
            harness_id="claude",
            model="opus",
            created_at=_iso(now - 5),
            updated_at=_iso(now + 2),
            timings={"received": now - 5, "dispatched": now - 4.9, "backend_requested": now - 4.8},
        )
        with mock.patch.object(web_pairing, "pair", wraps=web_pairing.pair) as pair_spy, \
                mock.patch.object(web_pairing, "order_queued_users", wraps=web_pairing.order_queued_users) as order_spy, \
                mock.patch.object(Collector, "dress", autospec=True, side_effect=Collector.dress) as dress_spy, \
                mock.patch.object(turn_progress, "turn_seconds", wraps=turn_progress.turn_seconds) as secs_spy, \
                mock.patch.object(app_collect, "current_checkpoint", wraps=core_checkpoint.current) as live_cp_spy:
            second = self._warm_items(collector, LEAD, now + 2)
        self.assertEqual(pair_spy.call_count, 0)
        self.assertEqual(order_spy.call_count, 0)
        self.assertEqual(dress_spy.call_count, 0)
        self.assertEqual(secs_spy.call_count, 0)
        self.assertLessEqual(live_cp_spy.call_count, 1)
        self.assertEqual(second, self._cold_items(LEAD, now + 2))
        live_turns = [it["data"] for it in second if it["type"] == "turn" and it["data"]["status"] == "running"]
        self.assertEqual(len(live_turns), 1)
        self.assertIn("第二步推进中", live_turns[0]["body"])

    def test_lead_append_turn_only_pairs_tail_and_matches_full_rebuild(self):
        run_key, _, now = self._seed_lead(turns=20, members=4)
        collector = Collector(self.env, None, self.logs.append)
        self._warm_items(collector, LEAD, now)

        # Complete turn 21 and start turn 22.
        hist = self.state / "topics" / LEAD / "history.jsonl"
        write_job(
            self.state,
            run_key,
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=21,
            message_id="om_l21",
            status="done",
            harness_id="claude",
            model="opus",
            created_at=_iso(now - 5),
            updated_at=_iso(now + 8),
            timings={"received": now - 5, "dispatched": now - 4.9, "backend_requested": now - 4.8, "execution_finished": now + 7},
        )
        append_history(hist, "assistant", "第 21 轮完成", {"job_id": 21, "time": _iso(now + 7)})
        write_job(
            self.state,
            "lk-022",
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=22,
            message_id="om_l22",
            status="running",
            harness_id="claude",
            model="opus",
            created_at=_iso(now + 12),
            updated_at=_iso(now + 13),
            timings={"received": now + 12, "dispatched": now + 12.1, "backend_requested": now + 12.2},
        )
        append_history(hist, "user", "开始第 22 轮", {"message_id": "om_l22", "time": _iso(now + 12)})

        paired_sizes = []
        real_pair = web_pairing.pair

        def spy_pair(rows, records, questions=()):
            paired_sizes.append(len(rows))
            return real_pair(rows, records, questions)

        with mock.patch.object(web_pairing, "pair", side_effect=spy_pair):
            warm = self._warm_items(collector, LEAD, now + 14)
        self.assertEqual(len(paired_sizes), 1)
        self.assertLessEqual(paired_sizes[0], 4, f"expected tail-only pairing, got {paired_sizes[0]} rows")
        self.assertEqual(warm, self._cold_items(LEAD, now + 14))

    def test_lead_starts_avoids_kept_json_deepcopy_and_handles_began_ties(self):
        _, member_ids, now = self._seed_lead(turns=6, members=8)
        collector = Collector(self.env, None, self.logs.append)
        collector.look_begins(CHAT, now)
        records = sorted(
            topic_job_records(self.state, LEAD, chat_id=CHAT, readonly=True),
            key=app_collect.board_read.job_number,
        )
        # Prime topic.json cache first, then build lead topic_items: must not deepcopy cached JSON on read-only path.
        for member in member_ids:
            collector.kept_json(topic_file(self.state, member))
        collector.kept_json(topic_file(self.state, LEAD))
        with mock.patch.object(app_collect.copy, "deepcopy", wraps=copy.deepcopy) as dc_spy:
            collector.topic_items(self.state, CHAT, LEAD, records, now)
        self.assertEqual(dc_spy.call_count, 0)
        expected = web_pairing.lead_starts(self.state, collector.leads[LEAD], records)
        self.assertEqual(collector._lead_starts(self.state, collector.leads[LEAD], records), expected)

        # Duplicate started_at timestamps: bisect_right must pick the same last turn as linear scan.
        tied_records = [
            {"job_id": 1, "message_id": "a", "status": "done", "timings": {"dispatched": T0 + 10}},
            {"job_id": 2, "message_id": "b", "status": "done", "timings": {"dispatched": T0 + 10}},
            {"job_id": 3, "message_id": "c", "status": "done", "timings": {"dispatched": T0 + 30}},
        ]
        proj = {"id": PID, "threads": [member_ids[0]]}
        got = web_pairing.lead_starts(
            self.state,
            proj,
            tied_records,
            came=lambda m: T0 + 10,
            label=lambda m: ("T100", "标题"),
            topic=lambda m: {"harness_id": "claude"},
        )
        self.assertEqual(list(got.keys()), [job_key("b", 2)])

    def test_topic_items_skips_owner_send_scan_reuses_worktree_prefix_and_reads_questions_readonly(self):
        for idx in range(5):
            owner_send_records.write(
                self.state,
                {"id": f"d{idx}", "topic_id": f"other{idx:027x}", "status": "drafted", "to": "张三", "text": "周报", "created_at": T0},
            )
        topics = [f"t{idx:031x}" for idx in range(4)]
        for idx, tid in enumerate(topics):
            self.topic(tid, number=10 + idx, title=f"普通话题 {idx}")

        qstore = app_collect.directory_store(self.state / "questions")
        real_query = qstore.query
        readonly_flags = []

        def spy_query(*args, **kwargs):
            readonly_flags.append(bool(kwargs.get("readonly")))
            return real_query(*args, **kwargs)

        collector = Collector(self.env, None, self.logs.append)
        with mock.patch.object(app_collect.owner_send, "enabled", return_value=True), \
                mock.patch.object(owner_send_records, "topic_records", wraps=owner_send_records.topic_records) as draft_scan, \
                mock.patch.object(web_switch, "_worktree_prefix", wraps=web_switch._worktree_prefix) as prefix_spy, \
                mock.patch.object(qstore, "query", side_effect=spy_query):
            collector.look_begins(CHAT, T0 + 100)
            for tid in topics:
                recs = sorted(
                    topic_job_records(self.state, tid, chat_id=CHAT, readonly=True),
                    key=app_collect.board_read.job_number,
                )
                collector.topic_items(self.state, CHAT, tid, recs, T0 + 100)
                collector.inputs(self.state, CHAT, tid, recs)
        self.assertEqual(draft_scan.call_count, 0)
        self.assertEqual(prefix_spy.call_count, 1)
        self.assertTrue(readonly_flags and all(readonly_flags), readonly_flags)

    def test_ended_turn_reads_checkpoint_once_and_skips_expired_steps(self):
        cp_empty = self.state / "checkpoints" / "empty-art.json"
        write_json(cp_empty, {"phase": "完成", "steps": [{"title": "核对", "state": "done"}], "artifacts": []})
        rec_empty = write_job(
            self.state,
            "k-empty",
            topic_id=TOPIC,
            chat_id=CHAT,
            job_id=1,
            message_id="m1",
            status="done",
            checkpoint_path=str(cp_empty),
            workdir=str(self.state),
            updated_at=_iso(T0),
        )
        save_trace(
            self.state,
            "k-empty",
            {
                "steps": {f"s{i}": {"title": "读取文件", "detail": f"f{i}.py", "status": "done", "started": T0 + i, "ended": T0 + i + 0.5} for i in range(10)},
                "step_order": [f"s{i}" for i in range(10)],
                "input_tokens": 100,
                "output_tokens": 50,
            },
        )
        with mock.patch.object(web_turns, "read_checkpoint", wraps=core_checkpoint.read_checkpoint) as cp_spy:
            extra = web_turns.extras(self.state, rec_empty, False, T0 + 10)
        self.assertEqual(cp_spy.call_count, 1)
        self.assertEqual(len(extra["plan"]), 1)

        # Artifacts with file present: artifacts_of must not read checkpoint twice (removed redundant artifact_paths pre-check).
        art_file = self.state / "report.md"
        art_file.write_text("ok")
        cp_art = self.state / "checkpoints" / "with-art.json"
        write_json(cp_art, {"phase": "完成", "artifacts": [str(art_file)]})
        rec_art = write_job(
            self.state,
            "k-art",
            topic_id=TOPIC,
            chat_id=CHAT,
            job_id=2,
            message_id="m2",
            status="done",
            checkpoint_path=str(cp_art),
            workdir=str(self.state),
            updated_at=_iso(T0),
        )
        with mock.patch.object(core_checkpoint, "read_checkpoint", wraps=core_checkpoint.read_checkpoint) as art_cp_spy:
            items = web_turns.artifacts_of(self.state, rec_art, T0 + 5)
        self.assertEqual(len(items), 1)
        self.assertEqual(art_cp_spy.call_count, 1)

        # Expired ended turn dressed on cold collector: skips steps_with_total completely and reads checkpoint once.
        collector = Collector(self.env, None, self.logs.append)
        collector.now = T0 + app_collect.STEPS_SECONDS + 100
        turn = {"topic_key": TOPIC, "seq": 2, "role": "agent", "body": "ok", "status": "done", "job_id": "", "started_at": T0, "ended_at": T0, "artifacts": []}
        with mock.patch.object(web_turns, "steps_with_total", wraps=web_turns.steps_with_total) as steps_spy, \
                mock.patch.object(web_turns, "read_checkpoint", wraps=core_checkpoint.read_checkpoint) as dress_cp_spy:
            collector.dress(self.state, TOPIC, turn, rec_empty, recent=True, before={}, wakes={})
        self.assertEqual(steps_spy.call_count, 0)
        self.assertEqual(dress_cp_spy.call_count, 1)
        self.assertNotIn("steps", turn)
        self.assertEqual(turn["usage"]["total"], 150)

    def test_order_queued_users_fast_path_skips_fenwick_when_ordered(self):
        paired = []
        for n in range(1, 51):
            job = {"job_id": n, "message_id": f"m{n}", "status": "done", "timings": {"dispatched": T0 + n * 10}}
            paired.append(({"role": "user", "message_id": f"m{n}"}, job, None))
            paired.append(({"role": "assistant", "job_id": n}, job, None))
        with mock.patch.object(web_pairing, "_Latest", wraps=web_pairing._Latest) as latest_spy:
            got = web_pairing.order_queued_users(paired)
        self.assertEqual(latest_spy.call_count, 0)
        self.assertEqual(got, paired)

    def test_step_row_memoizes_unchanged_running_steps(self):
        if hasattr(web_turns, "_build_step_row"):
            web_turns._build_step_row.cache_clear()
        steps = {
            f"s{i}": {"title": "执行命令", "detail": f"检查 {i} · echo {i}", "status": "done", "started": T0 + i, "ended": T0 + i + 0.5}
            for i in range(30)
        }
        order = [f"s{i}" for i in range(30)]
        web_turns.steps_with_total({"steps": steps, "step_order": order})
        steps2 = {**steps, "s30": {"title": "执行命令", "detail": "新步骤 · echo 30", "status": "running", "started": T0 + 30}}
        with mock.patch.object(web_turns, "plain_words", wraps=web_turns.plain_words) as pw_spy:
            rows, total = web_turns.steps_with_total({"steps": steps2, "step_order": [*order, "s30"]})
        self.assertEqual(total, 31)
        self.assertEqual(len(rows), 31)
        self.assertEqual(pw_spy.call_count, 1)


class EdgeCaseEquivalenceTest(HotCacheCase):
    """Full-rebuild vs incremental-cache field-by-field comparison across every mutation boundary."""

    def test_rewind_invalidates_prefix_and_matches_cold_rebuild(self):
        run_key, _, now = self._seed_lead(turns=8, members=2)
        collector = Collector(self.env, None, self.logs.append)
        self.assertEqual(self._warm_items(collector, LEAD, now), self._cold_items(LEAD, now))

        # Rewind last 3 turns: truncate history.jsonl and drop/cancel jobs 7, 8, 9.
        hist = self.state / "topics" / LEAD / "history.jsonl"
        kept_lines = hist.read_text(encoding="utf-8").splitlines()[:12]
        hist.write_text("\n".join(kept_lines) + "\n", encoding="utf-8")
        for jid in (7, 8, 9):
            (self.state / "jobs" / f"lk-{jid:03d}.json").unlink(missing_ok=True)
        self.assertEqual(self._warm_items(collector, LEAD, now + 5), self._cold_items(LEAD, now + 5))

    def test_withdraw_and_edit_in_prefix_and_tail_match_cold_rebuild(self):
        run_key, _, now = self._seed_lead(turns=6, members=2)
        collector = Collector(self.env, None, self.logs.append)
        self.assertEqual(self._warm_items(collector, LEAD, now), self._cold_items(LEAD, now))

        hist = self.state / "topics" / LEAD / "history.jsonl"
        # 1. Queue a follow-up message behind running job 7, then withdraw it.
        q_ts = now + 1
        write_job(
            self.state,
            "lk-008",
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=8,
            message_id="om_q8",
            status="queued",
            user_text="先排着",
            created_at=_iso(q_ts),
            updated_at=_iso(q_ts),
        )
        append_history(hist, "user", "先排着", {"message_id": "om_q8", "time": _iso(q_ts)})
        self.assertEqual(self._warm_items(collector, LEAD, now + 2), self._cold_items(LEAD, now + 2))

        write_job(
            self.state,
            "lk-008",
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=8,
            message_id="om_q8",
            status="cancelled",
            never_started=True,
            steer_target_job_id=7,
            user_text="先排着",
            created_at=_iso(q_ts),
            updated_at=_iso(now + 3),
        )
        self.assertEqual(self._warm_items(collector, LEAD, now + 4), self._cold_items(LEAD, now + 4))

        # 2. Edit an earlier owner message inside the cached prefix (om_l2).
        append_history(
            hist,
            "user",
            source_watch.edited_text("已编辑的第 2 项"),
            {"message_id": "edit-om_l2-1760001000", "time": _iso(now + 5)},
        )
        warm_after_prefix_edit = self._warm_items(collector, LEAD, now + 6)
        cold_after_prefix_edit = self._cold_items(LEAD, now + 6)
        self.assertEqual(warm_after_prefix_edit, cold_after_prefix_edit)
        edited_owners = [
            it["data"] for it in warm_after_prefix_edit
            if it["type"] == "turn" and it["data"].get("edited") and not it["data"].get("merged")
        ]
        self.assertEqual(len(edited_owners), 1)
        self.assertIn("已编辑的第 2 项", edited_owners[0]["display"])

        # 3. Edit the tail running message (om_l7).
        append_history(
            hist,
            "user",
            source_watch.edited_text("已编辑的尾部任务"),
            {"message_id": "edit-om_l7-1760002000", "time": _iso(now + 7)},
        )
        self.assertEqual(self._warm_items(collector, LEAD, now + 8), self._cold_items(LEAD, now + 8))

    def test_queue_reordering_and_out_of_order_reply_match_cold_rebuild(self):
        run_key, _, now = self._seed_lead(turns=6, members=2)
        collector = Collector(self.env, None, self.logs.append)
        self.assertEqual(self._warm_items(collector, LEAD, now), self._cold_items(LEAD, now))

        hist = self.state / "topics" / LEAD / "history.jsonl"
        # User 8 enters history while job 7 is still running, plus a supplement after reply 7.
        write_job(
            self.state,
            "lk-008",
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=8,
            message_id="om_l8",
            status="queued",
            created_at=_iso(now + 1),
            updated_at=_iso(now + 1),
        )
        append_history(hist, "user", "排队消息 8", {"message_id": "om_l8", "time": _iso(now + 1)})
        self.assertEqual(self._warm_items(collector, LEAD, now + 2), self._cold_items(LEAD, now + 2))

        # Job 7 finishes and replies before job 8 starts.
        write_job(
            self.state,
            run_key,
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=7,
            message_id="om_l7",
            status="done",
            harness_id="claude",
            model="opus",
            created_at=_iso(now - 5),
            updated_at=_iso(now + 4),
            timings={"received": now - 5, "dispatched": now - 4.9, "backend_requested": now - 4.8, "execution_finished": now + 3.5},
        )
        append_history(hist, "assistant", "第 7 轮回复", {"job_id": 7, "time": _iso(now + 3.5)})
        write_job(
            self.state,
            "lk-008",
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=8,
            message_id="om_l8",
            status="running",
            harness_id="claude",
            model="opus",
            created_at=_iso(now + 1),
            updated_at=_iso(now + 5),
            timings={"received": now + 1, "dispatched": now + 4.5, "backend_requested": now + 4.6},
        )
        self.assertEqual(self._warm_items(collector, LEAD, now + 5), self._cold_items(LEAD, now + 5))

        # Supplement without job arrives, then job 8 finishes.
        append_history(hist, "user", "补充一句", {"message_id": "om_sup8", "time": _iso(now + 6)})
        write_job(
            self.state,
            "lk-008",
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=8,
            message_id="om_l8",
            status="done",
            harness_id="claude",
            model="opus",
            created_at=_iso(now + 1),
            updated_at=_iso(now + 9),
            timings={"received": now + 1, "dispatched": now + 4.5, "backend_requested": now + 4.6, "execution_finished": now + 8.5},
        )
        append_history(hist, "assistant", "第 8 轮回复", {"job_id": 8, "time": _iso(now + 8.5)})
        self.assertEqual(self._warm_items(collector, LEAD, now + 10), self._cold_items(LEAD, now + 10))

        # Out-of-order reply whose exec_start is earlier than prefix's last user row: boundary check must fall back cleanly.
        write_job(
            self.state,
            "lk-009",
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=9,
            message_id="om_l9",
            status="done",
            harness_id="claude",
            model="opus",
            created_at=_iso(T0 + 15),
            updated_at=_iso(now + 12),
            timings={"received": T0 + 15, "dispatched": T0 + 16, "execution_finished": now + 11.5},
        )
        append_history(hist, "assistant", "迟到的早开工回复", {"job_id": 9, "time": _iso(now + 11.5)})
        self.assertEqual(self._warm_items(collector, LEAD, now + 13), self._cold_items(LEAD, now + 13))

    def test_collaboration_interleaving_matches_cold_rebuild(self):
        run_key, member_ids, now = self._seed_lead(turns=4, members=2)
        cid = "a" * 24
        # Add an integrator continuation turn in lead history and a collab record referencing LEAD.
        hist = self.state / "topics" / LEAD / "history.jsonl"
        cmid = f"collab-{cid}-reply-1"
        write_job(
            self.state,
            "lk-c1",
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=6,
            message_id=cmid,
            status="done",
            harness_id="claude",
            model="opus",
            created_at=_iso(now + 2),
            updated_at=_iso(now + 5),
            timings={"received": now + 2, "dispatched": now + 2.1, "execution_finished": now + 4.5},
        )
        append_history(hist, "user", "长协作汇总提示词", {"message_id": cmid, "time": _iso(now + 2)})
        append_history(hist, "assistant", "协作汇总完成", {"job_id": 6, "time": _iso(now + 4.5)})
        collab_records.change(
            self.state,
            cid,
            lambda _: {
                "id": cid,
                "chat_id": CHAT,
                "state": "open",
                "goal_rev": 1,
                "created_at": now,
                "updated_at": now + 2,
                "integrator": {"key": LEAD, "label": "负责人"},
                "helpers": [{"key": member_ids[0], "label": "T100"}],
                "asks": [{"id": "ask1", "to": member_ids[0], "state": "taken", "updated_at": now + 2}],
            },
        )
        collector = Collector(self.env, None, self.logs.append)
        self.assertEqual(self._warm_items(collector, LEAD, now + 6), self._cold_items(LEAD, now + 6))

        # Collab state changes to done & LEAD becomes a helper in another collab -> must invalidate and match cold.
        collab_records.change(
            self.state,
            cid,
            lambda _: {
                "id": cid,
                "chat_id": CHAT,
                "state": "done",
                "goal_rev": 2,
                "created_at": now,
                "updated_at": now + 10,
                "integrator": {"key": LEAD, "label": "负责人"},
                "helpers": [{"key": member_ids[0], "label": "T100"}],
                "asks": [{"id": "ask1", "to": member_ids[0], "state": "replied", "updated_at": now + 10}],
            },
        )
        cid2 = "b" * 24
        collab_records.change(
            self.state,
            cid2,
            lambda _: {
                "id": cid2,
                "chat_id": CHAT,
                "state": "open",
                "goal_rev": 1,
                "created_at": now + 8,
                "updated_at": now + 9,
                "integrator": {"key": member_ids[1], "label": "T101"},
                "helpers": [{"key": LEAD, "label": "负责人"}],
                "asks": [{"id": "ask2", "to": LEAD, "state": "taken", "updated_at": now + 9}],
            },
        )
        # Force collab dir re-listing by advancing past COLLAB_SECONDS.
        later = now + app_collect.COLLAB_SECONDS + 5
        collector.collab_dir = (None, -1e9, None, False)
        self.assertEqual(self._warm_items(collector, LEAD, later), self._cold_items(LEAD, later))

    def test_memory_notes_memory_words_and_artifact_updates_match_cold_rebuild(self):
        # Set up owner-chat so memory_words.for_chat expands short codes.
        write_json(self.state / "owner-chat.json", {"chat_id": CHAT})
        entry = memstore.add(self.state, kind="rule", scope="global", owner_key="", text="初始规矩标题", now=T0)
        run_key, _, now = self._seed_lead(turns=4, members=2)
        hist = self.state / "topics" / LEAD / "history.jsonl"

        # Add an ended turn (#4 already done) with artifact & memory short code in body.
        art_path = self.state / "deliverable.md"
        art_path.write_text("交付内容")
        cp4 = self.state / "checkpoints" / "lk-004.json"
        write_json(cp4, {"phase": "完成", "artifacts": [str(art_path)]})
        write_job(
            self.state,
            "lk-004",
            topic_id=LEAD,
            chat_id=CHAT,
            job_id=4,
            message_id="om_l4",
            status="done",
            harness_id="claude",
            model="opus",
            checkpoint_path=str(cp4),
            workdir=str(self.state),
            created_at=_iso(T0 + 80),
            updated_at=_iso(T0 + 90),
            timings={"received": T0 + 80, "dispatched": T0 + 80.1, "execution_finished": T0 + 89.5},
        )
        # Put short code into turn 4's assistant body.
        lines = [json.loads(line) for line in hist.read_text(encoding="utf-8").splitlines()]
        for row in lines:
            if row.get("role") == "assistant" and row.get("job_id") == 4:
                row["content"] = f"已遵守 {entry.code} 完成改动"
        hist.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in lines) + "\n", encoding="utf-8")
        write_json(self.state / UPLOADS / "lk-004.json", {"status": "uploading", "files": {}, "errors": {}})

        collector = Collector(self.env, None, self.logs.append)
        with mock.patch.dict(os.environ, {"COVEY_MEMORY": "1"}):
            self.assertEqual(self._warm_items(collector, LEAD, now), self._cold_items(LEAD, now))

            # 1. memory_notes written onto job #4 right after turn ends.
            write_job(
                self.state,
                "lk-004",
                topic_id=LEAD,
                chat_id=CHAT,
                job_id=4,
                message_id="om_l4",
                status="done",
                harness_id="claude",
                model="opus",
                checkpoint_path=str(cp4),
                workdir=str(self.state),
                memory_notes=[{"kind": "remembered", "text": "已记下新规矩", "scope": "global", "entry_id": entry.code}],
                created_at=_iso(T0 + 80),
                updated_at=_iso(T0 + 91),
                timings={"received": T0 + 80, "dispatched": T0 + 80.1, "execution_finished": T0 + 89.5},
            )
            self.assertEqual(self._warm_items(collector, LEAD, now + 1), self._cold_items(LEAD, now + 1))

            # 2. Artifact finishes uploading -> past FILES_GOING must pick up link.
            write_json(
                self.state / UPLOADS / "lk-004.json",
                {
                    "status": "done",
                    "files": {artifact_key(str(art_path)): {"name": "deliverable.md", "size": 12, "url": "https://example.invalid/f1"}},
                    "errors": {},
                },
            )
            t_up = now + app_collect.FILES_GOING + 2
            warm_up = self._warm_items(collector, LEAD, t_up)
            self.assertEqual(warm_up, self._cold_items(LEAD, t_up))
            t4 = next(it["data"] for it in warm_up if it["type"] == "turn" and it["data"].get("job_id") == "4")
            self.assertEqual(t4["artifacts"][0]["link"], "https://example.invalid/f1")

            # 3. Settled artifact re-uploaded -> past FILES_SETTLED must pick up new link.
            write_json(
                self.state / UPLOADS / "lk-004.json",
                {
                    "status": "done",
                    "files": {artifact_key(str(art_path)): {"name": "deliverable.md", "size": 12, "url": "https://example.invalid/f2"}},
                    "errors": {},
                },
            )
            t_re = t_up + app_collect.FILES_SETTLED + 2
            warm_re = self._warm_items(collector, LEAD, t_re)
            self.assertEqual(warm_re, self._cold_items(LEAD, t_re))
            t4_re = next(it["data"] for it in warm_re if it["type"] == "turn" and it["data"].get("job_id") == "4")
            self.assertEqual(t4_re["artifacts"][0]["link"], "https://example.invalid/f2")

            # 4. Memory entry updated in memstore -> memory_words.for_chat title changes.
            memstore.edit(self.state, entry.ref, title="更新后的规矩标题", text="更新后的规矩标题", now=t_re + 1)
            warm_mem = self._warm_items(collector, LEAD, t_re + 2)
            self.assertEqual(warm_mem, self._cold_items(LEAD, t_re + 2))
            t4_mem = next(it["data"] for it in warm_mem if it["type"] == "turn" and it["data"].get("job_id") == "4")
            self.assertIn("更新后的规矩标题", t4_mem["body"])

    def test_member_rename_report_note_member_end_and_handover_match_cold_rebuild(self):
        _, member_ids, now = self._seed_lead(turns=6, members=3)
        collector = Collector(self.env, None, self.logs.append)
        self.assertEqual(self._warm_items(collector, LEAD, now), self._cold_items(LEAD, now))

        # 1. Member renamed in topic.json -> started_topics updates.
        write_topic(
            self.state,
            topic_id=member_ids[0],
            chat_id=CHAT,
            harness_id="claude",
            topic_number=100,
            custom_title="成员任务改名",
            project={"id": PID, "role": projects.MEMBER},
        )
        self.assertEqual(self._warm_items(collector, LEAD, now + 1), self._cold_items(LEAD, now + 1))

        # 2. A silent wake-up turn (#5) gets a report=True note -> flips from folded wake event to role=agent.
        proj = projects.read_record(self.state, PID)
        proj["notes"] = [
            *(proj.get("notes") or ()),
            {"id": "n-w5", "at": now + 2, "kind": "milestone", "text": "唤醒 5 汇报", "job": f"{projects.WAKE_PREFIX}5", "report": True},
        ]
        write_json(projects.record_path(self.state, PID), proj)
        self.assertEqual(self._warm_items(collector, LEAD, now + 3), self._cold_items(LEAD, now + 3))

        # 3. New member_end receipt arrives in project inbox.
        project_lead.add_receipt(
            self.state,
            PID,
            "thread_end",
            "T101 的任务 #1 完成：已验证",
            thread=member_ids[1],
            at=now + 4,
        )
        self.assertEqual(self._warm_items(collector, LEAD, now + 5), self._cold_items(LEAD, now + 5))

        # 4. New handover receipt arrives in butler-asks/.
        write_json(
            self.state / butler_asks.FOLDER / "ask-1.json",
            {
                "id": "ask-1",
                "topic_id": LEAD,
                "chat_id": CHAT,
                "target": butler_asks.TARGET_BUTLER,
                "state": "sent",
                "lifecycle": "done",
                "answered_line": "↩ 管家回复：已协调完成",
                "answered_at": now + 6,
            },
        )
        self.assertEqual(self._warm_items(collector, LEAD, now + 7), self._cold_items(LEAD, now + 7))

    def test_ordinary_running_topic_and_butler_tracks_match_cold_rebuild(self):
        # Ordinary running topic with 5 settled turns + 1 running turn.
        hist = self.state / "topics" / TOPIC / "history.jsonl"
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, origin={"title": "普通在跑"})
        for i in range(1, 6):
            ts = T0 + i * 20
            write_job(
                self.state,
                f"ok-{i}",
                topic_id=TOPIC,
                chat_id=CHAT,
                job_id=i,
                message_id=f"om_o{i}",
                status="done",
                harness_id="claude",
                model="opus",
                created_at=_iso(ts),
                updated_at=_iso(ts + 8),
                timings={"received": ts, "dispatched": ts + 0.1, "execution_finished": ts + 7.5},
            )
            append_history(hist, "user", f"问 {i}", {"message_id": f"om_o{i}", "time": _iso(ts)})
            append_history(hist, "assistant", f"答 {i}", {"job_id": i, "time": _iso(ts + 7.5)})
        now = T0 + 130
        write_job(
            self.state,
            "ok-6",
            topic_id=TOPIC,
            chat_id=CHAT,
            job_id=6,
            message_id="om_o6",
            status="running",
            harness_id="claude",
            model="opus",
            created_at=_iso(now - 5),
            updated_at=_iso(now),
            timings={"received": now - 5, "dispatched": now - 4.9},
        )
        append_history(hist, "user", "问 6", {"message_id": "om_o6", "time": _iso(now - 5)})
        collector = Collector(self.env, None, self.logs.append)
        self.assertEqual(self._warm_items(collector, TOPIC, now), self._cold_items(TOPIC, now))
        # Advance running job and verify hit + exact match.
        write_job(
            self.state,
            "ok-6",
            topic_id=TOPIC,
            chat_id=CHAT,
            job_id=6,
            message_id="om_o6",
            status="running",
            harness_id="claude",
            model="opus",
            created_at=_iso(now - 5),
            updated_at=_iso(now + 3),
            timings={"received": now - 5, "dispatched": now - 4.9},
        )
        with mock.patch.object(web_pairing, "pair", wraps=web_pairing.pair) as pair_spy:
            warm = self._warm_items(collector, TOPIC, now + 3)
        self.assertEqual(pair_spy.call_count, 0)
        self.assertEqual(warm, self._cold_items(TOPIC, now + 3))

        # Butler topic with a second track.
        self.butler_topic(status="running")
        with mock.patch.object(butler_tracks, "enabled", return_value=True):
            track1 = butler_tracks.family_ids(CHAT)[1]
            write_job(
                self.state,
                "tk-1",
                topic_id=track1,
                chat_id=CHAT,
                job_id=1,
                message_id="om_t1",
                status="done",
                harness_id="claude",
                model="opus",
                created_at=_iso(now),
                updated_at=_iso(now + 2),
            )
            append_history(self.state / "topics" / track1 / "history.jsonl", "user", "并行路提问", {"message_id": "om_t1", "time": _iso(now)})
            append_history(self.state / "topics" / track1 / "history.jsonl", "assistant", "并行路回答", {"job_id": 1, "time": _iso(now + 2)})
            self.assertEqual(self._warm_items(collector, BUTLER, now + 4), self._cold_items(BUTLER, now + 4))
            self.assertEqual(self._warm_items(collector, BUTLER, now + 6), self._cold_items(BUTLER, now + 6))

    def test_image_upload_invalidates_settled_turns_cache(self):
        self.topic(status="done")
        img_dir = self.state / "topics" / TOPIC / web_images.MEDIA
        img_dir.mkdir(parents=True, exist_ok=True)
        img_file = img_dir / "shot.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        append_history(
            self.state / "topics" / TOPIC / "history.jsonl",
            "user",
            f"看截图\n收到的附件：\n- 图片：{img_file}",
            {"message_id": "m_img", "time": _iso(T0 + 10)},
        )
        images = web_images.WebImages(self.state, self.logs.append)
        collector = Collector(self.env, None, self.logs.append, images=images)
        first = self._warm_items(collector, TOPIC, T0 + 20)
        self.assertEqual(first, self._cold_items(TOPIC, T0 + 20, images=images))
        # Simulate image finishing upload (ids populated + images_gen bumped).
        ident = images.known(img_file, stable=True)
        self.assertIsNotNone(ident)
        images.ids[ident] = [100, 80, T0 + 86400]
        with collector.shared.lock:
            collector.shared.images_gen += 1
        second = self._warm_items(collector, TOPIC, T0 + 22)
        self.assertEqual(second, self._cold_items(TOPIC, T0 + 22, images=images))
        img_turns = [it["data"] for it in second if it["type"] == "turn" and it["data"].get("images")]
        self.assertEqual(len(img_turns), 1)
        self.assertEqual(img_turns[0]["images"][0]["id"], ident)


if __name__ == "__main__":
    unittest.main()
