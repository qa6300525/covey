"""Unit tests for scripts/scan_invariants.py read-only invariant scanner."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

from support import REPO


def _load_scanner():
    spec = importlib.util.spec_from_file_location("scan_invariants", REPO / "scripts" / "scan_invariants.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class ScanInvariantsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scanner = _load_scanner()

    def test_detects_all_six_invariant_violation_categories_and_stays_read_only(self):
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            # 1) Terminal state inconsistencies.
            _write_json(state / "jobs" / "j1.json", {
                "key": "j1", "job_id": 1, "topic_id": "t1", "status": "continued",
                "user_text": "SECRET_PRIVATE_CHAT_TEXT", "final_text": "SECRET_REPLY_BODY",
            })
            _write_json(state / "jobs" / "j2.json", {
                "key": "j2", "job_id": 2, "topic_id": "t1", "status": "cancelled",
                "execution_status": "waiting_user", "delivery_ok": True,
            })
            # Normal failed/cancelled delivery notice (matching execution_status) must NOT be flagged.
            _write_json(state / "jobs" / "j_normal_fail.json", {
                "key": "j_normal_fail", "job_id": 22, "topic_id": "t1", "status": "failed",
                "execution_status": "failed", "delivery_ok": True, "final_text": "failed notice",
            })
            _write_json(state / "jobs" / "j_normal_cancel.json", {
                "key": "j_normal_cancel", "job_id": 23, "topic_id": "t1", "status": "cancelled",
                "execution_status": "cancelled", "delivery_ok": True, "final_text": "stopped notice",
            })
            _write_json(state / "jobs" / "j3.json", {
                "key": "j3", "job_id": 3, "topic_id": "t1", "status": "interrupted",
                "question_delivery_ok": False, "checkpoint_question_error": "pending",
            })
            _write_json(state / "jobs" / "j4.json", {
                "key": "j4", "job_id": 4, "topic_id": "t1", "status": "done",
                "policy_guard_finalized": True, "execution_status": "done",
                "native_resume_allowed": True, "verified_reply_authorized": True,
                "verified_reply_state": "ok", "auto_retry_state": "pending",
            })

            # 2) Dual retry conflicts.
            _write_json(state / "jobs" / "j5.json", {
                "key": "j5", "job_id": 5, "topic_id": "t2", "status": "failed",
                "auto_retry_state": "pending", "policy_retry_state": "submitting",
                "retried_by": "j6", "updated_at": now - 1000,
            })

            # 3) Missing project end receipt (active project, counted without receipt + orphaned retry_held).
            pid = "proj123456"
            _write_json(state / "projects" / f"{pid}.json", {
                "id": pid,
                "state": "active",
                "lead_topic_id": "lead_topic_1",
                "threads": ["member_t1"],
                "joined": {"member_t1": now - 5000},
                "token_jobs": ["j_miss", "j_ok"],
                "retry_held": {"j_held_dead": {"topic": "member_t1", "at": now - 1000}},
            })
            # Pre-join job ended before topic joined project must NOT be flagged.
            _write_json(state / "jobs" / "j_prejoin.json", {
                "key": "j_prejoin", "job_id": 9, "topic_id": "member_t1",
                "status": "done", "created_at": now - 9000, "updated_at": now - 8000,
            })
            _write_json(state / "jobs" / "j_miss.json", {
                "key": "j_miss", "job_id": 10, "topic_id": "member_t1",
                "status": "done", "created_at": now - 1000, "updated_at": now - 900,
            })
            _write_json(state / "jobs" / "j_held_dead.json", {
                "key": "j_held_dead", "job_id": 11, "topic_id": "member_t1",
                "status": "failed", "auto_retry_state": "cancelled",
                "created_at": now - 1000, "updated_at": now - 900,
            })
            _write_json(state / "jobs" / "j_ok.json", {
                "key": "j_ok", "job_id": 12, "topic_id": "member_t1",
                "status": "done", "created_at": now - 1000, "updated_at": now - 900,
            })
            rid = "end-" + hashlib.sha256(b"j_ok").hexdigest()[:16]
            _write_json(state / "projects" / pid / "inbox" / f"{rid}.json", {
                "id": rid, "kind": "thread_end", "thread": "member_t1", "job": "j_ok", "text": "done",
            })

            # 4) Ended job / frozen topic / ended project lead with open question.
            _write_json(state / "topics" / "frozen_t" / "topic.json", {
                "topic_id": "frozen_t", "frozen": True,
            })
            _write_json(state / "projects" / "endedproj1.json", {
                "id": "endedproj1", "state": "done", "lead_topic_id": "ended_lead_t",
            })
            _write_json(state / "questions" / "q1.json", {
                "token": "q1token", "job_key": "j2", "topic_id": "frozen_t", "status": "pending",
                "questions": [{"question": "SECRET_QUESTION_TEXT"}],
            })
            _write_json(state / "questions" / "q2.json", {
                "token": "q2token", "job_key": "missing_job", "topic_id": "ended_lead_t", "status": "uncertain",
            })

            # 5) Queue / run mismatch.
            _write_json(state / "queued" / "j2.json", {"key": "j2"})
            _write_json(state / "jobs" / "j_stuck_q.json", {
                "key": "j_stuck_q", "job_id": 20, "topic_id": "t3", "status": "queued", "updated_at": now - 600,
            })
            _write_json(state / "jobs" / "j_run_exited.json", {
                "key": "j_run_exited", "job_id": 21, "topic_id": "t3", "status": "running", "updated_at": now - 600,
            })
            _write_json(state / "runs" / "j_run_exited" / "done.json", {"ok": True})
            t_end = state / "turn-ends" / "stale_end.json"
            _write_json(t_end, {"key": "stale_end"})
            os.utime(t_end, (now - 600, now - 600))

            # 6) waiting_user without open/set_aside question.
            _write_json(state / "jobs" / "j_wait.json", {
                "key": "j_wait", "job_id": 30, "topic_id": "t4", "status": "waiting_user", "updated_at": now - 600,
            })

            before = sorted((str(p.relative_to(state)), p.stat().st_mtime_ns, p.stat().st_size)
                            for p in state.rglob("*") if p.is_file())
            report = self.scanner.scan_state_dir(state, now=now, stale_seconds=300, sample_limit=20)
            after = sorted((str(p.relative_to(state)), p.stat().st_mtime_ns, p.stat().st_size)
                           for p in state.rglob("*") if p.is_file())

            self.assertEqual(before, after, "scan_state_dir must be strictly read-only")
            totals = report["category_totals"]
            self.assertGreaterEqual(totals["terminal_state_inconsistency"], 4)
            self.assertGreaterEqual(totals["retry_state_conflict"], 4)
            self.assertEqual(totals["missing_project_end_receipt"], 2)
            self.assertEqual(report["counts"]["missing_project_end_receipt"]["counted_without_receipt_active_project"], 1)
            self.assertEqual(report["counts"]["missing_project_end_receipt"]["retry_held_orphaned"], 1)
            self.assertGreaterEqual(totals["ended_topic_open_question"], 4)
            self.assertEqual(totals["queue_job_mismatch"], 4)
            self.assertEqual(totals["waiting_user_without_question"], 1)

            rendered = json.dumps(report, ensure_ascii=False) + "\n" + self.scanner.format_markdown(report)
            self.assertNotIn("SECRET_PRIVATE_CHAT_TEXT", rendered)
            self.assertNotIn("SECRET_REPLY_BODY", rendered)
            self.assertNotIn("SECRET_QUESTION_TEXT", rendered)

    def test_clean_state_dir_reports_zero_violations(self):
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _write_json(state / "jobs" / "ok1.json", {
                "key": "ok1", "job_id": 1, "topic_id": "t1", "status": "done",
                "delivery_ok": True, "final_text": "ok", "updated_at": now - 10,
            })
            report = self.scanner.scan_state_dir(state, now=now)
            self.assertEqual(report["total_violations"], 0)
            self.assertEqual(self.scanner.main(["--state-dir", str(state), "--fail-on-violations"]), 0)


if __name__ == "__main__":
    unittest.main()
