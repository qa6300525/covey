"""Regression tests for external shared-chat ``/agent`` isolation, private fallback, polish preservation,
context/thread continuation, footer/reaction settlement, and butler cross-channel read-only lookup."""
from __future__ import annotations

import dataclasses
import json
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.fake_lark import FakeCardKit
from support.records import write_job, write_topic
from support.world import UnifiedCase

from covey.app import butler_reactions
from covey.app.butler import butler_tools
from covey.app.butler.butler_env import ButlerEnv
from covey.app.channels.plain_presenter import PlainPresenter, render_answer_segments
from covey.app.channels.subprocess_adapter import capabilities_from_manifest, parse_inbound_event
from covey.app.channels.text_router import AGENT_SIGNATURE, ZERO_WIDTH_JOIN
from covey.app.prompts import resume_reminders
from covey.app.turns import detached, reply_polish, saved_send
from covey.app.turns.turn_delivery import TurnDelivery
from covey.core import agent_command, channel_ids, plugin_manifest, web_sync
from covey.core import owner_send as owner_send_core
from covey.core.channels import (
    AttachmentRef,
    CanonicalInboundEvent,
    ChannelCapabilities,
    ChannelStatus,
    ChannelTarget,
    OutboundMessage,
    SEND_SENT,
    SendResult,
)
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.saved_results import authorize_verified_reply, observe_verified_reply
from covey.core.state import write_json
from covey.core.topics import load_topic, topic_label


class _FakeChannelAdapter:
    """In-memory external plain-text channel adapter recording outbound sends and reactions."""

    def __init__(
        self,
        channel_id: str = "extchat",
        *,
        impersonates_owner: bool = True,
        reactions: bool = True,
        max_text: int = 3500,
        unreact_ok: bool = True,
    ) -> None:
        self._channel_id = channel_id
        cap_kwargs = {
            "format": "plain",
            "max_text": max_text,
            "asks": "text",
            "reactions": reactions,
            "supports_group": True,
        }
        if "impersonates_owner" in {f.name for f in dataclasses.fields(ChannelCapabilities)}:
            cap_kwargs["impersonates_owner"] = impersonates_owner
        self._capabilities = ChannelCapabilities(**cap_kwargs)
        self.sends: list[tuple[ChannelTarget, str, OutboundMessage]] = []
        self.reacts: list[tuple[str, str]] = []
        self.unreacts: list[tuple[str, str]] = []
        self.unreact_ok = unreact_ok
        self._peers: dict[str, tuple[str, str]] = {}

    @property
    def channel_id(self) -> str:
        return self._channel_id

    @property
    def capabilities(self) -> ChannelCapabilities:
        return self._capabilities

    def start(self, on_inbound) -> None:
        return None

    def stop(self) -> None:
        return None

    def status(self) -> ChannelStatus:
        return ChannelStatus(channel_id=self._channel_id, state="connected")

    def remember_peer(self, chat_id: str, raw_peer: str, account_id: str = "acct1") -> None:
        self._peers[chat_id] = (raw_peer, account_id)

    def peer_for(self, chat_id: str) -> tuple[str, str]:
        return self._peers.get(chat_id, ("", ""))

    def send(self, target: ChannelTarget, ref: str, outbound: OutboundMessage) -> SendResult:
        self.sends.append((target, ref, outbound))
        return SendResult(outcome=SEND_SENT, message_id=f"m-{len(self.sends)}")

    def react(self, target: ChannelTarget, message_id: str, emoji: str) -> bool:
        self.reacts.append((message_id, emoji))
        return True

    def unreact(self, target: ChannelTarget, message_id: str, emoji: str) -> bool:
        self.unreacts.append((message_id, emoji))
        return self.unreact_ok


class ProtocolAndIsolationMatrixTest(unittest.TestCase):
    """Protocol capabilities, inbound parsing, and external isolation decision matrix."""

    def test_impersonates_owner_capability_manifest_and_parser(self) -> None:
        self.assertIn("impersonates_owner", plugin_manifest.CHANNEL_CAPABILITY_KEYS)
        self.assertIn("impersonates_owner", plugin_manifest.CHANNEL_CAPABILITY_BOOL_KEYS)
        caps = capabilities_from_manifest({"capabilities": {"impersonates_owner": True, "reactions": True}})
        self.assertTrue(caps.impersonates_owner)
        self.assertTrue(caps.reactions)
        self.assertFalse(capabilities_from_manifest({"capabilities": {}}).impersonates_owner)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = {
                "manifest_version": 1,
                "id": "demo-ext",
                "name": "Demo Ext",
                "version": "1.0.0",
                "description": "demo",
                "publisher": "covey",
                "homepage": "https://example.com",
                "license": "MIT",
                "official_protocol": True,
                "risk_notice": "",
                "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
                "runtime": {"kind": "python_venv", "entry": ["python", "-I", "main.py"], "activation": "on_startup"},
                "permissions": {"summary": ["仅收发外部渠道消息"]},
                "contributes": {
                    "channel": {
                        "id": "extchat",
                        "display_name": "ExtChat",
                        "capabilities": {"format": "plain", "impersonates_owner": "yes"},
                    }
                },
            }
            (root / "covey-plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaises(plugin_manifest.ManifestError):
                plugin_manifest.load_manifest(root)

            manifest["contributes"]["channel"]["capabilities"]["impersonates_owner"] = True
            (root / "covey-plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
            loaded = plugin_manifest.load_manifest(root)
            self.assertTrue(loaded.contributes()["channel"]["capabilities"]["impersonates_owner"])

    def test_inbound_event_parses_audience_and_chat_title(self) -> None:
        ev = parse_inbound_event(
            "extchat",
            {
                "raw_actor_id": "u_me",
                "raw_peer_id": "peer_alice",
                "raw_message_id": "om_1",
                "text": "/agent 帮我整理一下",
                "chat_type": "p2p",
                "audience": "external",
                "chat_title": "  张江梓 \n 私聊  ",
                "is_owner": True,
            },
            default_account_id="acct1",
        )
        self.assertEqual(ev.audience, "external")
        self.assertEqual(ev.chat_title, "张江梓 私聊")

        ev_unknown = parse_inbound_event(
            "extchat",
            {
                "raw_actor_id": "u_me",
                "raw_peer_id": "peer_self",
                "raw_message_id": "om_2",
                "text": "hello",
                "audience": "bogus",
                "is_owner": True,
            },
        )
        self.assertEqual(ev_unknown.audience, "")

    def test_isolation_matrix_covers_external_group_impersonation_self_and_bot(self) -> None:
        from covey.core.channels import is_isolated_external_session

        # Explicit external always isolates.
        self.assertTrue(is_isolated_external_session(chat_type="p2p", audience="external", impersonates_owner=False))
        # Group chats not explicitly marked self always isolate.
        self.assertTrue(is_isolated_external_session(chat_type="group", audience="", impersonates_owner=False))
        self.assertFalse(is_isolated_external_session(chat_type="group", audience="self", impersonates_owner=True))
        # Impersonating channel defaults to isolated unless marked self.
        self.assertTrue(is_isolated_external_session(chat_type="p2p", audience="", impersonates_owner=True))
        self.assertFalse(is_isolated_external_session(chat_type="p2p", audience="self", impersonates_owner=True))
        # Non-impersonating 1v1 bot stays interactive in the source chat.
        self.assertFalse(is_isolated_external_session(chat_type="p2p", audience="", impersonates_owner=False))


class _IsolationBase(UnifiedCase):
    def setUp(self) -> None:
        super().setUp()
        self.state = self.ctx.state_dir
        self._card_seq = 0

        def _fake_api(*args, **kwargs):
            self._card_seq += 1
            return {"code": 0, "data": {"card_id": f"card_dm_{self._card_seq}"}}

        def _fake_send(*args, **kwargs):
            self._card_seq += 1
            return (f"om_card_{self._card_seq}", False)

        self.kit = FakeCardKit(side_effect=_fake_api, sent_effect=_fake_send).start(self)

    def _wire_adapter(self, adapter: _FakeChannelAdapter, *, feishu_enabled: bool = True) -> str:
        owner_chat = "oc_owner_dm"
        self.app.runtime.channels.register(adapter)
        self.app.runtime.feishu_enabled = feishu_enabled
        self.app.runtime.access = SimpleNamespace(
            owner_chat=lambda: owner_chat if feishu_enabled else "",
            notify_chat=lambda: owner_chat if feishu_enabled else "",
            feishu_owner_chat=lambda: owner_chat if feishu_enabled else "",
            owner_space=lambda: owner_chat if feishu_enabled else "",
            feishu_deliverable=lambda cid: bool(
                feishu_enabled and cid and channel_ids.parse_channel(cid) in ("", channel_ids.FEISHU)
            ),
            channel_enabled=lambda ch: feishu_enabled if ch == channel_ids.FEISHU else True,
            allows=lambda operator, cid: True,
            is_owner=lambda operator: True,
            owner_turn=lambda cid, sender: True,
            starts_at_once=lambda cid: True,
            proxy_chat=lambda cid: False,
        )
        return owner_chat

    @staticmethod
    def _verified(backend: str, text: str, *, run_id: str = "", session_id: str = "sess-1", mid: str = "m1") -> VerifiedRootReply:
        return VerifiedRootReply(
            backend=backend,
            run_id=run_id or str(uuid.uuid4()),
            session_id=session_id,
            text=text,
            boundary=("b1",),
            message_ids=(mid,),
        )


    @staticmethod
    def _inbound(
        *,
        channel: str = "extchat",
        raw_peer: str = "oc_colleague",
        raw_msg: str = "om_ext_1",
        text: str = "/agent 帮我回一下这段数据",
        chat_type: str = "p2p",
        audience: str = "external",
        chat_title: str = "张江梓",
        quoted_text: str = "",
        attachments: tuple[AttachmentRef, ...] = (),
        unsupported_media: tuple[str, ...] = (),
        reply_to_message_id: str = "",
        thread_id: str = "",
    ) -> CanonicalInboundEvent:
        chat_id = channel_ids.make_chat_id(channel, "acct1", raw_peer)
        msg_id = channel_ids.make_message_id(channel, "acct1", raw_msg)
        actor_id = channel_ids.make_actor_id(channel, "acct1", "u_owner")
        event_kwargs = {
            "channel": channel,
            "account_id": "acct1",
            "event_id": msg_id,
            "message_id": msg_id,
            "chat_id": chat_id,
            "actor_id": actor_id,
            "text": text,
            "chat_type": chat_type,
            "is_owner": True,
            "raw_peer_id": raw_peer,
            "raw_actor_id": "u_owner",
            "raw_message_id": raw_msg,
            "reply_to_message_id": reply_to_message_id,
            "thread_id": thread_id,
            "quoted_text": quoted_text,
            "attachments": attachments,
            "unsupported_media": unsupported_media,
        }
        field_names = {f.name for f in dataclasses.fields(CanonicalInboundEvent)}
        if "audience" in field_names:
            event_kwargs["audience"] = audience
        if "chat_title" in field_names:
            event_kwargs["chat_title"] = chat_title
        return CanonicalInboundEvent(**event_kwargs)


class ExternalAgentIsolationFlowTest(_IsolationBase):
    """End-to-end isolation, private Feishu card + click loop, pure-web fallback, stop, recovery, and owner-send."""

    def test_waiting_user_high_risk_isolates_to_owner_dm_and_click_resumes_final_answer(self) -> None:
        adapter = _FakeChannelAdapter("extchat", impersonates_owner=True, reactions=True)
        owner_chat = self._wire_adapter(adapter, feishu_enabled=True)
        ev = self._inbound(raw_msg="om_ext_10", quoted_text="同事问：上周指标多少？", chat_title="张江梓")
        adapter.remember_peer(ev.chat_id, ev.raw_peer_id, "acct1")

        captured_jobs = []

        def spy_enqueue_reply(job, harness_name):
            captured_jobs.append(job)

        with mock.patch.object(self.app.runtime, "enqueue_reply_job", side_effect=spy_enqueue_reply):
            self.app.handle_channel_event(ev, self.ctx)

        self.assertEqual(len(captured_jobs), 1)
        job1 = captured_jobs[0]
        default_name = job1.harness_id or self.app.topics.default
        claude = self.app.apps[default_name]
        self.assertEqual(adapter.reacts, [("om_ext_10", "OnIt")])
        self.assertIn("同事问：上周指标多少？", job1.user_text)

        topic_data = load_topic(self.state, job1.topic_id)
        ext_meta = topic_data.get("external_session") or {}
        self.assertTrue(ext_meta.get("isolated"))
        self.assertEqual(ext_meta.get("chat_title"), "张江梓")
        self.assertEqual(ext_meta.get("audience"), "external")
        self.assertEqual(ext_meta.get("source_raw_message_id"), "om_ext_10")

        # Turn 1 ends in waiting_user with a high-risk checkpoint question + draft text.
        ctx1 = dataclasses.replace(
            claude.harness.context,
            topic_id=job1.topic_id,
            channel="extchat",
            account_id="acct1",
            workdir=job1.workdir,
            history_path=job1.history_path,
            session_path=job1.session_path,
            reply_to_message_id=job1.reply_to_message_id,
            options={**claude.harness.context.options, "raw_message_id": "om_ext_10"},
        )
        cp_path = self.state / "cp-turn1.json"
        questions_payload = [{
            "id": "confirm_send",
            "header": "确认发回",
            "kind": "send",
            "question": "确认将这份数据写进共享文档吗？",
            "options": [
                {"label": "确认写入（推荐）", "description": "立即更新"},
                {"label": "暂不写入", "description": "仅保留草稿"},
            ],
        }]
        cp_path.write_text(json.dumps({
            "phase": "等待确认",
            "requires_user": True,
            "question": "确认将这份数据写进共享文档吗？",
            "questions": questions_payload,
        }, ensure_ascii=False), encoding="utf-8")
        job1.checkpoint_path = str(cp_path)
        claude.questions.defer_checkpoint_question(ctx1, job1, questions_payload)

        run1 = str(uuid.uuid4())
        job1.bridge_run_id = run1
        outcome = ExecutionOutcome("completed", "", cleanup_confirmed=True, protection_confirmed=True)
        verified = self._verified(default_name, "内部草稿：准备写入表格 A。", run_id=run1)
        observe_verified_reply(ctx1, job1, default_name, verified)
        turn = SimpleNamespace(
            status="waiting_user",
            status_message="等待用户确认",
            final_text="内部草稿：准备写入表格 A。",
            allow_resume=True,
            verified_delivery=verified,
            verified_outcome=outcome,
            outcome=outcome,
            failure_detail="",
            failure_said="",
        )
        authorize_verified_reply(ctx1, job1, default_name, verified, outcome)
        delivery = TurnDelivery(
            job1, ctx1, turn,
            prefix=default_name,
            cards=claude.cards,
            runtime=claude.runtime,
            artifacts=claude.artifacts,
            questions=claude.questions,
            steering=claude.steering,
            record_job_state=claude.record_job_state,
            send_text=lambda c, chat, text, key, **kw: claude.messenger.reply(c, chat, text, key, voice=claude.voice, **kw),
        )
        delivery.deliver(None)

        # Source external chat must receive ZERO messages during waiting_user!
        self.assertEqual(adapter.sends, [])
        # OnIt reaction must stay on the triggering message while waiting_user.
        self.assertEqual(adapter.unreacts, [])
        saved_send.settle_plain_reaction(claude.runtime, ctx1, find_job_record(self.state, job1.message_id), status="waiting_user")
        self.assertEqual(adapter.unreacts, [])

        # Private Feishu DM card must have been sent to owner_chat with source heading and draft.
        q_files = list((self.state / "questions").glob("*.json"))
        self.assertEqual(len(q_files), 1)
        q_rec = json.loads(q_files[0].read_text(encoding="utf-8"))
        self.assertEqual(q_rec.get("delivery_chat_id"), owner_chat)
        self.assertTrue(q_rec.get("question_message_id"))
        self.assertIn("张江梓", q_rec.get("mirror_output") or "")
        self.assertIn(topic_label(self.state, job1.topic_id), q_rec.get("mirror_output") or "")
        self.assertIn("内部草稿：准备写入表格 A。", q_rec.get("mirror_output") or "")
        self.assertFalse(q_rec.get("display_pending"))

        # Clicking the private DM card routes back to the external topic and queues an answer-* continuation.
        card_mid = q_rec["question_message_id"]
        click_event = {
            "chat_id": owner_chat,
            "message_id": card_mid,
            "event_id": "evt_click_1",
            "operator_id": "ou_owner",
            "action_name": "submit_question",
            "action_value": {
                "kind": "bridge_question",
                "topic_id": job1.topic_id,
                "token": q_rec["token"],
            },
            "form_value": {"option_0": "0"},
        }
        with mock.patch.object(claude.runtime, "enqueue_reply_job", side_effect=spy_enqueue_reply):
            self.app.handle_card_action_event(click_event, self.ctx)

        self.assertEqual(len(captured_jobs), 2)
        job2 = captured_jobs[1]
        self.assertTrue(job2.message_id.startswith("answer-"))
        self.assertEqual(job2.chat_id, ev.chat_id)
        self.assertEqual(job2.reply_channel, "extchat")
        self.assertEqual(job2.reply_chat_id, ev.chat_id)
        self.assertEqual(job2.reply_peer_id, ev.raw_peer_id)
        self.assertEqual(job2.raw_message_id, "om_ext_10")

        # Turn 2 finishes completely -> final answer goes back to source chat with single footer, OnIt -> DONE.
        ctx2 = dataclasses.replace(
            claude.harness.context,
            topic_id=job2.topic_id,
            channel="extchat",
            account_id="acct1",
            workdir=job2.workdir,
            history_path=job2.history_path,
            session_path=job2.session_path,
            reply_to_message_id=job2.reply_to_message_id,
            options={**claude.harness.context.options, "raw_message_id": job2.raw_message_id},
        )
        run2 = str(uuid.uuid4())
        job2.bridge_run_id = run2
        verified2 = self._verified(default_name, "上周指标已完成更新，共 12 项全部正常。", run_id=run2, mid="m2")
        observe_verified_reply(ctx2, job2, default_name, verified2)
        turn2 = SimpleNamespace(
            status="done",
            status_message="已完成",
            final_text="上周指标已完成更新，共 12 项全部正常。",
            allow_resume=True,
            verified_delivery=verified2,
            verified_outcome=outcome,
            outcome=outcome,
            failure_detail="",
            failure_said="",
        )
        authorize_verified_reply(ctx2, job2, default_name, verified2, outcome)
        delivery2 = TurnDelivery(
            job2, ctx2, turn2,
            prefix=default_name,
            cards=claude.cards,
            runtime=claude.runtime,
            artifacts=claude.artifacts,
            questions=claude.questions,
            steering=claude.steering,
            record_job_state=claude.record_job_state,
            send_text=lambda c, chat, text, key, **kw: claude.messenger.reply(c, chat, text, key, voice=claude.voice, **kw),
        )
        delivery2.deliver(None)
        saved_send.settle_plain_reaction(claude.runtime, ctx2, find_job_record(self.state, job2.message_id), status="done")

        self.assertEqual(len(adapter.sends), 1)
        _target, _ref, outbound = adapter.sends[0]
        self.assertEqual(outbound.kind, "answer")
        self.assertIn("上周指标已完成更新，共 12 项全部正常。", outbound.text)
        self.assertEqual(outbound.text.count(AGENT_SIGNATURE), 1)
        self.assertIn(("om_ext_10", butler_reactions.ON_IT), adapter.unreacts)
        self.assertIn(("om_ext_10", butler_reactions.DONE), adapter.reacts)

    def test_pure_web_fallback_keeps_source_chat_silent_for_question_and_owner_send(self) -> None:
        adapter = _FakeChannelAdapter("extchat", impersonates_owner=True)
        self._wire_adapter(adapter, feishu_enabled=False)
        chat_id = channel_ids.make_chat_id("extchat", "acct1", "oc_group_1")
        adapter.remember_peer(chat_id, "oc_group_1", "acct1")
        write_topic(
            self.state,
            topic_id="ext_web_1",
            chat_id=chat_id,
            root_id="m_root_1",
            answer_only=True,
            external_session={
                "channel": "extchat",
                "account_id": "acct1",
                "chat_id": chat_id,
                "raw_peer_id": "oc_group_1",
                "chat_type": "group",
                "audience": "external",
                "chat_title": "项目研发群",
                "impersonates_owner": True,
                "isolated": True,
                "source_raw_message_id": "om_grp_1",
            },
        )
        claude = self.app.apps["claude"]
        job = make_job(topic_id="ext_web_1", chat_id=chat_id, message_id="m_root_1", job_id=31)
        job.reply_channel, job.reply_chat_id, job.reply_peer_id, job.raw_message_id = "extchat", chat_id, "oc_group_1", "om_grp_1"
        ctx = dataclasses.replace(
            claude.harness.context,
            topic_id="ext_web_1",
            channel="extchat",
            account_id="acct1",
            reply_to_message_id="m_root_1",
        )
        q_payload = [{"id": "q1", "header": "确认", "kind": "deploy", "question": "要上线吗？", "options": [{"label": "上线"}, {"label": "取消"}]}]
        cp_path = self.state / "cp-web.json"
        cp_path.write_text(json.dumps({"requires_user": True, "questions": q_payload}, ensure_ascii=False), encoding="utf-8")
        job.checkpoint_path = str(cp_path)
        claude.questions.defer_checkpoint_question(ctx, job, q_payload)
        upsert_job_record(
            self.state,
            job.message_id,
            job_id=job.job_id,
            topic_id=job.topic_id,
            chat_id=chat_id,
            status="waiting_user",
            execution_status="waiting_user",
            delivery_ok=True,
            final_text="准备发版",
            reply_channel="extchat",
            reply_chat_id=chat_id,
            reply_peer_id="oc_group_1",
            raw_message_id="om_grp_1",
        )
        self.assertTrue(claude.questions.deliver_checkpoint_questions(ctx, job, False))
        # Source external group receives nothing; question is marked displayed for the web workbench.
        self.assertEqual(adapter.sends, [])
        q_files = list((self.state / "questions").glob("*.json"))
        self.assertEqual(len(q_files), 1)
        self.assertFalse(json.loads(q_files[0].read_text(encoding="utf-8")).get("display_pending"))

        # Owner-send draft also stays silent in source chat and records for web workbench.
        with mock.patch("covey.app.proxy.owner_send.resolve", return_value=({"name": "王五", "open_id": "ou_w5", "chat_id": "oc_w5"}, [], "")):
            self.app.proxy.owner_send.open(
                ctx,
                find_job_record(self.state, job.message_id),
                {"ref": "d1", "to": {"name": "王五"}, "text": "明天对齐", "why": "同步排期", "problem": ""},
            )
        self.assertEqual(adapter.sends, [])
        drafts = owner_send_core.topic_records(self.state, "ext_web_1")
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["status"], "drafted")

    def test_non_impersonating_1v1_and_self_chat_keep_inline_interaction(self) -> None:
        from covey.app.channels.plain_presenter import is_isolated_external

        # 1) Non-impersonating 1v1 bot (like an official 1v1 bot channel) keeps inline plain questions.
        bot_adapter = _FakeChannelAdapter("bot1v1", impersonates_owner=False)
        self._wire_adapter(bot_adapter, feishu_enabled=True)
        bot_chat = channel_ids.make_chat_id("bot1v1", "acct1", "peer_owner")
        bot_adapter.remember_peer(bot_chat, "peer_owner", "acct1")
        write_topic(
            self.state,
            topic_id="bot_t1",
            chat_id=bot_chat,
            root_id="m_bot_1",
            answer_only=True,
            external_session={
                "channel": "bot1v1",
                "account_id": "acct1",
                "chat_id": bot_chat,
                "raw_peer_id": "peer_owner",
                "chat_type": "p2p",
                "audience": "",
                "chat_title": "",
                "impersonates_owner": False,
                "isolated": False,
                "source_raw_message_id": "m_bot_1",
            },
        )
        claude = self.app.apps["claude"]
        job = make_job(topic_id="bot_t1", chat_id=bot_chat, message_id="m_bot_1", job_id=41)
        job.reply_channel, job.reply_chat_id, job.reply_peer_id = "bot1v1", bot_chat, "peer_owner"
        ctx = dataclasses.replace(claude.harness.context, topic_id="bot_t1", channel="bot1v1", account_id="acct1")
        self.assertFalse(is_isolated_external(claude.runtime, job, ctx))
        q_payload = [{"id": "q1", "header": "选择", "question": "选哪个方案？", "options": [{"label": "A"}, {"label": "B"}]}]
        cp_path = self.state / "cp-bot.json"
        cp_path.write_text(json.dumps({"requires_user": True, "questions": q_payload}, ensure_ascii=False), encoding="utf-8")
        job.checkpoint_path = str(cp_path)
        claude.questions.defer_checkpoint_question(ctx, job, q_payload)
        upsert_job_record(
            self.state, job.message_id, job_id=41, topic_id="bot_t1", chat_id=bot_chat,
            status="waiting_user", execution_status="waiting_user", delivery_ok=True,
            reply_channel="bot1v1", reply_chat_id=bot_chat, reply_peer_id="peer_owner",
        )
        self.assertTrue(claude.questions.deliver_checkpoint_questions(ctx, job, False))
        self.assertEqual(len(bot_adapter.sends), 1)
        self.assertEqual(bot_adapter.sends[0][2].kind, "ask")
        self.assertNotIn(AGENT_SIGNATURE, bot_adapter.sends[0][2].text)

        # 2) Impersonating channel explicitly marked audience="self" also stays inline.
        self_adapter = _FakeChannelAdapter("selfch", impersonates_owner=True)
        self.app.runtime.channels.register(self_adapter)
        self_chat = channel_ids.make_chat_id("selfch", "acct1", "peer_me")
        self_adapter.remember_peer(self_chat, "peer_me", "acct1")
        write_topic(
            self.state,
            topic_id="self_t1",
            chat_id=self_chat,
            root_id="m_self_1",
            answer_only=True,
            external_session={
                "channel": "selfch",
                "account_id": "acct1",
                "chat_id": self_chat,
                "raw_peer_id": "peer_me",
                "chat_type": "p2p",
                "audience": "self",
                "chat_title": "我自己",
                "impersonates_owner": True,
                "isolated": False,
                "source_raw_message_id": "m_self_1",
            },
        )
        self_ctx = dataclasses.replace(claude.harness.context, topic_id="self_t1", channel="selfch", account_id="acct1")
        self.assertFalse(is_isolated_external(claude.runtime, {"topic_id": "self_t1", "chat_id": self_chat}, self_ctx))

    def test_stop_recovery_and_refuse_stay_silent_in_isolated_chat_and_clear_onit(self) -> None:
        adapter = _FakeChannelAdapter("extchat", impersonates_owner=True, reactions=True)
        owner_chat = self._wire_adapter(adapter, feishu_enabled=True)
        chat_id = channel_ids.make_chat_id("extchat", "acct1", "oc_peer_stop")
        adapter.remember_peer(chat_id, "oc_peer_stop", "acct1")
        write_topic(
            self.state,
            topic_id="ext_stop_1",
            chat_id=chat_id,
            root_id="m_stop_1",
            answer_only=True,
            external_session={
                "channel": "extchat",
                "account_id": "acct1",
                "chat_id": chat_id,
                "raw_peer_id": "oc_peer_stop",
                "chat_type": "p2p",
                "audience": "external",
                "chat_title": "李四",
                "impersonates_owner": True,
                "isolated": True,
                "source_raw_message_id": "om_stop_raw",
            },
        )
        claude = self.app.apps["claude"]
        ctx = dataclasses.replace(
            claude.harness.context,
            topic_id="ext_stop_1",
            channel="extchat",
            account_id="acct1",
            options={**claude.harness.context.options, "raw_message_id": "om_stop_raw"},
        )

        # Model config refusal: no message to source chat, OnIt removed and CrossMark added.
        claude.submission.refuse(ctx, chat_id, "m_stop_1", ValueError("无效模型"))
        self.assertEqual(adapter.sends, [])
        self.assertIn(("om_stop_raw", butler_reactions.ON_IT), adapter.unreacts)
        self.assertIn(("om_stop_raw", butler_reactions.FAILED), adapter.reacts)

        # Recovery card: no message to source chat, settles reaction, sends private card to owner_chat.
        adapter.unreacts.clear()
        adapter.reacts.clear()
        rec = write_job(
            self.state,
            "m_rec_1",
            job_id=55,
            topic_id="ext_stop_1",
            chat_id=chat_id,
            status="failed",
            reply_channel="extchat",
            reply_chat_id=chat_id,
            reply_peer_id="oc_peer_stop",
            raw_message_id="om_stop_raw",
        )
        self.assertTrue(claude.controls.show_recovery_card(ctx, rec))
        self.assertEqual(adapter.sends, [])
        self.assertIn(("om_stop_raw", butler_reactions.ON_IT), adapter.unreacts)
        self.assertIn(("om_stop_raw", butler_reactions.FAILED), adapter.reacts)

        # /stop in isolated external chat: stops task, clears OnIt, zero text to source chat.
        adapter.unreacts.clear()
        running_job = make_job(topic_id="ext_stop_1", chat_id=chat_id, message_id="m_run_1", job_id=56)
        running_job.reply_channel, running_job.reply_chat_id, running_job.reply_peer_id = "extchat", chat_id, "oc_peer_stop"
        running_job.raw_message_id = "om_stop_raw"
        write_job(
            self.state, "m_run_1", job_id=56, topic_id="ext_stop_1", chat_id=chat_id,
            status="running", reply_channel="extchat", reply_chat_id=chat_id,
            reply_peer_id="oc_peer_stop", raw_message_id="om_stop_raw",
        )
        self.app.runtime.jobs.register(running_job)
        stop_ev = self._inbound(raw_peer="oc_peer_stop", raw_msg="om_stop_cmd", text="/stop", chat_title="李四")
        self.app.handle_channel_event(stop_ev, self.ctx)
        self.assertEqual(adapter.sends, [])
        self.assertIn(("om_stop_raw", butler_reactions.ON_IT), adapter.unreacts)
        _ = owner_chat

    def test_owner_send_in_isolated_chat_goes_to_owner_dm_card(self) -> None:
        adapter = _FakeChannelAdapter("extchat", impersonates_owner=True)
        owner_chat = self._wire_adapter(adapter, feishu_enabled=True)
        chat_id = channel_ids.make_chat_id("extchat", "acct1", "oc_peer_os")
        adapter.remember_peer(chat_id, "oc_peer_os", "acct1")
        write_topic(
            self.state,
            topic_id="ext_os_1",
            chat_id=chat_id,
            root_id="m_os_1",
            answer_only=True,
            external_session={
                "channel": "extchat",
                "account_id": "acct1",
                "chat_id": chat_id,
                "raw_peer_id": "oc_peer_os",
                "chat_type": "p2p",
                "audience": "external",
                "chat_title": "王敏",
                "impersonates_owner": True,
                "isolated": True,
                "source_raw_message_id": "om_os_raw",
            },
        )
        claude = self.app.apps["claude"]
        rec = write_job(
            self.state, "m_os_1", job_id=61, topic_id="ext_os_1", chat_id=chat_id, status="done",
            reply_channel="extchat", reply_chat_id=chat_id, reply_peer_id="oc_peer_os",
        )
        ctx = dataclasses.replace(claude.harness.context, topic_id="ext_os_1", channel="extchat", account_id="acct1")
        with mock.patch("covey.app.proxy.owner_send.resolve", return_value=({"name": "赵六", "open_id": "ou_z6", "chat_id": "oc_z6"}, [], "")):
            self.app.proxy.owner_send.open(
                ctx,
                rec,
                {"ref": "d_os", "to": {"name": "赵六"}, "text": "下周二开会", "why": "同步会议", "problem": ""},
            )
        # Never leaks plain draft to external chat; creates private card in owner_chat.
        self.assertEqual(adapter.sends, [])
        drafts = owner_send_core.topic_records(self.state, "ext_os_1")
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0].get("delivery_chat_id"), owner_chat)
        self.assertIn("王敏", drafts[0].get("topic_label") or "")

        # Outcome line (`say`) also stays out of external source chat.
        self.app.proxy.owner_send.say(ctx, {**drafts[0], "status": "sent", "sent_at_text": "21:00"})
        self.assertEqual(adapter.sends, [])


class PolishRedeliveryAndRunnerHandoffTest(_IsolationBase):
    """Detached runner persists polished reply and skips noisy failed attempts; bridge redelivers polished text."""

    def test_runner_handoff_preserves_polished_text_on_bridge_redelivery(self) -> None:
        adapter = _FakeChannelAdapter("extchat", impersonates_owner=True, reactions=True)
        chat_id = channel_ids.make_chat_id("extchat", "acct1", "oc_peer_pol")
        adapter.remember_peer(chat_id, "oc_peer_pol", "acct1")
        write_topic(
            self.state,
            topic_id="ext_pol_1",
            chat_id=chat_id,
            root_id="m_pol_1",
            answer_only=True,
            external_session={
                "channel": "extchat",
                "account_id": "acct1",
                "chat_id": chat_id,
                "raw_peer_id": "oc_peer_pol",
                "chat_type": "p2p",
                "audience": "external",
                "chat_title": "张江梓",
                "impersonates_owner": True,
                "isolated": True,
                "source_raw_message_id": "om_pol_raw",
            },
        )
        claude = self.app.apps["claude"]
        job = make_job(
            topic_id="ext_pol_1", chat_id=chat_id, message_id="m_pol_1", job_id=71,
            workdir=self.work, history_path=self.state / "topics" / "ext_pol_1" / "history.jsonl",
            session_path=self.state / "topics" / "ext_pol_1" / "session.json",
        )
        job.reply_channel, job.reply_chat_id, job.reply_peer_id = "extchat", chat_id, "oc_peer_pol"
        job.raw_message_id = "om_pol_raw"
        ctx = dataclasses.replace(
            claude.harness.context,
            topic_id="ext_pol_1",
            channel="extchat",
            account_id="acct1",
            workdir=job.workdir,
            history_path=job.history_path,
            session_path=job.session_path,
            reply_to_message_id="m_pol_1",
            options={**claude.harness.context.options, "raw_message_id": "om_pol_raw"},
        )
        raw_long = "原始 7000 字冗长技术草稿：" + ("细节描述。" * 400)
        polished_short = "精简润色版结论：上周线上共完成 18 项更新，无报错。"
        run_pol = str(uuid.uuid4())
        job.bridge_run_id = run_pol
        outcome = ExecutionOutcome("completed", "", cleanup_confirmed=True, protection_confirmed=True)
        verified = self._verified("claude", raw_long, run_id=run_pol)
        observe_verified_reply(ctx, job, "claude", verified)
        authorize_verified_reply(ctx, job, "claude", verified, outcome)
        turn = SimpleNamespace(
            status="done",
            status_message="已完成",
            final_text=raw_long,
            allow_resume=True,
            verified_delivery=verified,
            verified_outcome=outcome,
            outcome=outcome,
            failure_detail="",
            failure_said="",
        )

        # Simulate detached runner: in_runner=True and NO plugin adapter registered yet.
        with mock.patch.object(type(claude.runtime), "in_runner", new_callable=mock.PropertyMock, return_value=True), \
             mock.patch.object(
                 reply_polish,
                 "maybe_polish_delivery",
                 return_value=reply_polish.PolishOutcome(True, polished_short, "polished", raw_artifact_path=str(self.state / "raw.md")),
             ):
            delivery = TurnDelivery(
                job, ctx, turn,
                prefix="claude",
                cards=claude.cards,
                runtime=claude.runtime,
                artifacts=claude.artifacts,
                questions=claude.questions,
                steering=claude.steering,
                record_job_state=claude.record_job_state,
                send_text=lambda c, ch, text, key, **kw: claude.messenger.reply(c, ch, text, key, voice=claude.voice, **kw),
            )
            delivery.deliver(None)

        rec = find_job_record(self.state, job.message_id)
        self.assertEqual(rec.get("delivery_error"), "channel_unavailable")
        self.assertEqual(rec.get("polished_final_text"), polished_short)
        self.assertEqual(rec.get("polished_source_fingerprint"), verified.fingerprint)
        self.assertEqual(rec.get("status"), "done")
        self.assertEqual(int(rec.get("outbox_attempts") or 0), 0)

        # Bridge process wakes up with the adapter registered and runs settle_plain_turn.
        self.app.runtime.channels.register(adapter)
        detached.settle_plain_turn(self.app, claude, job, ctx)

        self.assertEqual(len(adapter.sends), 1)
        sent_text = adapter.sends[0][2].text
        self.assertIn(polished_short, sent_text)
        self.assertNotIn("原始 7000 字冗长技术草稿", sent_text)
        self.assertEqual(sent_text.count(AGENT_SIGNATURE), 1)
        self.assertIn(("om_pol_raw", butler_reactions.ON_IT), adapter.unreacts)
        self.assertIn(("om_pol_raw", butler_reactions.DONE), adapter.reacts)

        # Fingerprint mismatch falls back safely to authorized reply.
        bad = {**rec, "polished_source_fingerprint": "tampered-fp"}
        self.assertEqual(saved_send.preferred_plain_text(bad, raw_long, reply=verified, outcome=outcome), raw_long)


class ContextThreadPromptFooterReactionButlerTest(_IsolationBase):
    """Context preservation, thread continuation, audience prompts, footer once, reaction retry, and butler read."""

    def test_open_channel_keeps_context_and_supports_same_thread_continuation(self) -> None:
        adapter = _FakeChannelAdapter("extchat", impersonates_owner=True, reactions=True)
        self._wire_adapter(adapter, feishu_enabled=True)
        chat_id = channel_ids.make_chat_id("extchat", "acct1", "oc_peer_ctx")
        adapter.remember_peer(chat_id, "oc_peer_ctx", "acct1")

        att_src = self.state / "sample.txt"
        att_src.write_text("attachment content", encoding="utf-8")
        ev1 = self._inbound(
            raw_peer="oc_peer_ctx",
            raw_msg="om_ctx_1",
            text="/agent 总结下这个文件",
            quoted_text="上文提到的报价是 200 万",
            attachments=(AttachmentRef(kind="file", path=str(att_src), name="quote.txt"),),
            unsupported_media=("语音消息",),
            audience="external",
            chat_title="张江梓",
        )
        claude = self.app.apps[self.app.topics.default]
        seen_jobs = []

        def spy_enqueue_reply(job, harness_name):
            seen_jobs.append(job)

        with mock.patch.object(claude.runtime, "enqueue_reply_job", side_effect=spy_enqueue_reply):
            self.app.handle_channel_event(ev1, self.ctx)

        self.assertEqual(len(seen_jobs), 1)
        job1 = seen_jobs[0]
        self.assertIn("上文提到的报价是 200 万", job1.user_text)
        self.assertIn("未完整支持的媒体：语音消息", job1.user_text)
        self.assertIn("quote.txt", job1.user_text)

        # Follow-up /agent replying to ev1's message reuses the exact same topic (thread continuation).
        ev2 = self._inbound(
            raw_peer="oc_peer_ctx",
            raw_msg="om_ctx_2",
            text="/agent 再补一句截止时间",
            reply_to_message_id=ev1.message_id,
            thread_id=ev1.message_id,
            audience="external",
            chat_title="张江梓",
        )
        # Top-level /agent quoting an unrelated message opens a fresh topic.
        ev3 = self._inbound(
            raw_peer="oc_peer_ctx",
            raw_msg="om_ctx_3",
            text="/agent 另起一件新事",
            reply_to_message_id="om_unrelated_colleague_msg",
            quoted_text="同事发的另一件事",
            audience="external",
            chat_title="张江梓",
        )
        with mock.patch.object(claude.runtime, "enqueue_reply_job", side_effect=spy_enqueue_reply):
            self.app.handle_channel_event(ev2, self.ctx)
            self.app.handle_channel_event(ev3, self.ctx)

        self.assertEqual(len(seen_jobs), 3)
        self.assertEqual(seen_jobs[1].topic_id, job1.topic_id)
        self.assertNotEqual(seen_jobs[2].topic_id, job1.topic_id)
        self.assertIn("同事发的另一件事", seen_jobs[2].user_text)

    def test_open_channel_puts_the_outside_topic_on_the_web_page_with_each_turn(self) -> None:
        # /agent in a colleague's private chat: no task card and none of the owner's chats, so unless the Bridge notes it fetched
        # the page shows it only after the owner finds its mark under the message in the page's chat area.
        adapter = _FakeChannelAdapter("extchat", impersonates_owner=True, reactions=True)
        self._wire_adapter(adapter, feishu_enabled=True)
        chat_id = channel_ids.make_chat_id("extchat", "acct1", "oc_peer_web")
        adapter.remember_peer(chat_id, "oc_peer_web", "acct1")
        claude = self.app.apps[self.app.topics.default]
        seen_jobs = []
        ev1 = self._inbound(raw_peer="oc_peer_web", raw_msg="om_web_1", text="/agent 看看群里刚才移出了哪些人")
        with mock.patch.object(claude.runtime, "enqueue_reply_job", side_effect=lambda job, name: seen_jobs.append(job)):
            self.app.handle_channel_event(ev1, self.ctx)
        self.assertEqual(len(seen_jobs), 1)
        topic = seen_jobs[0].topic_id
        noted = web_sync.fetched(self.state, time.time())
        self.assertEqual(list(noted), [topic], "only the outside 直答话题, from its first turn")
        self.assertEqual(agent_command.outside_chat(load_topic(self.state, topic)), chat_id)

        # A week on, a reply in its thread keeps it on the page as long again.
        old = time.time() - (web_sync.FETCH_DAYS - 1) * 86400
        write_json(web_sync.fetched_path(self.state), {topic: old})
        ev2 = self._inbound(raw_peer="oc_peer_web", raw_msg="om_web_2", text="/agent 再看看是谁拉的",
                            reply_to_message_id=ev1.message_id, thread_id=ev1.message_id)
        with mock.patch.object(claude.runtime, "enqueue_reply_job", side_effect=lambda job, name: seen_jobs.append(job)):
            self.app.handle_channel_event(ev2, self.ctx)
        self.assertEqual(len(seen_jobs), 2)
        self.assertEqual(seen_jobs[1].topic_id, topic)
        self.assertGreater(web_sync.fetched(self.state, time.time())[topic], old + 86400)

    def test_external_agent_prompts_inject_audience_guidance(self) -> None:
        from covey.app.prompts import external_agent_note, external_agent_rules

        note = external_agent_note(chat_title="张江梓", chat_type="p2p", impersonates_owner=True)
        rules = external_agent_rules(
            "Claude",
            "当前工作区：demo",
            note,
        )
        self.assertIn("外部私聊「张江梓」", rules)
        self.assertIn("以用户本人的名义统一发回", rules)
        self.assertIn("不写内部排查过程", rules)
        self.assertIn("requires_user=true", rules)
        self.assertNotIn("分两层交付", rules)
        # Who reads what is said in one place, and the contract's "reply" and local reports are the owner's.
        self.assertEqual(rules.count("通过 /agent 触发"), 1)
        self.assertIn("这一轮谁看什么（以这一段为准）", rules)
        self.assertIn("执行约定里“飞书回复”“完整证据放本地文件”说的是给用户本人的回复", rules)
        self.assertIn("决策背景写在问题卡里给他看", rules)

        # Also verify Runs.bridge_rules picks up persisted external_session automatically.
        ext_chat = channel_ids.make_chat_id("extchat", "acct1", "oc_peer_prompt")
        write_topic(
            self.state,
            topic_id="ext_prompt_1",
            chat_id=ext_chat,
            root_id="m_pr_1",
            answer_only=True,
            external_session={
                "channel": "extchat",
                "account_id": "acct1",
                "chat_id": ext_chat,
                "raw_peer_id": "oc_peer_prompt",
                "chat_type": "group",
                "audience": "external",
                "chat_title": "研发项目群",
                "impersonates_owner": True,
                "isolated": True,
                "source_raw_message_id": "om_pr_1",
            },
        )
        claude = self.app.apps["claude"]
        job = make_job(topic_id="ext_prompt_1", chat_id=ext_chat, message_id="m_pr_1", job_id=95)
        job.reply_channel = "extchat"
        ctx = dataclasses.replace(claude.harness.context, topic_id="ext_prompt_1", channel="extchat")
        live_rules = claude.runs.bridge_rules(ctx, job, fresh=True)
        self.assertIn("外部群聊「研发项目群」", live_rules)
        self.assertIn("以用户本人的名义统一发回", live_rules)

        resumed = resume_reminders(external_agent=True)
        self.assertIn("外部会话", resumed)
        self.assertIn("requires_user=true", resumed)

    def test_footer_only_once_on_final_answer_segment_and_respects_max_text(self) -> None:
        caps = ChannelCapabilities(format="plain", max_text=60)
        long_body = "/agent 开头验证防自触发。\n\n" + ("这是一段很长的正式答复内容，用于触发多分段切分。" * 6)
        segments = render_answer_segments(
            long_body,
            capabilities=caps,
            leading_guard=ZERO_WIDTH_JOIN,
            tail_signature=AGENT_SIGNATURE,
        )
        self.assertGreater(len(segments), 1)
        self.assertTrue(segments[0].startswith(ZERO_WIDTH_JOIN))
        for seg in segments:
            self.assertLessEqual(len(seg), caps.max_text)
        for seg in segments[:-1]:
            self.assertNotIn(AGENT_SIGNATURE, seg)
        self.assertTrue(segments[-1].endswith(AGENT_SIGNATURE))
        self.assertEqual(sum(seg.count(AGENT_SIGNATURE) for seg in segments), 1)

        # Non-answer kinds never receive the footer.
        adapter = _FakeChannelAdapter("extchat", max_text=120)
        presenter = PlainPresenter(retry_delays=())
        target = ChannelTarget(channel="extchat", chat_id="ch_x", raw_peer_id="p1")
        presenter.deliver_text(adapter, target, delivery_key="k-note", text="状态提示", kind="note", tail_signature=AGENT_SIGNATURE)
        self.assertEqual(adapter.sends[0][2].kind, "note")
        self.assertNotIn(AGENT_SIGNATURE, adapter.sends[0][2].text)

    def test_settle_plain_reaction_retries_when_unreact_fails(self) -> None:
        adapter = _FakeChannelAdapter("extchat", impersonates_owner=True, reactions=True, unreact_ok=False)
        self.app.runtime.channels.register(adapter)
        chat_id = channel_ids.make_chat_id("extchat", "acct1", "oc_peer_rx")
        adapter.remember_peer(chat_id, "oc_peer_rx", "acct1")
        write_topic(
            self.state,
            topic_id="ext_rx_1",
            chat_id=chat_id,
            root_id="m_rx_1",
            answer_only=True,
            external_session={
                "channel": "extchat",
                "account_id": "acct1",
                "chat_id": chat_id,
                "raw_peer_id": "oc_peer_rx",
                "chat_type": "p2p",
                "audience": "external",
                "chat_title": "测试联系人",
                "impersonates_owner": True,
                "isolated": True,
                "source_raw_message_id": "om_rx_raw",
            },
        )
        rec = write_job(
            self.state, "m_rx_1", job_id=81, topic_id="ext_rx_1", chat_id=chat_id, status="done",
            execution_status="done", reply_channel="extchat", reply_chat_id=chat_id,
            reply_peer_id="oc_peer_rx", raw_message_id="om_rx_raw",
        )
        ctx = dataclasses.replace(self.ctx, topic_id="ext_rx_1", channel="extchat", account_id="acct1")
        # First attempt fails unreact -> returns False and must NOT mark plain_reaction_settled.
        self.assertFalse(saved_send.settle_plain_reaction(self.app.runtime, ctx, rec, status="done"))
        self.assertNotEqual(find_job_record(self.state, "m_rx_1").get("plain_reaction_settled"), True)
        self.assertEqual(adapter.reacts, [])

        # Second attempt succeeds -> clears OnIt, puts DONE, and marks plain_reaction_settled=True.
        adapter.unreact_ok = True
        self.assertTrue(saved_send.settle_plain_reaction(self.app.runtime, ctx, rec, status="done"))
        self.assertTrue(find_job_record(self.state, "m_rx_1").get("plain_reaction_settled"))
        self.assertIn(("om_rx_raw", butler_reactions.DONE), adapter.reacts)

    def test_butler_topic_read_allows_external_channel_topics_and_questions(self) -> None:
        ext_chat = channel_ids.make_chat_id("extchat", "acct1", "oc_peer_read")
        write_topic(
            self.state,
            topic_id="a1b2c3d4e5f60718",
            chat_id=ext_chat,
            root_id="m_ext_read",
            topic_number=9988,
            title="外部排查测试",
            answer_only=True,
            external_session={
                "channel": "extchat",
                "account_id": "acct1",
                "chat_id": ext_chat,
                "raw_peer_id": "oc_peer_read",
                "chat_type": "p2p",
                "audience": "external",
                "chat_title": "张江梓",
                "impersonates_owner": True,
                "isolated": True,
                "source_raw_message_id": "om_ext_read",
            },
        )
        write_job(
            self.state, "m_ext_read", job_id=91, topic_id="a1b2c3d4e5f60718", chat_id=ext_chat,
            status="waiting_user", user_text="整理上周数据", final_text="这是草稿内容",
        )
        q_dir = self.state / "questions"
        q_dir.mkdir(parents=True, exist_ok=True)
        write_json(q_dir / "tok9988.json", {
            "token": "tok9988",
            "topic_id": "a1b2c3d4e5f60718",
            "chat_id": ext_chat,
            "job_id": 91,
            "job_key": "m_ext_read",
            "status": "pending",
            "blocking": True,
            "display_pending": False,
            "created_at": time.time(),
            "questions": [{"id": "q1", "question": "要发回同事吗？", "options": [{"label": "发"}, {"label": "不发"}]}],
        })
        runtime = SimpleNamespace(
            log=lambda msg: None,
            access=SimpleNamespace(
                owner_chat=lambda: "oc_dm",
                owner_space=lambda: "oc_dm",
                feishu_owner_chat=lambda: "oc_dm",
                feishu_deliverable=lambda c: True,
                owner_id=lambda: "ou_owner",
            ),
            shutdown=threading.Event(),
        )
        topics_stub = SimpleNamespace(harnesses={}, default="claude", target=lambda *args: None)
        env = ButlerEnv(runtime, topics_stub, None, None, state_dir=self.state, profile="unit")
        req = SimpleNamespace(args={"topic": "T9988"}, job_key="main-1", topic_id="butler_dm")
        res = butler_tools.topic_read(env, req)
        self.assertTrue(res["ok"], res)
        self.assertIn("T9988", res["text"])
        self.assertIn("张江梓", res["text"])
        self.assertIn("整理上周数据", res["text"])
        self.assertIn("要发回同事吗？", res["text"])
        self.assertEqual((res.get("data") or {}).get("pending_questions"), 1)

        # Lookup by hex topic_id works too, while default resolve (write tools) still blocks external topics.
        req_hex = SimpleNamespace(args={"topic": "a1b2c3d4e5f60718"}, job_key="main-1", topic_id="butler_dm")
        self.assertTrue(butler_tools.topic_read(env, req_hex)["ok"])
        with self.assertRaises(ValueError):
            butler_tools.resolve(env, "oc_dm", "T9988")


if __name__ == "__main__":
    unittest.main()
