"""Tests for covey/core/message_ref.py authoritative Feishu message ID checks."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.memory import memory_learn
from covey.app.steer.steering import Steering
from covey.core import message_ref, placement, text
from covey.core.deliveries import QUEUED_STEER, delivery_path, save_delivery


ALL_SYNTHETIC_SAMPLES = (
    "web-op123",
    "lead-proj1-4",
    "project-lead-proj1",
    "project-pause-proj1-1",
    "revisit-abcdef123456-1796480000-1",
    "cron-daily-1",
    "schedule-abc12345",
    "auto-retry-42-1",
    "policy-retry-42",
    "retry-42",
    "recall-om_x100abc",
    "collab-ask1",
    "requeue-tok123",
    "answer-tok123",
    "ask-abcdef1234567890",
    "main-tok123",
    "recover-op123",
    "quick-abcdef1234567890",
    "wake-1",
    "note-tok123",
    "talk-key1",
    "question-output-tok123",
    "review-1",
    "edit-web-op123-1796458598020",
    "edit-auto-retry-42-1-1796458598020",
    "om_x100abc-replacement-1796458598020",
    "edit-om_x100abc-replacement-1796458598020-1796458599000",
    "evt_card_click_998877",
    "not-a-feishu-id",
    "om_",
    "om_has space",
    "om_has/slash",
    "",
    None,
)

REAL_FEISHU_SAMPLES = (
    "om_x100b6133bbf81ca0ce5d23c92ddb9af",
    "om_1",
    "om_a-b",
    "  om_x100abc  ",
)


class MessageRefTest(unittest.TestCase):
    def test_real_feishu_ids_pass_and_synthetic_ids_fail(self):
        for real in REAL_FEISHU_SAMPLES:
            with self.subTest(real=real):
                self.assertTrue(message_ref.is_feishu_message_id(real))
                self.assertEqual(message_ref.feishu_message_id(real), real.strip())
                self.assertEqual(message_ref.feishu_reply_id(real), real.strip())
                self.assertFalse(message_ref.is_synthetic_message_id(real))

        for fake in ALL_SYNTHETIC_SAMPLES:
            with self.subTest(fake=fake):
                self.assertFalse(message_ref.is_feishu_message_id(fake))
                self.assertFalse(message_ref.is_feishu_message_id(fake, unwrap_edit=True))
                self.assertEqual(message_ref.feishu_message_id(fake), "")
                self.assertEqual(message_ref.feishu_reply_id(fake), "")

    def test_edit_wrapper_unwrapping(self):
        wrapped = "edit-om_x100abc-1796458598020"
        nested = "edit-edit-om_a-b-1796458598020-1796458599000"
        self.assertFalse(message_ref.is_feishu_message_id(wrapped))
        self.assertTrue(message_ref.is_feishu_message_id(wrapped, unwrap_edit=True))
        self.assertEqual(message_ref.unwrap_edit_id(wrapped), "om_x100abc")
        self.assertEqual(message_ref.unwrap_edit_id(nested), "om_a-b")
        self.assertEqual(message_ref.feishu_reply_id(wrapped), "om_x100abc")
        self.assertEqual(message_ref.feishu_reply_id(nested), "om_a-b")
        self.assertEqual(message_ref.unwrap_edit_id("edit-"), "")
        self.assertEqual(message_ref.unwrap_edit_id("edit-only-"), "")
        self.assertTrue(message_ref.is_synthetic_message_id("edit-"))

    def test_every_declared_synthetic_prefix_is_rejected_by_normalize_and_feishu(self):
        for prefix in message_ref.SYNTHETIC_MESSAGE_PREFIXES:
            sample = f"{prefix}sample-1"
            with self.subTest(prefix=prefix):
                self.assertTrue(message_ref.is_synthetic_message_id(sample))
                self.assertFalse(message_ref.is_feishu_message_id(sample, unwrap_edit=True))
                self.assertEqual(message_ref.normalize_reply_target(sample), "")
                self.assertEqual(message_ref.feishu_reply_id(sample), "")

    def test_replacement_suffix_is_treated_as_synthetic(self):
        rep = "om_x100abc-replacement-1796458598020"
        self.assertTrue(message_ref.is_synthetic_message_id(rep))
        self.assertFalse(message_ref.is_feishu_message_id(rep))
        self.assertEqual(message_ref.normalize_reply_target(rep), "")
        self.assertEqual(message_ref.feishu_reply_id(rep), "")

    def test_text_reexports_and_memory_learn_bridge_ids_stay_aligned(self):
        self.assertIs(text.feishu_reply_id, message_ref.feishu_reply_id)
        self.assertIs(text.normalize_reply_target, message_ref.normalize_reply_target)
        self.assertIs(text.is_feishu_message_id, message_ref.is_feishu_message_id)
        for owner_prefix in message_ref.OWNER_SYNTHETIC_PREFIXES:
            self.assertNotIn(owner_prefix, memory_learn.BRIDGE_IDS)
            self.assertTrue(message_ref.is_synthetic_message_id(f"{owner_prefix}sample-1"))
            self.assertFalse(message_ref.is_feishu_message_id(f"{owner_prefix}sample-1"))
        for prefix in ("revisit-", "main-", "review-", "lead-", "auto-retry-", "policy-retry-", "recover-", "collab-"):
            self.assertIn(prefix, memory_learn.BRIDGE_IDS)

    def test_placement_marked_matches_quiet_for_edited_feishu_message(self):
        job = {"chat_id": "oc_1", "topic_id": "butler", "message_id": "edit-om_x100abc-1796458598020"}
        with mock.patch("covey.core.placement.quiet", return_value=True):
            self.assertTrue(placement.marked(Path("/nonexistent"), job))
        synth = {"chat_id": "oc_1", "topic_id": "butler", "message_id": "web-op1"}
        with mock.patch("covey.core.placement.quiet", return_value=True):
            self.assertFalse(placement.marked(Path("/nonexistent"), synth))

    def test_steering_acknowledge_arrival_skips_synthetic_ids_and_unwraps_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ctx = SimpleNamespace(state_dir=state, profile="named")
            messenger = mock.Mock()
            messenger.react.return_value = "r_1"
            runtime = SimpleNamespace(log=lambda _: None)
            steer = Steering(
                mock.Mock(),
                runtime=runtime,
                messenger=messenger,
                cards=mock.Mock(),
                record_job_state=mock.Mock(),
                enqueue_chat_job=mock.Mock(),
            )

            web_job = SimpleNamespace(topic_id="t1", job_id=1, top_message="")
            save_delivery(delivery_path(state, "t1", QUEUED_STEER + "web-op1"), {"status": "sent"})
            self.assertFalse(steer.acknowledge_arrival(ctx, web_job, "web-op1"))
            messenger.react.assert_not_called()

            edit_mid = "edit-om_x100abc-1796458598020"
            save_delivery(delivery_path(state, "t1", QUEUED_STEER + edit_mid), {"status": "sent"})
            self.assertTrue(steer.acknowledge_arrival(ctx, web_job, edit_mid))
            messenger.react.assert_called_once_with("named", "om_x100abc", "DONE")


if __name__ == "__main__":
    unittest.main()
