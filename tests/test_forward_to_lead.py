"""Unit tests for Feishu merged-forward routing straight to a project lead and mention-based sender naming."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.butler.butler import Butler
from covey.app.project.project_slash import ProjectSlash
from covey.cards import project_slash as slash_cards
from covey.core import butler as butler_contract, card_limits, projects
from covey.feishu.forward import render_merge_forward_detail
from support.world import UnifiedCase


class FakeJob:
    def __init__(self, message_id: str, hold: float = 30.0) -> None:
        self.job_id = "101"
        self.message_id = message_id
        self.cancelled_before_start = False
        self.cancel_event = threading.Event()
        self.answer_finalized = False
        self.execution_started = False
        self.execution_lock = threading.Lock()
        self.start_held_until = time.time() + hold


class FakeJobs:
    def __init__(self) -> None:
        self._by_topic: dict[tuple[str, str], list] = {}

    def add(self, topic_id: str, chat_id: str, job) -> None:
        self._by_topic.setdefault((topic_id, chat_id), []).append(job)

    def topic_jobs(self, topic_id: str, chat_id: str) -> list:
        return list(self._by_topic.get((topic_id, chat_id), ()))


class FakeVoice:
    @staticmethod
    def key(prefix: str, mid: str) -> str:
        return f"{prefix}-{mid}"

    @staticmethod
    def safe_key(mid: str) -> str:
        return mid.replace("/", "_")


class FakeMessenger:
    def __init__(self) -> None:
        self.cards: list[tuple[str, dict]] = []
        self.messages: list[tuple[str, str]] = []
        self.updates: list[tuple[str, dict]] = []
        self._seq = 0

    def create_and_send_card(self, profile, chat, built, key, *, voice=None):
        self._seq += 1
        mid = f"om_card_{self._seq}"
        self.cards.append((mid, built))
        return f"cid_{self._seq}", mid

    def update_card_entity(self, profile, card_id, sequence, built, key, *, voice=None):
        self.updates.append((card_id, built))
        return True

    def put_card(self, profile, card_id, built, sequence, *, voice=None, key=""):
        self.updates.append((card_id, built))
        return True

    def send_message(self, profile, chat, text, key, *, voice=None):
        self.messages.append((chat, text))
        return "om_msg"


class FakeProjectTalk:
    def __init__(self) -> None:
        self.opened: list[tuple[str, str]] = []
        self.delivered_text: list[tuple[str, str]] = []

    def open_for(self, ctx, chat, record, mid):
        self.opened.append((chat, record["id"]))
        return True

    def deliver_text(self, ctx, chat, record, source, text, *, on_retry=None, event_id=""):
        self.delivered_text.append((record["id"], text))


def _make_project(state: Path, chat_id: str, pid: str, name: str, _lead_id: str = "") -> dict:
    rec = projects.new_record(chat_id=chat_id, name=name, project_id=pid, now=time.time())
    projects.create(state, rec)
    return rec


class ForwardNameResolutionTests(unittest.TestCase):
    def test_merge_forward_resolves_sender_names_from_sibling_mentions(self) -> None:
        detail = {
            "ok": True,
            "data": {
                "items": [
                    {
                        "message_id": "om_child_1",
                        "upper_message_id": "om_root",
                        "msg_type": "text",
                        "sender": {"sender_type": "user", "id": "ou_alice_12345678"},
                        "body": {"content": json.dumps({"text": "@_user_1 帮我看看这个报错"})},
                        "mentions": [{"key": "@_user_1", "id": "ou_bob_87654321", "name": "李雷"}],
                    },
                    {
                        "message_id": "om_child_2",
                        "upper_message_id": "om_root",
                        "msg_type": "text",
                        "sender": {"sender_type": "user", "id": "ou_bob_87654321"},
                        "body": {"content": json.dumps({"text": "@_user_1 已定位到根因"})},
                        "mentions": [{"key": "@_user_1", "id": "ou_alice_12345678", "name": "韩梅梅"}],
                    },
                ]
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            rendered = render_merge_forward_detail(detail, parent_message_id="om_root", media_dir=Path(tmp))
        self.assertIn("韩梅梅 (12345678)", rendered)
        self.assertIn("李雷 (87654321)", rendered)


class ForwardToLeadFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, {projects.ENV: "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _build_env(self, state: Path):
        jobs = FakeJobs()
        self.unregistered = []
        runtime = SimpleNamespace(
            jobs=jobs,
            shutdown=threading.Event(),
            log=lambda _msg: None,
            state_dir=state,
            access=SimpleNamespace(owner_chat=lambda: "oc_owner"),
            unregister_reply_job=self.unregistered.append,
        )
        topics = SimpleNamespace(runtime=runtime, apps={})
        butler = Butler(topics)
        messenger = FakeMessenger()
        voice = FakeVoice()
        env = SimpleNamespace(runtime=runtime, messenger=messenger, voice=voice, topics=topics)
        talk = FakeProjectTalk()
        slash = ProjectSlash(env, talk, butler=butler)
        ctx = SimpleNamespace(state_dir=state, profile="default")
        return butler, slash, jobs, messenger, ctx

    def test_slash_p_claims_pending_merge_forward_and_cancels_butler_hold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            _make_project(state, chat, "projalpha1", "推理加速", "a" * 32)
            butler, slash, jobs, _messenger, ctx = self._build_env(state)

            mf_event = {"message_id": "om_mf_1", "chat_id": chat, "message_type": "merge_forward", "content": "{}"}
            entry = butler.begin_pending_bare(chat, mf_event, "om_mf_1", "b" * 32)
            held_job = FakeJob("om_mf_1", hold=30.0)
            jobs.add("b" * 32, chat, held_job)
            butler.finish_pending_bare(ctx, chat, entry)

            delivered = []
            slash.deliver_event = lambda _ctx, _chat, rec, ev, mid, **_kw: delivered.append((rec["id"], ev, mid)) or True
            admitted = SimpleNamespace(owner=True, group=False)
            p_event = {
                "message_id": "om_note_2",
                "chat_id": chat,
                "message_type": "text",
                "content": json.dumps({"text": "/p 推理加速 帮我跟进一下这个问题"}, ensure_ascii=False),
            }
            handled = slash.handle_event(ctx, p_event, admitted)
            self.assertTrue(handled)
            self.assertTrue(held_job.cancelled_before_start)
            self.assertTrue(held_job.cancel_event.is_set())
            self.assertEqual(self.unregistered, [held_job])  # Out of the registry and ``queued/``: no restart runs it.
            self.assertEqual(len(delivered), 1)
            pid, sent_ev, orig_mid = delivered[0]
            self.assertEqual(pid, "projalpha1")
            self.assertEqual(orig_mid, "om_note_2")
            self.assertEqual(sent_ev.get("parent_id"), "om_mf_1")

    def test_slash_p_claims_concurrent_enriching_bare_forward_before_job_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            _make_project(state, chat, "projbeta1", "网页体验", "c" * 32)
            butler, slash, jobs, _messenger, ctx = self._build_env(state)

            mf_event = {"message_id": "om_mf_race", "chat_id": chat, "message_type": "merge_forward", "content": "{}"}
            # Enter pending bare before enrichment creates the held job
            entry = butler.begin_pending_bare(chat, mf_event, "om_mf_race", "b" * 32)

            delivered = []
            slash.deliver_event = lambda _ctx, _chat, rec, ev, mid, **_kw: delivered.append((rec["id"], ev, mid)) or True
            admitted = SimpleNamespace(owner=True, group=False)
            p_event = {
                "message_id": "om_note_race",
                "chat_id": chat,
                "message_type": "text",
                "content": json.dumps({"text": "/p 网页体验"}, ensure_ascii=False),
            }
            self.assertTrue(slash.handle_event(ctx, p_event, admitted))
            self.assertEqual(len(delivered), 1)
            self.assertEqual(delivered[0][1].get("parent_id"), "om_mf_race")

            # Now enrichment completes and enqueues the held job -> finish_pending_bare must cancel it immediately
            late_job = FakeJob("om_mf_race", hold=30.0)
            jobs.add("b" * 32, chat, late_job)
            butler.finish_pending_bare(ctx, chat, entry)
            self.assertTrue(late_job.cancelled_before_start)
            self.assertEqual(late_job.start_held_until, 0)
            self.assertEqual(self.unregistered, [late_job])

    def test_started_bare_job_cannot_be_claimed_or_released(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            _make_project(state, chat, "projstart1", "推理加速", "a" * 32)
            butler, _slash, jobs, _messenger, ctx = self._build_env(state)

            mf_event = {"message_id": "om_mf_started", "chat_id": chat, "message_type": "merge_forward", "content": "{}"}
            entry = butler.begin_pending_bare(chat, mf_event, "om_mf_started", "b" * 32)
            held_job = FakeJob("om_mf_started", hold=30.0)
            jobs.add("b" * 32, chat, held_job)
            butler.finish_pending_bare(ctx, chat, entry)

            held_job.execution_started = True
            self.assertIsNone(butler.claim_pending_bare(chat, message_id="om_mf_started"))
            self.assertFalse(butler.release_pending_bare(chat, "om_mf_started"))
            self.assertFalse(held_job.cancelled_before_start)
            self.assertFalse(held_job.cancel_event.is_set())

    def test_claim_pending_bare_rechecks_execution_started_under_execution_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            _make_project(state, chat, "projrace1", "推理加速", "a" * 32)
            butler, _slash, jobs, _messenger, ctx = self._build_env(state)

            mf_event = {"message_id": "om_mf_lock", "chat_id": chat, "message_type": "merge_forward", "content": "{}"}
            entry = butler.begin_pending_bare(chat, mf_event, "om_mf_lock", "b" * 32)
            held_job = FakeJob("om_mf_lock", hold=30.0)
            jobs.add("b" * 32, chat, held_job)
            butler.finish_pending_bare(ctx, chat, entry)

            # Worker acquires execution_lock first and marks execution_started before claim enters execution_lock.
            held_job.execution_lock.acquire()
            result = []

            def claimer() -> None:
                result.append(butler.claim_pending_bare(chat, message_id="om_mf_lock"))

            thread = threading.Thread(target=claimer)
            thread.start()
            time.sleep(0.05)
            held_job.execution_started = True
            held_job.execution_lock.release()
            thread.join(timeout=5.0)
            self.assertFalse(thread.is_alive())
            self.assertEqual(result, [None])
            self.assertFalse(held_job.cancelled_before_start)
            self.assertFalse(held_job.cancel_event.is_set())

    def test_finish_pending_bare_does_not_cancel_already_started_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            _make_project(state, chat, "projfin1", "推理加速", "a" * 32)
            butler, _slash, jobs, _messenger, ctx = self._build_env(state)

            mf_event = {"message_id": "om_mf_fin", "chat_id": chat, "message_type": "merge_forward", "content": "{}"}
            entry = butler.begin_pending_bare(chat, mf_event, "om_mf_fin", "b" * 32)
            self.assertIsNotNone(butler.claim_pending_bare(chat, message_id="om_mf_fin"))
            started_job = FakeJob("om_mf_fin", hold=30.0)
            started_job.execution_started = True
            jobs.add("b" * 32, chat, started_job)
            butler.finish_pending_bare(ctx, chat, entry)
            self.assertFalse(started_job.cancelled_before_start)
            self.assertFalse(started_job.cancel_event.is_set())

    def test_legacy_forward_pick_and_select_card_clicks_still_settle_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            _make_project(state, chat, "projgamma1", "数据管线", "d" * 32)
            _make_project(state, chat, "projgamma2", "评测平台", "f" * 32)
            butler, slash, jobs, messenger, ctx = self._build_env(state)

            mf_event = {"message_id": "om_mf_legacy", "chat_id": chat, "message_type": "merge_forward", "content": "{}"}
            entry = butler.begin_pending_bare(chat, mf_event, "om_mf_legacy", "b" * 32)
            held_job = FakeJob("om_mf_legacy", hold=30.0)
            jobs.add("b" * 32, chat, held_job)
            butler.finish_pending_bare(ctx, chat, entry)

            card_mid = "om_legacy_pick_1"
            slash._save_card(state, card_mid, {
                "kind": "project_pick", "mode": "forward_pick", "chat_id": chat, "card_id": "cid_legacy_1",
                "sequence": 0, "query": "", "has_body": True, "preview": "合并转发聊天记录",
                "source_event": dict(mf_event), "source_message_id": "om_mf_legacy",
                "has_media": True, "has_quote": False, "sent": False,
            })
            delivered = []
            slash.deliver_event = lambda _ctx, _chat, rec, ev, mid, **_kw: delivered.append((rec["id"], ev, mid)) or True
            slash._pick_submit(
                ctx, chat, card_mid,
                {"kind": slash_cards.PICK_SEND_KIND, "mode": "forward_pick", "project_id": "projgamma1"},
                {"event_id": "ev_1", "chat_id": chat, "message_id": card_mid},
            )
            self.assertTrue(held_job.cancelled_before_start)
            self.assertEqual(len(delivered), 1)
            self.assertEqual((delivered[0][0], delivered[0][2]), ("projgamma1", "om_mf_legacy"))

            # Legacy dropdown form submission (mode=forward_select) also claims and delivers safely.
            mf_event_2 = {"message_id": "om_mf_legacy_sel", "chat_id": chat, "message_type": "merge_forward", "content": "{}"}
            entry_2 = butler.begin_pending_bare(chat, mf_event_2, "om_mf_legacy_sel", "b" * 32)
            held_job_2 = FakeJob("om_mf_legacy_sel", hold=30.0)
            jobs.add("b" * 32, chat, held_job_2)
            butler.finish_pending_bare(ctx, chat, entry_2)
            select_mid = "om_legacy_select_1"
            slash._save_card(state, select_mid, {
                "kind": "project_pick", "mode": "forward_pick", "chat_id": chat, "card_id": "cid_legacy_sel",
                "sequence": 0, "query": "", "has_body": True, "preview": "合并转发聊天记录",
                "source_event": dict(mf_event_2), "source_message_id": "om_mf_legacy_sel",
                "has_media": True, "has_quote": False, "sent": False,
            })
            slash._pick_submit(
                ctx, chat, select_mid,
                {"kind": slash_cards.PICK_SEND_KIND, "mode": "forward_select"},
                {"event_id": "ev_sel", "chat_id": chat, "message_id": select_mid,
                 "form_value": {"project_id": "projgamma2"}},
            )
            self.assertTrue(held_job_2.cancelled_before_start)
            self.assertEqual(len(delivered), 2)
            self.assertEqual((delivered[1][0], delivered[1][2]), ("projgamma2", "om_mf_legacy_sel"))

            # Already-started forward clicked on a stale legacy card settles without duplicating.
            stale_mid = "om_legacy_pick_2"
            slash._save_card(state, stale_mid, {
                "kind": "project_pick", "mode": "forward_pick", "chat_id": chat, "card_id": "cid_legacy_2",
                "sequence": 0, "query": "", "has_body": True, "preview": "合并转发聊天记录",
                "source_event": dict(mf_event), "source_message_id": "om_mf_gone",
                "has_media": True, "has_quote": False, "sent": False,
            })
            slash._pick_submit(
                ctx, chat, stale_mid,
                {"kind": slash_cards.PICK_SEND_KIND, "mode": "forward_pick", "project_id": "projgamma1"},
                {"event_id": "ev_stale", "chat_id": chat, "message_id": stale_mid},
            )
            self.assertEqual(len(delivered), 2)
            self.assertIn("已开始由管家处理", json.dumps(messenger.updates[-1][1], ensure_ascii=False))

    def test_legacy_forward_butler_button_releases_hold_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            _make_project(state, chat, "projdelta1", "平台运维", "e" * 32)
            butler, slash, jobs, messenger, ctx = self._build_env(state)

            mf_event = {"message_id": "om_mf_butler", "chat_id": chat, "message_type": "merge_forward", "content": "{}"}
            entry = butler.begin_pending_bare(chat, mf_event, "om_mf_butler", "b" * 32)
            held_job = FakeJob("om_mf_butler", hold=30.0)
            jobs.add("b" * 32, chat, held_job)
            butler.finish_pending_bare(ctx, chat, entry)

            card_mid = "om_legacy_butler_1"
            slash._save_card(state, card_mid, {
                "kind": "project_pick", "mode": "forward_pick", "chat_id": chat, "card_id": "cid_legacy_b",
                "sequence": 0, "query": "", "has_body": True, "preview": "合并转发聊天记录",
                "source_event": dict(mf_event), "source_message_id": "om_mf_butler",
                "has_media": True, "has_quote": False, "sent": False,
            })
            slash._pick_submit(
                ctx, chat, card_mid,
                {"kind": slash_cards.PICK_SEND_KIND, "mode": "forward_butler"},
                {"event_id": "ev_2", "chat_id": chat, "message_id": card_mid},
            )
            self.assertFalse(held_job.cancelled_before_start)
            self.assertEqual(held_job.start_held_until, 0)
            self.assertIn("已交给管家处理", json.dumps(messenger.updates[-1][1], ensure_ascii=False))

            # Repeat click settles idempotently without errors.
            slash._pick_submit(
                ctx, chat, card_mid,
                {"kind": slash_cards.PICK_SEND_KIND, "mode": "forward_butler"},
                {"event_id": "ev_3", "chat_id": chat, "message_id": card_mid},
            )
            self.assertIn("这条合并转发已处理", json.dumps(messenger.updates[-1][1], ensure_ascii=False))

    def test_forward_routing_card_removed_and_settled_card_fits_limits(self) -> None:
        self.assertFalse(hasattr(slash_cards, "forward_pick_card"))
        self.assertFalse(hasattr(butler_contract, "FORWARD_PICK_WAIT_SECONDS"))
        self.assertFalse(hasattr(butler_contract, "FORWARD_PICK_HOLD_EXTEND"))
        self.assertFalse(hasattr(ProjectSlash, "watch_bare_forward"))
        self.assertFalse(hasattr(Butler, "is_pending_bare_held"))
        self.assertFalse(hasattr(Butler, "extend_pending_bare"))
        built = slash_cards.forward_settled_card("已交给管家处理", detail="聊天记录已进入管家队列。")
        self.assertTrue(card_limits.fits(built, card_limits.CARD_NODES, card_limits.CARD_BYTES))
        self.assertIn("已交给管家处理", json.dumps(built, ensure_ascii=False))


class PureMergeForwardDefaultButlerTests(UnifiedCase):
    def test_pure_merge_forward_defaults_to_butler_without_routing_card_or_hold_extension(self) -> None:
        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            chat = "oc_owner"
            _make_project(self.ctx.state_dir, chat, "projpure1", "数据管线")
            cards_sent = []
            self.app.messenger.create_and_send_card = lambda *a, **kw: cards_sent.append(a) or ("cid_x", "om_card_x")

            topic_id = butler_contract.butler_topic_id(chat)
            mf_event = {"message_id": "om_mf_default", "chat_id": chat, "message_type": "merge_forward", "content": "{}"}
            entry = self.app.butler.begin_pending_bare(chat, mf_event, "om_mf_default", topic_id)
            held_job = FakeJob("om_mf_default", hold=butler_contract.HOLD_SECONDS)
            initial_hold = held_job.start_held_until
            with mock.patch.object(self.app.runtime.jobs, "topic_jobs", return_value=[held_job]):
                self.app.butler.finish_pending_bare(self.ctx, chat, entry)
                time.sleep(0.1)

            self.assertEqual(cards_sent, [])
            self.assertEqual(held_job.start_held_until, initial_hold)
            self.assertFalse(hasattr(self.app.butler, "on_bare_hold"))
            self.assertFalse(held_job.cancelled_before_start)

            # Follow-up text settling clears pending bare state cleanly without touching any card.
            self.app.butler.settle_pending_bare(chat, held_job)
            self.assertIsNone(self.app.butler.claim_pending_bare(chat, message_id="om_mf_default"))


if __name__ == "__main__":
    unittest.main()
