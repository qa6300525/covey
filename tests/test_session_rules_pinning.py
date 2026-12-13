"""Per-session system-rules text pinning in T102 (P0-3 / S2) and 4-tuple start_refusal hook."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from support import make_context, quiet
from support.fake_backends import InstructedBackend
from support.records import write_job
from support.world import harness_app

from covey.app.prompts import RESUME_RULES_SAME
from covey.app.sessions import SYSTEM_RULES_DIR, mark_system_rules, pinned_system_rules, started_with_system_rules
from covey.backends.claude.bridge import CLAUDE_SPEC
from covey.backends.claude.sessions import ClaudeSessionStore
from covey.core import topic_first
from covey.core.checkpoint import PARALLEL_RULE
from covey.core.jobs import BridgeReplyJob as ReplyJob, find_job_record
from covey.core.session_guard import finish_native_session


class SessionRulesPinningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="session-rules-pinning-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def _run_turn(self, backend, sid: str | None = None, *, job_id: int = 1, message_id: str = "om1",
                  user_text: str = "检查代码"):
        app = harness_app(CLAUDE_SPEC, backend, ClaudeSessionStore())
        quiet(app)
        ctx = make_context(self.root, topic_id="t" * 32)
        job = ReplyJob(job_id=job_id, user_text=user_text, chat_id="oc", message_id=message_id,
                       timeout=0, topic_id=ctx.topic_id)
        job.session_id = sid
        job.checkpoint_path = str(self.root / "checkpoint.json")
        result = app.runs.generate_reply_for_worker(ctx, job, sid, None)
        for claimed in job.native_session_claims:
            finish_native_session(ctx, CLAUDE_SPEC.name, claimed, job.bridge_run_id, True)
        return ctx, job, result

    def test_new_session_pins_rules_text(self) -> None:
        sid = str(uuid.uuid4())
        backend = InstructedBackend(note="initial sandbox note", sid=sid)
        ctx, _, _ = self._run_turn(backend, None, job_id=1, message_id="om1")

        self.assertTrue(started_with_system_rules(ctx, CLAUDE_SPEC.name, sid))
        pinned = pinned_system_rules(ctx, CLAUDE_SPEC.name, sid)
        self.assertIsNotNone(pinned)
        self.assertEqual(pinned, backend.instructions[-1])
        self.assertIn("initial sandbox note", pinned)

        marks = list((self.root / "state" / SYSTEM_RULES_DIR).glob("*.json"))
        self.assertEqual(len(marks), 1)
        saved = json.loads(marks[0].read_text())
        self.assertEqual(saved["rules_text"], backend.instructions[-1])

    def test_resumed_session_keeps_pinned_system_rules_and_puts_updated_fixed_rules_in_turn_context(self) -> None:
        sid = str(uuid.uuid4())
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            b1 = InstructedBackend(note="note-v1", sid=sid)
            ctx, job1, _ = self._run_turn(b1, None, job_id=1, message_id="om1")
            initial_system = b1.instructions[-1]
            write_job(ctx.state_dir, "om1", job_id=1, topic_id=ctx.topic_id, chat_id="oc",
                      backend="claude", status="done", session_id=sid)

        # Flip COVEY_TOPIC_FIRST and change runtime note mid-session: system_rules stays byte-for-byte identical,
        # while the updated fixed_rules travel in the turn context (prompt).
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "1"}):
            b2 = InstructedBackend(note="note-v2", sid=sid)
            ctx, job2, _ = self._run_turn(b2, sid, job_id=2, message_id="om2", user_text="继续处理")
            self.assertEqual(b2.instructions[-1], initial_system)
            self.assertNotIn("note-v2", b2.instructions[-1])
            self.assertIn("note-v2", b2.prompts[-1])
            self.assertIn(PARALLEL_RULE, b2.prompts[-1])
            # Pinned rules_text on disk remains the initial one.
            self.assertEqual(pinned_system_rules(ctx, CLAUDE_SPEC.name, sid), initial_system)

            rec2 = find_job_record(ctx.state_dir, "om2") or {}
            write_job(ctx.state_dir, "om2", job_id=2, topic_id=ctx.topic_id, chat_id="oc",
                      backend="claude", status="done", session_id=sid,
                      rules_digest=rec2.get("rules_digest"), rules_whole=rec2.get("rules_whole"))

            # Subsequent resumed turn with no further change deduplicates via RESUME_RULES_SAME.
            b3 = InstructedBackend(note="note-v2", sid=sid)
            self._run_turn(b3, sid, job_id=3, message_id="om3", user_text="再看下")
            self.assertEqual(b3.instructions[-1], initial_system)
            self.assertIn(RESUME_RULES_SAME, b3.prompts[-1])
            self.assertNotIn("note-v2", b3.prompts[-1])

    def test_legacy_v1_mark_without_rules_text_backfills_cleanly(self) -> None:
        sid = str(uuid.uuid4())
        ctx = make_context(self.root, topic_id="t" * 32)
        mark_system_rules(ctx, CLAUDE_SPEC.name, sid)
        self.assertTrue(started_with_system_rules(ctx, CLAUDE_SPEC.name, sid))
        self.assertIsNone(pinned_system_rules(ctx, CLAUDE_SPEC.name, sid))

        # First resumed turn on legacy v1 mark computes current_fixed and backfills rules_text.
        b1 = InstructedBackend(note="backfilled-v1", sid=sid)
        self._run_turn(b1, sid, job_id=2, message_id="om2")
        backfilled = pinned_system_rules(ctx, CLAUDE_SPEC.name, sid)
        self.assertEqual(backfilled, b1.instructions[-1])
        self.assertIn("backfilled-v1", backfilled)

        # Calling mark_system_rules again with different text never overwrites an existing pin.
        mark_system_rules(ctx, CLAUDE_SPEC.name, sid, "should-not-overwrite")
        self.assertEqual(pinned_system_rules(ctx, CLAUDE_SPEC.name, sid), backfilled)

        # Next resumed turn with changed fixed_rules stays pinned to the backfilled text.
        b2 = InstructedBackend(note="changed-later", sid=sid)
        self._run_turn(b2, sid, job_id=3, message_id="om3")
        self.assertEqual(b2.instructions[-1], backfilled)
        self.assertIn("changed-later", b2.prompts[-1])

    def test_four_tuple_start_refusal_populates_limit_group(self) -> None:
        backend = InstructedBackend(sid=str(uuid.uuid4()))
        backend.start_refusal = lambda _ctx: ("rate_limited", "账号额度均已用尽", 1_800_000_123, {"group": "claude"})
        _, _, res = self._run_turn(backend, None, job_id=1, message_id="om_refused_reset")
        self.assertTrue(res.is_error)
        self.assertEqual(res.outcome.error_code, "rate_limited")
        self.assertEqual(res.failure_detail, "账号额度均已用尽")
        self.assertEqual(res.limit, {"group": "claude", "reset_at": 1_800_000_123})

        # Without reset_at, extra dict fields still populate limit.
        backend.start_refusal = lambda _ctx: ("rate_limited", "账号额度均已用尽", None, {"group": "gemini"})
        _, _, res_no_reset = self._run_turn(backend, None, job_id=2, message_id="om_refused_no_reset")
        self.assertTrue(res_no_reset.is_error)
        self.assertEqual(res_no_reset.limit, {"group": "gemini"})

        # Classic 3-tuple continues to work unchanged.
        backend.start_refusal = lambda _ctx: ("rate_limited", "限流中", 1_800_000_999)
        _, _, res_three = self._run_turn(backend, None, job_id=3, message_id="om_refused_three")
        self.assertEqual(res_three.limit, {"reset_at": 1_800_000_999})


if __name__ == "__main__":
    unittest.main()
