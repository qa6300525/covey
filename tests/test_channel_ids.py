"""Tests for cross-channel ID namespaces (core/channel_ids.py) and refactored prefix call sites."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import submission
from covey.app.butler import butler_asks, butler_topics
from covey.app.project import project_lead, project_tools, projects as project_flow
from covey.app.questions import question_display
from covey.core import channel_ids, failure, harness, message_ref, placement, spaces, topics, turn_source
from covey.core.jobs import upsert_job_record


class ChannelIdsNamespaceTest(unittest.TestCase):
    def test_feishu_ids_stay_prefix_free_and_preserve_topic_hashes(self):
        chat_id = "oc_test_chat_1"
        actor_id = "ou_test_owner_1"
        msg_id = "om_test_msg_1"
        self.assertEqual(channel_ids.make_chat_id("feishu", "acct-1", chat_id), chat_id)
        self.assertEqual(channel_ids.make_actor_id("feishu", "acct-1", actor_id), actor_id)
        self.assertEqual(channel_ids.make_message_id("feishu", "acct-1", msg_id), msg_id)
        self.assertEqual(channel_ids.parse_channel(chat_id), "feishu")
        self.assertEqual(channel_ids.parse_channel(actor_id), "feishu")
        self.assertEqual(channel_ids.parse_channel(msg_id), "feishu")
        self.assertEqual(channel_ids.parse_channel(f"edit-{msg_id}-1796458598020"), "feishu")
        # Legacy topic hash remains identical because Feishu chat_id and root_id are untouched.
        self.assertEqual(topics.topic_key(chat_id, msg_id), topics.topic_key("oc_test_chat_1", "om_test_msg_1"))

    def test_web_and_external_ids_are_colon_free_and_within_chat_id_pattern(self):
        self.assertEqual(channel_ids.make_chat_id("web", "", ""), "ch_web_owner")
        self.assertEqual(channel_ids.make_actor_id("web", "", ""), "u_local_owner")
        self.assertEqual(channel_ids.make_message_id("web", "", "op99"), "web-op99")
        self.assertEqual(channel_ids.parse_channel("ch_web_owner"), "web")
        self.assertEqual(channel_ids.parse_channel("u_local_owner"), "web")
        self.assertEqual(channel_ids.parse_channel("web-op99"), "web")

        ext_chat = channel_ids.make_chat_id("wechat", "bot-alpha", "peer_user@im.example")
        ext_actor = channel_ids.make_actor_id("wechat", "bot-alpha", "peer_user@im.example")
        ext_msg = channel_ids.make_message_id("wechat", "bot-alpha", "msg.raw.999999999999999999999999999999")
        for value in (ext_chat, ext_actor, ext_msg):
            self.assertNotIn(":", value)
            self.assertNotIn("@", value)
            self.assertTrue(spaces.CHAT_ID.fullmatch(value), value)
            self.assertEqual(channel_ids.parse_channel(value), "wechat")
        self.assertTrue(ext_chat.startswith("ch_wechat__"))
        self.assertTrue(ext_actor.startswith("u_wechat__"))
        self.assertTrue(ext_msg.startswith("m_wechat__"))
        self.assertTrue(channel_ids.is_external_message_id(ext_msg))
        self.assertTrue(channel_ids.is_external_message_id(f"edit-{ext_msg}-1796458598020"))
        self.assertFalse(message_ref.is_synthetic_message_id(ext_msg))
        self.assertFalse(message_ref.is_feishu_message_id(ext_msg))
        self.assertEqual(message_ref.normalize_reply_target(ext_msg), ext_msg)
        self.assertEqual(message_ref.normalize_reply_target(f"edit-{ext_msg}-1796458598020"), ext_msg)

    def test_invalid_inputs_are_rejected(self):
        self.assertEqual(channel_ids.normalize_slug("WeChat"), "wechat")
        for bad_slug in ("", "1bad", "bad slug", "has:colon", "under_score"):
            with self.assertRaises(ValueError):
                channel_ids.normalize_slug(bad_slug)
        with self.assertRaises(ValueError):
            channel_ids.make_chat_id("feishu", "", "bad chat")
        with self.assertRaises(ValueError):
            channel_ids.make_actor_id("feishu", "", "not_open_id")
        with self.assertRaises(ValueError):
            channel_ids.make_message_id("feishu", "", "web-1")
        with self.assertRaises(ValueError):
            channel_ids.normalize_key("")

    def test_direct_message_and_actor_predicates_reject_synthetic_ids(self):
        ext_msg = channel_ids.make_message_id("feishup", "acct-2", "msg123")
        for good in ("om_abc123", "edit-om_abc123-1796458598020", "web-op123", "edit-web-op123-1796458598020",
                     ext_msg, f"edit-{ext_msg}-1796458598020"):
            with self.subTest(good=good):
                self.assertTrue(channel_ids.is_owner_direct_message_id(good))
        self.assertFalse(channel_ids.is_owner_direct_message_id("edit-om_abc123-1796458598020", include_edit=False))

        for bad in ("", None, "om_", "web-", "m_bad", "om_1-replacement-1796458598020",
                    "edit-om_1-replacement-1796458598020-1796458599000", "edit-", "talk-1", "answer-abc"):
            with self.subTest(bad=bad):
                self.assertFalse(channel_ids.is_owner_direct_message_id(bad))
        for prefix in message_ref.BRIDGE_SYNTHETIC_PREFIXES:
            sample = f"{prefix}sample1"
            self.assertFalse(channel_ids.is_owner_direct_message_id(sample), sample)
            self.assertEqual(channel_ids.parse_channel(sample), "")

        ext_actor = channel_ids.make_actor_id("wechat", "bot1", "owner@im.example")
        self.assertTrue(channel_ids.is_feishu_open_id("ou_owner123"))
        self.assertFalse(channel_ids.is_feishu_open_id(ext_actor))
        self.assertTrue(channel_ids.is_actor_id("ou_owner123"))
        self.assertTrue(channel_ids.is_actor_id("u_local_owner"))
        self.assertTrue(channel_ids.is_actor_id(ext_actor))
        self.assertFalse(channel_ids.is_actor_id("member"))

        # Runtime-aware owner actor checks.
        rt_access = SimpleNamespace(access=SimpleNamespace(is_owner=lambda a: a == ext_actor))
        self.assertTrue(channel_ids.is_owner_actor_id(ext_actor, rt_access))
        self.assertFalse(channel_ids.is_owner_actor_id("ou_other", rt_access))
        rt_owner = SimpleNamespace(owner_open_id="ou_main")
        self.assertTrue(channel_ids.is_owner_actor_id("ou_main", rt_owner))
        self.assertTrue(channel_ids.is_owner_actor_id("u_local_owner", rt_owner))
        self.assertFalse(channel_ids.is_owner_actor_id("ou_stranger", rt_owner))


class RefactoredPrefixCallSitesTest(unittest.TestCase):
    def test_spaces_splits_feishu_open_id_and_actor_id(self):
        ext_actor = channel_ids.make_actor_id("wechat", "acct1", "owner@im.example")
        settings, notes = spaces.parse({
            "spaces": {
                "owner_accounts": ["ou_alias001", "u_local_owner", ext_actor],
                "notify_space": "ch_web_owner",
                "personal_groups": ["oc_room1", channel_ids.make_chat_id("wechat", "acct1", "room1")],
            }
        })
        self.assertEqual(notes, [])
        self.assertIn(ext_actor, settings.owner_accounts)
        self.assertIn("u_local_owner", settings.owner_accounts)
        self.assertEqual(settings.notify_space, "ch_web_owner")
        self.assertIs(spaces.OPEN_ID, channel_ids.FEISHU_OPEN_ID)

        with tempfile.TemporaryDirectory() as tmp:
            rec = spaces.note_group(Path(tmp), "oc_room1", names={ext_actor: "微信主人", "bad": "忽略"})
            self.assertEqual(rec["names"], {ext_actor: "微信主人"})

    def test_failure_is_owner_cancel_supports_non_feishu_owner_actors(self):
        ext_actor = channel_ids.make_actor_id("wechat", "bot1", "owner@im.example")
        self.assertTrue(failure.is_owner_cancel({"status": "cancelled", "cancel_requested_by": "ou_owner"}))
        self.assertTrue(failure.is_owner_cancel({"status": "cancelled", "cancel_requested_by": "u_local_owner"}))
        self.assertTrue(failure.is_owner_cancel({"status": "cancelled", "cancel_requested_by": ext_actor}))
        self.assertFalse(failure.is_owner_cancel({"status": "cancelled", "cancel_requested_by": "member"}))
        self.assertFalse(failure.is_owner_cancel({"status": "cancelled", "cancel_requested_by": "lead"}))

    def test_turn_source_placement_and_app_helpers_recognize_external_and_web_ids(self):
        ext_msg = channel_ids.make_message_id("wechat", "bot1", "m100")
        self.assertEqual(turn_source.level({"message_id": ext_msg}), turn_source.LEVEL_OWNER)
        self.assertEqual(turn_source.level({"message_id": "web-op1"}), turn_source.LEVEL_OWNER)
        self.assertEqual(turn_source.level({"message_id": "om_1"}), turn_source.LEVEL_OWNER)
        self.assertEqual(turn_source.level({"message_id": "main-1"}), turn_source.LEVEL_AGENT)

        butler_row = SimpleNamespace(role=placement.BUTLER_ROLE, layout=placement.AREA,
                                     row=placement.TABLE[(placement.AREA, placement.BUTLER_ROLE)])
        with mock.patch("covey.core.placement.plan", return_value=butler_row):
            self.assertTrue(placement.quiet(Path("/nonexistent"), {"message_id": ext_msg}))
            self.assertTrue(placement.quiet(Path("/nonexistent"), {"message_id": f"edit-{ext_msg}-1796458598020"}))
            self.assertFalse(placement.quiet(Path("/nonexistent"), {"message_id": "main-1"}))

        self.assertTrue(project_lead.owner_message({"message_id": ext_msg}))
        self.assertTrue(project_lead.owner_message({"message_id": "web-op1"}))
        self.assertFalse(project_lead.owner_message({"message_id": "main-1"}))

        self.assertTrue(butler_asks._owner_direct_message({"message_id": ext_msg}))
        self.assertTrue(butler_asks._owner_direct_message({"message_id": "talk-1"}))
        self.assertFalse(butler_asks._owner_direct_message({"message_id": "revisit-1"}))

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            topic = "a" * 64
            for i, mid in enumerate(("om_1", "web-op2", ext_msg, "main-1", "revisit-1"), 1):
                upsert_job_record(state, f"k{i}", topic_id=topic, chat_id="oc_1", job_id=i, message_id=mid, status="done")
            self.assertEqual(project_flow.rounds_for_topic(state, topic), 3)

            wake_rec = {
                "key": "wake-job",
                "topic_id": topic,
                "chat_id": "oc_1",
                "message_id": "wake-1",
                "turn_source": turn_source.make(
                    turn_source.WAKE,
                    asserted_by=turn_source.PARTY_OWNER,
                    origin={"message_id": ext_msg},
                ),
            }
            upsert_job_record(state, **{**wake_rec, "key": "wake-job"})
            self.assertTrue(project_tools.owner_there(state, "wake-job"))
            with mock.patch("covey.app.butler.butler_topics.projects.topic_project", return_value=None):
                self.assertEqual(butler_topics.start_words(state, wake_rec), butler_topics.butler_handoff.Asked())

        with mock.patch("covey.app.butler.relay_targets.origin_message", return_value=ext_msg):
            self.assertTrue(question_display.owner_started(Path("/nonexistent"), {"message_id": ext_msg}))
        with mock.patch("covey.app.butler.relay_targets.origin_message", return_value="web-op9"):
            self.assertTrue(question_display.owner_started(Path("/nonexistent"), {"message_id": "web-op9"}))

        topic_plan = SimpleNamespace(role=placement.TOPIC_ROLE, layout=placement.AREA,
                                     row=placement.TABLE[(placement.AREA, placement.TOPIC_ROLE)])
        job = SimpleNamespace(message_id=ext_msg, history_snapshot=[{"role": "assistant", "text": "ok"}])
        ctx = SimpleNamespace(state_dir=Path("/nonexistent"), topic_id="t1")
        with mock.patch("covey.app.submission.quick_seconds", return_value=15), \
                mock.patch("covey.app.submission.proxy_topic", return_value=False), \
                mock.patch("covey.app.submission.placement.plan", return_value=topic_plan):
            self.assertEqual(submission.quick_hold(ctx, job), 15)

    def test_bridge_context_defaults_channel_fields_for_cross_release_compat(self):
        ctx = harness.BridgeContext(
            profile="p1",
            workspace_name="w",
            default_workdir=Path("/tmp/w"),
            workdir=Path("/tmp/w"),
            state_dir=Path("/tmp/s"),
            history_path=Path("/tmp/h"),
            session_path=Path("/tmp/sess"),
            sessions_dir=Path("/tmp/sessions"),
            model="m",
            effort="medium",
            timeout=60,
            backend_cmd=["cmd"],
            skip_permissions=True,
        )
        self.assertEqual(ctx.channel, "feishu")
        self.assertEqual(ctx.account_id, "")
        ext_ctx = harness.BridgeContext(
            profile=None,
            workspace_name="w",
            default_workdir=Path("/tmp/w"),
            workdir=Path("/tmp/w"),
            state_dir=Path("/tmp/s"),
            history_path=Path("/tmp/h"),
            session_path=Path("/tmp/sess"),
            sessions_dir=Path("/tmp/sessions"),
            model="m",
            effort="medium",
            timeout=60,
            backend_cmd=["cmd"],
            skip_permissions=True,
            channel="wechat",
            account_id="bot-1",
        )
        self.assertEqual((ext_ctx.channel, ext_ctx.account_id), ("wechat", "bot-1"))


if __name__ == "__main__":
    unittest.main()
