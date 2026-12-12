"""会话体检 on the web page (app/web/web_session.py, data contract v47): the butler's and a lead's session, how often it was
compacted, why it is new and what the next turn does to it."""
from __future__ import annotations

import dataclasses
import unittest
from pathlib import Path

from support.records import state_dir, write_job, write_topic

from covey.app.web import web_session
from covey.app.butler import compaction, idle_compaction
from covey.app.project import project_lead
from covey.core import butler_settings
from covey.core.state import write_json

BUTLER = "b" * 32
LEAD = "c" * 32
NOW = 1_800_000_000.0


def turn(job_id, session="s1", tokens=None, status="done", at=None, **fields):
    """A started turn's record: begun at ``at`` (else job_id minutes before NOW), ended a minute later."""
    begun = NOW - 3600 + job_id * 120 if at is None else at
    timings = {"backend_started": begun}
    if status not in ("running", "queued"):
        timings["execution_finished"] = begun + 60
    record = {"job_id": job_id, "session_id": session, "status": status, "timings": timings, **fields}
    if tokens is not None:
        record["context_tokens"] = tokens
    return record


class RunTest(unittest.TestCase):
    def test_the_session_is_the_newest_and_the_turns_before_it_on_the_same_one(self):
        records = [turn(1, "s0"), turn(2, "s1"), {"job_id": 3, "status": "failed"}, turn(4, "s1"), turn(5, "s1")]
        run, before = web_session.run_of(records)
        self.assertEqual([record["job_id"] for record in run], [2, 4, 5])  # One that never started neither breaks nor adds.
        self.assertEqual(before["job_id"], 1)
        self.assertEqual(web_session.run_of([{"job_id": 1, "status": "queued"}]), ([], None))

    def test_why_a_session_is_new(self):
        first = turn(2, "s1", harness_id="agy", binding_revision=2)
        self.assertEqual(web_session.started_why(first, None), "")  # The topic's first.
        self.assertEqual(web_session.started_why(first, turn(1, "s0", harness_id="claude", binding_revision=1)), "binding")
        self.assertEqual(web_session.started_why(first, turn(1, "s0", status="failed", harness_id="agy", binding_revision=2)), "prev_failed")
        self.assertEqual(web_session.started_why(first, turn(1, "s0", harness_id="agy", binding_revision=2)), "")
        # A lead's turn says why itself (app/project/project_lead.py settle_session).
        self.assertEqual(web_session.started_why(turn(2, "s1", session_rebuild_reason="tokens"), turn(1, "s0")), "tokens")

    def test_compactions_are_counted_from_the_turns_and_the_idle_one_after_the_last(self):
        run = [turn(1, tokens=100_000), turn(2, tokens=190_000), turn(3, tokens=60_000),  # Fell by 30% or more: one between.
               turn(4, tokens=90_000, compactions=2), turn(5, tokens=80_000, compaction_requested={"at": 1})]
        count, at = web_session.compactions(run, {})
        self.assertEqual(count, 1 + 2 + 1)
        self.assertEqual(at, run[-1]["timings"]["backend_started"])
        # The idle compaction between turns 2 and 3 gives that one its own time; one after the last adds itself.
        between = run[1]["timings"]["execution_finished"] + 5
        self.assertEqual(web_session.compactions(run[:3], {"at": between, "session_id": "s1"}), (1, between))
        after = run[-1]["timings"]["execution_finished"] + 90
        self.assertEqual(web_session.compactions(run, {"at": after, "session_id": "s1"}), (5, after))
        self.assertEqual(web_session.compactions(run, {"at": after, "session_id": "other"})[0], 4)  # Another session's.
        self.assertEqual(web_session.compactions(run[:2], {}), (0, None))


class ButlerTest(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        write_topic(self.state, topic_id=BUTLER, main_thread=True, harness_id="claude")
        butler_settings.save(self.state, dataclasses.replace(butler_settings.load(self.state), compact_tokens=150_000))
        self.folder = Path(self.state) / "topics" / BUTLER

    def health(self, records, running=False):
        return web_session.health(self.state, BUTLER, records, butler=True, running=running, now=NOW)

    def test_under_the_line_it_goes_on(self):
        found = self.health([turn(1, "s0", status="failed"), turn(2, tokens=50_000), turn(3, tokens=67_000)])
        self.assertEqual(found["mode"], "compact")
        self.assertEqual(found["threshold"], 150_000)
        self.assertEqual((found["turns"], found["tokens"], found["compactions"], found["compacted_at"]), (2, 67_000, 0, None))
        self.assertEqual(found["started_why"], "prev_failed")
        self.assertEqual(found["next"], {"code": "below", "what": "none", "when": ""})
        self.assertNotIn("idle_reset", found)
        self.assertEqual(self.health([]), {})

    def test_its_compaction_requests_and_the_compaction_under_way(self):
        records = [turn(1, tokens=160_000)]
        self.assertEqual(self.health(records)["next"]["code"], "over")  # Past the line, nothing asked: not between turns here.
        request = self.folder / compaction.FLAG
        write_json(request, {"at": NOW, "tokens": 160_000, "threshold": 150_000, "idle": True})
        self.assertEqual(self.health(records)["next"], {"code": "idle", "what": "compact", "when": "idle"})
        write_json(request, {"at": NOW, "tokens": 230_000, "threshold": 150_000, "idle": True})
        self.assertEqual(self.health(records)["next"]["code"], "fallback")
        write_json(request, {"at": NOW, "tokens": 160_000, "threshold": 150_000, "idle": True, "failed": True})
        self.assertEqual(self.health(records)["next"], {"code": "failed", "what": "compact", "when": "before_turn"})
        write_json(request, {"at": NOW, "job_id": 1, "click": ""})
        self.assertEqual(self.health(records)["next"]["code"], "pending")
        mark = idle_compaction.run_dir(self.state, BUTLER) / idle_compaction.MARK
        write_json(mark, {"request_path": str(request), "started_at": NOW})
        self.assertEqual(self.health(records)["next"], {"code": "compacting", "what": "compact", "when": "now"})
        self.assertEqual(self.health(records, running=True)["next"], {"code": "running", "what": "none", "when": "after_turn"})

    def test_compacted_since_its_last_turn_and_the_line_off(self):
        records = [turn(1, tokens=170_000)]
        ended = records[0]["timings"]["execution_finished"]
        write_json(self.folder / idle_compaction.COMPACTED, {"at": ended + 200, "session_id": "s1", "job": "x"})
        found = self.health(records)
        self.assertEqual(found["next"]["code"], "compacted")
        self.assertEqual((found["compactions"], found["compacted_at"]), (1, ended + 200))
        butler_settings.save(self.state, dataclasses.replace(butler_settings.load(self.state), compact_tokens=0))
        found = self.health(records)
        self.assertEqual((found["threshold"], found["next"]["code"]), (0, "off"))


class LeadTest(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)

    def health(self, records, model="claude-opus-5", now=NOW, running=False):
        return web_session.health(self.state, LEAD, records, butler=False, model=model, running=running, now=now)

    def test_lead_uses_window_mode_and_reports_idle_model_or_window_high(self):
        records = [turn(1, "s0", tokens=310_000, model="claude-opus-5"),
                   turn(2, tokens=240_000, context_window=1_000_000, model="claude-opus-5",
                        session_rebuild_reason="tokens"),
                   turn(3, tokens=480_000, context_window=1_000_000, model="claude-opus-5")]
        found = self.health(records)
        self.assertEqual((found["mode"], found["threshold"], found["idle_reset"], found["window"]),
                         ("window", 0, project_lead.RESET_IDLE, 1_000_000))
        self.assertEqual((found["turns"], found["started_why"], found["tokens"]), (2, "tokens", 480_000))
        self.assertEqual(found["next"], {"code": "below", "what": "none", "when": ""})
        self.assertEqual(found["ended_at"], records[-1]["timings"]["execution_finished"])

        # High context near model window reports window_high (aligned with ordinary topics), not token rebuild.
        high = records + [turn(4, tokens=750_000, context_window=1_000_000, model="claude-opus-5")]
        self.assertEqual(self.health(high)["next"], {"code": "window_high", "what": "none", "when": ""})

        # Idle over 24h and model change still trigger rebuild and take precedence over window_high.
        self.assertEqual(self.health(high, now=NOW + 25 * 3600)["next"]["code"], "idle_day")
        moved = self.health(high, model="claude-sonnet-5")["next"]
        self.assertEqual((moved["code"], moved["what"]), ("model", "rebuild"))
        self.assertTrue(moved["before"] and moved["after"] and moved["before"] != moved["after"])

        # Manual pre-turn compaction flag still shows pending when not rebuilding.
        flag = self.state / "topics" / LEAD / compaction.FLAG
        write_json(flag, {"at": NOW})
        self.assertEqual(self.health(records)["next"], {"code": "pending", "what": "compact", "when": "before_turn"})
        flag.unlink()

        running = self.health(records + [turn(4, status="running", model="claude-opus-5")], running=True)
        self.assertEqual((running["next"]["code"], running["ended_at"], running["tokens"]), ("running", None, 480_000))

    def test_rebuild_reads_the_records_it_is_given_as_it_reads_its_own(self):
        # app/project/project_lead.py rebuild with ``records`` (the page's) says what it says reading them from the state.
        write_job(self.state, "lead-1", topic_id=LEAD, chat_id="oc_x", job_id=1, status="done", model="claude-opus-5",
                  context_tokens=600_000, session_id="s1", timings={"execution_finished": NOW - 25 * 3600})
        from covey.core.jobs import topic_job_records

        records = topic_job_records(self.state, LEAD)
        self.assertEqual(project_lead.rebuild(self.state, LEAD, "", "claude-opus-5", NOW, "s1", records=records),
                         project_lead.rebuild(self.state, LEAD, "", "claude-opus-5", NOW, "s1"))
        self.assertEqual(project_lead.rebuild(self.state, LEAD, "", "claude-opus-5", NOW, "s1", records=records)[0], "idle")
        self.assertEqual(project_lead.rebuild(self.state, LEAD, "", "claude-opus-5", NOW, "s1", records=[]), ("", ""))


class TopicTest(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        self.topic = "d" * 32

    def health(self, records, running=False):
        return web_session.health(self.state, self.topic, records, butler=False, lead=False, running=running, now=NOW)

    def test_ordinary_topic_uses_window_mode_metrics_and_breakdown(self):
        bd = {"estimated": True, "total": 520_000, "items": [
            {"key": "tools", "tokens": 312_000, "pct": 60},
            {"key": "chat", "tokens": 130_000, "pct": 25},
            {"key": "system", "tokens": 52_000, "pct": 10, "residual": True},
            {"key": "rules", "tokens": 26_000, "pct": 5},
        ]}
        records = [
            turn(1, tokens=480_000, context_window=1_000_000, input_tokens=500_000, output_tokens=5_000, cache_read_tokens=400_000),
            turn(2, tokens=520_000, context_window=1_000_000, input_tokens=600_000, output_tokens=8_000, cache_read_tokens=510_000,
                 memory_ids=[{"n": "R1"}, {"n": "R2"}], context_breakdown=bd),
        ]
        found = self.health(records)
        self.assertEqual((found["mode"], found["threshold"], found["turns"], found["window"]), ("window", 0, 2, 1_000_000))
        self.assertNotIn("idle_reset", found)
        self.assertEqual(found["next"], {"code": "below", "what": "none", "when": ""})
        self.assertEqual(found["metrics"], {"cache_hit": 85.0, "delta": 40_000, "session_total": 1_113_000, "memory_count": 2})
        self.assertEqual(found["breakdown"], bd)

    def test_ordinary_topic_window_high_and_manual_compaction(self):
        high = [turn(1, tokens=720_000, context_window=1_000_000)]
        self.assertEqual(self.health(high)["next"], {"code": "window_high", "what": "none", "when": ""})
        folder = Path(self.state) / "topics" / self.topic
        write_json(folder / compaction.FLAG, {"at": NOW, "job_id": 1})
        self.assertEqual(self.health(high)["next"], {"code": "pending", "what": "compact", "when": "before_turn"})
        self.assertEqual(self.health(high, running=True)["next"]["code"], "running")

    def test_delta_skips_stale_turns_and_breakdown_deduplicates_keys(self):
        records = [
            turn(1, tokens=100_000),
            turn(2, tokens=150_000),
            turn(3, status="failed"),  # Latest ended turn has no context_tokens: delta must not report turn 2 - turn 1.
        ]
        found = self.health(records)
        self.assertNotIn("delta", found.get("metrics", {}))

        dup_bd = {"estimated": True, "total": 100_000, "items": [
            {"key": "tools", "tokens": 60_000, "pct": 60},
            {"key": "tools", "tokens": 20_000, "pct": 20},
            {"key": "chat", "tokens": 40_000, "pct": 40},
        ]}
        deduped = self.health([turn(1, tokens=100_000, context_breakdown=dup_bd)])
        self.assertEqual([it["key"] for it in deduped["breakdown"]["items"]], ["tools", "chat"])


if __name__ == "__main__":
    unittest.main()
