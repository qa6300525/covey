"""Tests for weekly scheduled new topics (core/scheduled_topics.py & app/scheduled_topics.py)."""
from __future__ import annotations

import datetime
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.butler import butler_topics
from covey.app.project import project_loop
from covey.app.runtime import Runtime
from covey.app.scheduled_topics import ScheduledTopics
from covey.core import projects
from covey.core import scheduled_topics as records
from covey.core.butler_requests import Request

ZONE = records.ZONE


def _ts(year, month, day, hour=0, minute=0, second=0) -> float:
    return datetime.datetime(year, month, day, hour, minute, second, tzinfo=ZONE).timestamp()


class ScheduledTopicsCoreTest(unittest.TestCase):
    def test_disabled_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("COVEY_SCHEDULED_TOPICS", None)
            os.environ.pop("LARK_BRIDGE_SCHEDULED_TOPICS", None)
            self.assertFalse(records.enabled())
            self.assertIsNone(records.config_path("/tmp/state"))

    def test_weekdays_slots_due_and_next_slot(self):
        # 2026-12-06 is Sunday (isoweekday=7), 2026-12-07 is Monday (1), 2026-12-08 is Tuesday (2).
        weekdays = (1, 2, 3, 4, 5, 6)  # Mon-Sat, Sunday skipped.
        minute = 9 * 60

        # Sunday 09:05 -> latest past slot is Saturday 09:00 (> 1h ago) -> not due.
        sun_0905 = _ts(2026, 12, 6, 9, 5)
        self.assertIsNone(records.due(weekdays, minute, sun_0905, None))
        # Next slot from Sunday 09:05 is Monday 09:00.
        self.assertEqual(records.next_slot(weekdays, minute, sun_0905), _ts(2026, 12, 7, 9, 0))

        # Monday 09:00 -> due immediately.
        mon_0900 = _ts(2026, 12, 7, 9, 0)
        self.assertEqual(records.due(weekdays, minute, mon_0900, None), mon_0900)
        # Monday 09:45 -> within 1h catch-up window -> due.
        mon_0945 = _ts(2026, 12, 7, 9, 45)
        self.assertEqual(records.due(weekdays, minute, mon_0945, None), mon_0900)
        # Monday 10:01 -> past 1h catch-up window -> skipped.
        mon_1001 = _ts(2026, 12, 7, 10, 1)
        self.assertIsNone(records.due(weekdays, minute, mon_1001, None))
        # Already settled -> None.
        self.assertIsNone(records.due(weekdays, minute, mon_0945, mon_0900))
        # Next slot from Monday 12:15 -> Tuesday 09:00.
        self.assertEqual(records.next_slot(weekdays, minute, _ts(2026, 12, 7, 12, 15)), _ts(2026, 12, 8, 9, 0))
        # Next slot from Saturday 09:01 -> skips Sunday -> Monday 09:00.
        self.assertEqual(records.next_slot(weekdays, minute, _ts(2026, 12, 5, 9, 1)), _ts(2026, 12, 7, 9, 0))

    def test_render_template_leaves_unknown_braces(self):
        slot = _ts(2026, 12, 8, 9, 0)  # Tuesday
        out = records.render_template("{mm}-{dd}看题：{date} {weekday} {unknown}", slot)
        self.assertEqual(out, "12-08看题：2026-12-08 周二 {unknown}")


class ScheduledTopicsAppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        self.logs = []
        self.runtime = SimpleNamespace(log=self.logs.append, shutdown=SimpleNamespace(wait=lambda _t: True))
        self.ctx = SimpleNamespace(state_dir=self.state_dir)
        self.chat_id = "oc_owner_chat"
        self.env = SimpleNamespace(state_dir=self.state_dir, chat=lambda: self.chat_id)

    def tearDown(self):
        self.tmp.cleanup()

    def _write_rules(self, rules):
        (self.state_dir / records.CONFIG_FILE).write_text(
            json.dumps({"schema_version": 1, "rules": rules}, ensure_ascii=False), encoding="utf-8"
        )

    def _create_project(self, pid="844f118ececc", streak=29):
        rec = projects.new_record(chat_id=self.chat_id, name="看case专项", goal="每日看题", project_id=pid)
        rec["lead_topic_id"] = "lead-1"
        projects.create(self.state_dir, rec)
        projects.update(self.state_dir, pid, lambda d: d.update(wakes={"count": 30, "streak": streak, "recent": [1.0]}))
        return pid

    def test_off_starts_no_thread_and_reads_nothing(self):
        feature = ScheduledTopics(self.runtime, self.env)
        with mock.patch.dict(os.environ, {"COVEY_SCHEDULED_TOPICS": "0"}, clear=False):
            self.assertFalse(feature.enabled())
            self.assertEqual(feature.threads(), ())
            feature.tick(self.ctx, now=_ts(2026, 12, 8, 9, 5))
            self.assertFalse(records.state_path(self.state_dir).exists())

    def test_fires_once_joins_project_and_resets_wakes_streak(self):
        with mock.patch.dict(os.environ, {"COVEY_SCHEDULED_TOPICS": "1", "COVEY_PROJECTS": "1"}, clear=False):
            pid = self._create_project(streak=29)
            self._write_rules([{
                "id": "rlcr-daily",
                "enabled": True,
                "weekdays": [1, 2, 3, 4, 5, 6],
                "time": "09:00",
                "title": "{mm}-{dd}看题：每日RLCR精读",
                "workspace": "workspace",
                "prompt": "执行 {date} ({weekday}) 每日看题",
                "criteria": ["产出 HTML"],
                "project_id": pid,
            }])
            feature = ScheduledTopics(self.runtime, self.env)
            self.assertEqual(len(feature.threads()), 1)

            seen_requests = []

            fake_tid = "a" * 32

            def fake_topic_start(env, req):
                # Verify pending=submitting was persisted before network call (rule 1).
                st = records.read_state(self.state_dir)["rules"]["rlcr-daily"]
                self.assertEqual(st["pending"]["status"], "submitting")
                seen_requests.append(req)
                return {"ok": True, "text": "ok", "data": {"topic_id": fake_tid, "label": "T300", "started": True}}

            tue_0902 = _ts(2026, 12, 8, 9, 2)
            with mock.patch.object(butler_topics, "topic_start", side_effect=fake_topic_start):
                feature.tick(self.ctx, now=tue_0902)
                # Second tick in the same slot must be idempotent (no second call).
                feature.tick(self.ctx, now=_ts(2026, 12, 8, 9, 10))

            self.assertEqual(len(seen_requests), 1)
            req = seen_requests[0]
            self.assertEqual(req.args["title"], "12-08看题：每日RLCR精读")
            self.assertEqual(req.args["prompt"], "执行 2026-12-08 (周二) 每日看题")
            self.assertEqual(req.args["workspace"], "workspace")
            self.assertEqual(req.args["_project_id"], pid)
            self.assertTrue(req.args["_scheduled"])

            proj = projects.read_record(self.state_dir, pid)
            self.assertIn(fake_tid, proj["threads"])
            self.assertEqual(proj["wakes"]["streak"], 0)
            self.assertEqual(proj["wakes"]["recent"], [])

            st = records.read_state(self.state_dir)["rules"]["rlcr-daily"]
            self.assertEqual(st["last_status"], "done")
            self.assertEqual(st["last_topic_id"], fake_tid)
            self.assertNotIn("pending", st)

    def test_uncertain_never_auto_replays(self):
        with mock.patch.dict(os.environ, {"COVEY_SCHEDULED_TOPICS": "1"}, clear=False):
            self._write_rules([{
                "id": "rlcr-daily",
                "enabled": True,
                "weekdays": [1, 2, 3, 4, 5, 6],
                "time": "09:00",
                "title": "{mm}-{dd}看题",
                "prompt": "跑看题",
            }])
            feature = ScheduledTopics(self.runtime, self.env)
            tue_0901 = _ts(2026, 12, 8, 9, 1)
            with mock.patch.object(butler_topics, "topic_start", side_effect=RuntimeError("network timeout")) as mocked:
                feature.tick(self.ctx, now=tue_0901)
                feature.tick(self.ctx, now=_ts(2026, 12, 8, 9, 5))
            self.assertEqual(mocked.call_count, 1)
            st = records.read_state(self.state_dir)["rules"]["rlcr-daily"]
            self.assertEqual(st["last_status"], "uncertain")
            self.assertEqual(st["pending"]["status"], "uncertain")

    def test_stale_submitting_after_crash_marks_uncertain_without_replay(self):
        with mock.patch.dict(os.environ, {"COVEY_SCHEDULED_TOPICS": "1"}, clear=False):
            self._write_rules([{
                "id": "rlcr-daily",
                "enabled": True,
                "weekdays": [1, 2, 3, 4, 5, 6],
                "time": "09:00",
                "title": "{mm}-{dd}看题",
                "prompt": "跑看题",
            }])
            slot = _ts(2026, 12, 8, 9, 0)
            records.update_state(self.state_dir, lambda s: {
                **s,
                "rules": {"rlcr-daily": {"pending": {"slot": slot, "status": "submitting", "request_id": "sched-abc"}}},
            })
            feature = ScheduledTopics(self.runtime, self.env)
            with mock.patch.object(butler_topics, "topic_start") as mocked:
                feature.tick(self.ctx, now=_ts(2026, 12, 8, 9, 10))
            mocked.assert_not_called()
            st = records.read_state(self.state_dir)["rules"]["rlcr-daily"]
            self.assertEqual(st["last_status"], "uncertain")

    def test_scheduled_handed_and_reset_wakes(self):
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}, clear=False):
            pid = self._create_project(streak=28)
            req = Request(
                id="sched-1234567890abcdef1234",
                tool="topic_start",
                args={"_scheduled": True, "_project_id": pid, "_project_name": "看case专项"},
                job_key="",
                created_at=1.0,
            )
            owner, items = butler_topics.handed(self.env, req, SimpleNamespace())
            self.assertEqual(owner.lead, "看case专项")
            self.assertEqual(items, [])
            project_loop.reset_wakes(self.state_dir, pid)
            proj = projects.read_record(self.state_dir, pid)
            self.assertEqual(proj["wakes"]["streak"], 0)

    def test_worker_loop_uses_real_runtime_shutdown(self):
        runtime = Runtime(script_path=Path(__file__))
        feature = ScheduledTopics(runtime, self.env)
        ticked = []

        def fake_tick(_ctx):
            ticked.append(True)
            runtime.shutdown.set()

        with mock.patch("covey.app.scheduled_topics.START_WAIT", 0), \
             mock.patch("covey.app.scheduled_topics.TICK", 0.01), \
             mock.patch.object(feature, "tick", side_effect=fake_tick):
            feature._loop(self.ctx)
        self.assertEqual(ticked, [True])


if __name__ == "__main__":
    unittest.main()
