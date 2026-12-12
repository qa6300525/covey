from __future__ import annotations

import dataclasses
import json
import subprocess
import unittest
import uuid
from unittest import mock


from covey.feishu.cardkit import send_card_message
from covey.feishu.delivery import send_message_with_fallback
from covey.core.jobs import find_job_record
from covey.core.history_storage import recent_history
from covey.core.topics import context_for_topic, remember_topic_message
from support.fake_lark import FakeCardKit
from support.sessions import write_session_id
from support.world import TopicFixture, build_claude_app


class TopicTest(TopicFixture, unittest.TestCase):
    def test_repeated_callback_topic_resolution_does_not_rewrite_aliases(self):
        topic = self.topic('root')
        with mock.patch('covey.core.topics.write_private_text') as write:
            for _ in range(3):
                self.assertEqual(self.topic('root').topic_id, topic.topic_id)
            write.assert_not_called()

    def test_job_lookup_is_scoped_to_topic_chat_backend_and_id(self):
        topic = self.topic('root')
        record = dict(backend='claude', kind='chat', job_id=10)
        with mock.patch('covey.app.harnesses.directory_store') as store:
            store.return_value.query.return_value=[(None, record)]
            self.assertEqual(self.app.harness.topic_record(topic, 'chat', 10), record)
            store.return_value.query.assert_called_once_with(topic_id=topic.topic_id, chat_id='chat', job_id=10)
            record['backend']='codex'
            self.assertIsNone(self.app.harness.topic_record(topic, 'chat', 10))
            # A job of the removed 豆包 Harness is none's (旧卡统一回已失效: its card's buttons get 已失效, app/clicks/card_routing.py).
            record['backend']='doubao'
            self.assertIsNone(self.app.harness.topic_record(topic, 'chat', 10))
            self.assertEqual(self.app.harness.topic_records(topic, 'chat'), [])

    def test_interleaved_topics_resume_their_own_session_and_history(self):
        write_session_id(self.ctx.session_path, str(uuid.uuid4()))
        self.receive("om_a", "主题甲")
        a = self.work()
        self.receive("om_b", "主题乙")
        b = self.work()
        self.assertIsNone(self.backend.calls[0][2])
        self.assertIsNone(self.backend.calls[1][2])
        self.assertNotEqual(a.session_id, b.session_id)
        self.receive("om_a2", "甲的追问", root="om_a", thread="omt_a")
        a2 = self.work()
        self.assertEqual(a.session_id, a2.session_id)
        self.assertEqual(a.session_path, a2.session_path)
        self.assertNotIn("主题乙", self.backend.calls[-1][1])
        self.assertEqual(a2.reply_to_message_id, "om_a")
        self.assertEqual(self.app.messenger.send_message.call_args.kwargs["reply_to_message_id"], "om_a")
        data = find_job_record(self.ctx.state_dir, "om_a2")
        self.assertEqual(data["topic_id"], a.topic_id)
        self.assertEqual(data["reply_to_message_id"], "om_a")



    def test_binding_survives_restart_and_workspace_switch(self):
        a = self.topic("om_a")
        sid = str(uuid.uuid4())
        write_session_id(a.session_path, sid)
        changed = dataclasses.replace(self.ctx, workspace_name="other", workdir=self.root / "other")
        again = context_for_topic(changed, {"chat_id": "oc_chat", "message_id": "om_next", "root_id": "om_a"},
                                  lambda workdir: workdir)
        self.assertEqual(again.workdir, a.workdir)
        self.assertEqual(again.session_path, a.session_path)
        self.assertEqual(build_claude_app().sessions.read_session_id(again.session_path), sid)

    def test_chat_isolation_and_thread_alias(self):
        a = self.topic("om_a", thread_id="omt_a")
        followup = self.topic("om_b", thread_id="omt_a")
        self.assertEqual(a.session_path, followup.session_path)
        other_chat = self.topic("om_b", chat="oc_other", thread_id="omt_a")
        self.assertNotEqual(a.session_path, other_chat.session_path)
        root_and_thread = self.topic("om_c", root_id="om_a", thread_id="omt_a")
        self.assertEqual(root_and_thread.session_path, a.session_path)
        root_only = self.topic("om_d", root_id="om_a")
        self.assertEqual(root_only.session_path, a.session_path)

    def test_a_top_level_quote_of_a_message_no_topic_knows_is_a_topic_of_its_own(self):
        """T1056: in a group the owner quoted a member's older message and @ the bot (Feishu: root_id and parent_id that
        message, no thread_id); the topic opened on the quoted message, so its card went into that message's thread, not
        under the @. It is the message's own now, its cards under it; a quote of a topic's message still goes there."""
        from covey.app.butler_reactions import top_message
        event = {"chat_id": "oc_chat", "message_id": "om_at", "root_id": "om_old", "parent_id": "om_old"}
        quote = context_for_topic(self.ctx, event, lambda _: self.root)
        self.assertEqual(quote.reply_to_message_id, "om_at")
        self.assertEqual(json.loads((quote.history_path.parent / "topic.json").read_text())["root_id"], "om_at")
        self.assertEqual(top_message(quote, event), "")  # Its card is under it: no reactions to say how it stands.
        # Its thread is its own; another reply to the quoted message is no turn of it.
        self.assertEqual(self.topic("om_next", root_id="om_at", thread_id="omt_at").topic_id, quote.topic_id)
        self.assertNotEqual(self.topic("om_again", root_id="om_old", parent_id="om_old").topic_id, quote.topic_id)
        # A quote of the topic's message, at the top level or down a quote chain, still goes to it.
        self.assertEqual(self.topic("om_q", root_id="om_at", parent_id="om_at").topic_id, quote.topic_id)
        self.assertEqual(self.topic("om_q2", root_id="om_older", parent_id="om_at").topic_id, quote.topic_id)
        # In a thread (a thread on a member's message) the topic is its root's, as before.
        thread = self.topic("om_in", root_id="om_t", parent_id="om_t", thread_id="omt_t")
        self.assertEqual(thread.reply_to_message_id, "om_t")
        # A topic opened on its root before (its topic.json under the root's key) keeps it.
        older = self.topic("om_root")
        for alias in (older.history_path.parent.parent / "aliases").glob("*.json"):
            if json.loads(alias.read_text())["topic_id"] == older.topic_id:
                alias.unlink()
        self.assertEqual(self.topic("om_late", root_id="om_root", parent_id="om_root").topic_id, older.topic_id)

    def test_queued_jobs_keep_topic_paths(self):
        self.receive("om_a", "甲")
        self.receive("om_b", "乙")
        self.receive("om_a2", "甲追问", root="om_a")
        jobs = [self.app.runtime.jobs.queue.get_nowait() for _ in range(3)]
        self.assertEqual(jobs[0].session_path, jobs[2].session_path)
        self.assertNotEqual(jobs[0].session_path, jobs[1].session_path)
        self.assertNotIn("甲追问", json.dumps(jobs[0].history_snapshot, ensure_ascii=False))
        self.assertNotIn("乙", json.dumps(recent_history(jobs[2].history_path), ensure_ascii=False))






    def test_card_callback_restores_topic_without_network(self):
        ctx = self.topic("om_a")
        remember_topic_message(ctx.state_dir, ctx.topic_id, "oc_chat", "om_card")
        self.app.runtime.owner_open_id = "ou"
        with mock.patch("covey.feishu.message_read.fetch_message_detail") as fetch, \
             mock.patch.object(self.app, "unclaimed_card_action") as handle:
            self.app.handle_card_action_event({"operator_id": "ou", "chat_id": "oc_chat",
                                               "message_id": "om_card"}, self.ctx)
        fetch.assert_not_called()
        self.assertEqual(handle.call_args.args[1].topic_id, ctx.topic_id)
        self.assertEqual(handle.call_args.args[1].session_path, ctx.session_path)

    def test_stream_replacement_keeps_original_root(self):
        from covey.core.jobs import BridgeReplyJob
        from covey.app.clicks.task_card import StreamingCard

        job = BridgeReplyJob(1, "question", "oc", "om_in", 0,
                             reply_to_message_id="om_root", topic_id="topic")
        with mock.patch.object(StreamingCard, "create", return_value=None) as create:
            dataclasses.replace(self.app.cards.stream, send_text_message=self.app.messenger.send_message).replace_card(
                None, job, "answer", "failed", "unit")
        replacement = create.call_args.args[1]
        self.assertEqual(replacement.reply_to_message_id, "om_root")
        self.assertEqual(replacement.topic_id, "topic")
        self.assertNotEqual(replacement.message_id, job.message_id)
        self.assertEqual(self.app.messenger.send_message.call_args.kwargs["reply_to_message_id"], "om_root")

    def test_stale_job_notice_returns_to_original_topic(self):
        with FakeCardKit(None) as lark:
            self.receive("om_a", "甲")
            self.app.runtime.jobs.queue.get_nowait()
            self.app.notify_stale_jobs(self.ctx)
        self.assertEqual(self.app.messenger.send_message.call_args.kwargs["reply_to_message_id"], "om_a")
        self.assertEqual([(call.method, call.path) for call in lark.calls], [("POST", "/open-apis/cardkit/v1/cards")])
        lark.send.assert_not_called()


class TopicDeliveryTest(unittest.TestCase):
    def test_markdown_failure_and_split_fallback_never_escape_topic(self):
        def run(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 2 if "--markdown" in argv else 0,
                "{}" if "--markdown" not in argv else '',
                '{"ok":false,"error":{"type":"validation","param":"--markdown"}}' if "--markdown" in argv else '')
        with mock.patch("covey.feishu.delivery.subprocess.run", side_effect=run) as call:
            result = send_message_with_fallback(
                profile=None, chat_id="oc", text="long message " * 10, idempotency_key="key",
                message_format="markdown", chunk_limit=40, fallback_chunk_limit=15,
                log=lambda _: None, fallback_key_prefix="unit", reply_to_message_id="om_root",
            )
        self.assertTrue(result)
        self.assertGreater(len(call.call_args_list), 2)
        for c in call.call_args_list:
            argv = c.args[0]
            self.assertIn("+messages-reply", argv)
            self.assertIn("--reply-in-thread", argv)
            self.assertNotIn("+messages-send", argv)
            self.assertEqual(argv[argv.index("--message-id") + 1], "om_root")

    def test_split_fallback_stops_at_the_first_failed_piece_and_keeps_its_failure(self):
        from covey.feishu.transport import last_failure
        sent, tried = [], set()
        def run(argv, **kwargs):
            text = argv[argv.index("--text") + 1] if "--text" in argv else ""
            tried.add(text)
            if "--markdown" in argv or len(text) > 15:
                return subprocess.CompletedProcess(argv, 2, "", '{"ok":false,"error":{"type":"validation","param":"--text"}}')
            if len(sent) == 1:
                return subprocess.CompletedProcess(argv, 2, "", '{"ok":false,"error":{"type":"network"}}')
            sent.append(text)
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        with mock.patch("covey.feishu.delivery.subprocess.run", side_effect=run):
            result = send_message_with_fallback(
                profile=None, chat_id="oc", text="long message " * 3, idempotency_key="key",
                message_format="markdown", chunk_limit=40, fallback_chunk_limit=15,
                log=lambda _: None, fallback_key_prefix="unit", reply_to_message_id="om_root",
            )
        self.assertFalse(result)
        self.assertEqual(sent, ["long message lo"])
        self.assertEqual(tried, {"", "long message long message long message ", "long message lo", "ng message long"})
        self.assertEqual(last_failure().category, "network")

    AUDIT = ('{"ok":false,"error":{"type":"api","code":230028,'
             '"message":"The messages do NOT pass the audit, ext=contain sensitive data: EMAIL_ADDRESS"}}')

    def audit_send(self, text, refuse):
        """send_message_with_fallback of ``text`` where Feishu's audit refuses what ``refuse`` says: (result, [(text, key)])."""
        tried = []
        def run(argv, **kwargs):
            body = argv[argv.index("--markdown") + 1]
            tried.append((body, argv[argv.index("--idempotency-key") + 1]))
            if refuse(body):
                return subprocess.CompletedProcess(argv, 1, "", self.AUDIT)
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        with mock.patch("covey.feishu.delivery.subprocess.run", side_effect=run):
            result = send_message_with_fallback(
                profile=None, chat_id="oc", text=text, idempotency_key="key",
                message_format="markdown", chunk_limit=4000, fallback_chunk_limit=1500,
                log=lambda _: None, fallback_key_prefix="unit", reply_to_message_id="om_root",
            )
        return result, tried

    def test_a_reply_feishu_audit_refuses_for_an_email_is_sent_again_masked(self):
        # T252 (2026-10-31): 230028 refused #1812's reply for git's author email; every resend was the same text.
        from covey.feishu.delivery import MASKED_NOTE
        from covey.feishu.transport import last_failure
        text = "作者邮箱是 `alice@example.com`，仓库 git@github.com:me/repo.git，电话 13812345678"
        result, tried = self.audit_send(text, lambda body: "alice@" in body)
        self.assertTrue(result)
        self.assertEqual(len(tried), 2)
        masked, key = tried[1]
        self.assertNotEqual(key, tried[0][1])
        self.assertEqual(masked, "作者邮箱是 `…@example.com`，仓库 …@github.com:me/repo.git，电话 13812345678"
                                 "\n\n" + MASKED_NOTE)  # The audit named emails only: the phone number stays.
        self.assertIsNone(last_failure())

    def test_a_reply_still_refused_masked_keeps_the_audit_failure(self):
        from covey.feishu.transport import last_failure
        result, tried = self.audit_send("mail me: a.b@example.com", lambda body: True)
        self.assertFalse(result)
        self.assertEqual(len(tried), 2)
        self.assertEqual(last_failure().category, "audit_rejected")
        result, tried = self.audit_send("nothing to mask here", lambda body: True)
        self.assertFalse(result)
        self.assertEqual(len(tried), 1)  # The same text again would be refused again.
        self.assertEqual((last_failure().category, last_failure().code), ("audit_rejected", "230028"))

    def test_masking_takes_what_the_audit_names_or_every_kind(self):
        from covey.feishu.delivery import mask_sensitive
        text = "x@example.com +86 13912345678 1793438301110 v1.13912345678 @types/node"
        self.assertEqual(mask_sensitive(text, "contain sensitive data: PHONE_NUMBER"),
                         "x@example.com 139****5678 1793438301110 v1.13912345678 @types/node")
        self.assertEqual(mask_sensitive(text, "The messages do NOT pass the audit"),
                         "…@example.com 139****5678 1793438301110 v1.13912345678 @types/node")

    def test_streaming_card_send_is_a_topic_reply(self):
        response = subprocess.CompletedProcess([], 0, '{"ok":true,"data":{"message_id":"om_card"}}', "")
        with mock.patch("covey.feishu.transport.subprocess.run", return_value=response) as call:
            message_id, _ = send_card_message(None, "oc", "card_1", "key", log=lambda _: None,
                                               reply_to_message_id="om_root")
        self.assertEqual(message_id, "om_card")
        argv = call.call_args.args[0]
        self.assertIn("+messages-reply", argv)
        self.assertIn("--reply-in-thread", argv)
        self.assertEqual(argv[argv.index("--message-id") + 1], "om_root")

    def test_legacy_non_topic_send_remains_available(self):
        response = subprocess.CompletedProcess([], 0, '{"ok":true,"data":{"message_id":"om_card"}}', "")
        with mock.patch("covey.feishu.transport.subprocess.run", return_value=response) as call:
            send_card_message(None, "oc", "card_1", "key", log=lambda _: None)
        self.assertIn("+messages-send", call.call_args.args[0])
        self.assertNotIn("--reply-in-thread", call.call_args.args[0])

    def test_synthetic_reply_targets_unwrap_edits_and_never_reach_feishu(self):
        from covey.app.clicks.task_card import card_target
        from covey.core.jobs import BridgeReplyJob
        from covey.core.text import feishu_reply_id, normalize_reply_target
        from covey.feishu.message_request import message_argv
        from covey.feishu.messenger import Messenger

        self.assertEqual(normalize_reply_target("edit-om_x100abc-1796458598020"), "om_x100abc")
        self.assertEqual(normalize_reply_target("edit-om_a-b-1796458598020"), "om_a-b")
        self.assertEqual(feishu_reply_id("edit-om_x100abc-1796458598020"), "om_x100abc")
        for synthetic in ("recall-om_1", "web-op1", "lead-p1-1", "collab-c1", "requeue-abc",
                          "answer-tok", "ask-1", "main-1", "revisit-1", "edit-web-op1-1234"):
            self.assertEqual(normalize_reply_target(synthetic), "", synthetic)
            self.assertEqual(feishu_reply_id(synthetic), "", synthetic)
        self.assertEqual(feishu_reply_id("unknown-synthetic-1"), "")

        edited_argv = message_argv("named", chat_id="oc_1", reply_to="edit-om_x100abc-1796458598020",
                                   flag="--markdown", value="hi", key="k1")
        self.assertIn("+messages-reply", edited_argv)
        self.assertEqual(edited_argv[edited_argv.index("--message-id") + 1], "om_x100abc")
        for bad in ("recall-om_1", "web-op1", "unknown-synthetic-1"):
            top_argv = message_argv("named", chat_id="oc_1", reply_to=bad, flag="--markdown", value="hi", key="k2")
            self.assertIn("+messages-send", top_argv)
            self.assertNotIn("--message-id", top_argv)
            self.assertEqual(top_argv[top_argv.index("--chat-id") + 1], "oc_1")

        self.assertEqual(card_target(BridgeReplyJob(1, "q", "oc_1", "edit-om_1-2000", 0,
                                                    reply_to_message_id="edit-om_1-2000")), "om_1")
        self.assertEqual(card_target(BridgeReplyJob(1, "q", "oc_1", "recall-om_1", 0,
                                                    reply_to_message_id="recall-om_1")), "")

        from pathlib import Path
        messenger = Messenger(lambda _: None)
        with self.assertRaises(ValueError):
            messenger.reply_image("named", "recall-om_1", Path("/tmp/a.png"))
        with mock.patch("covey.feishu.messenger.subprocess.run",
                        return_value=subprocess.CompletedProcess([], 0, "{}", "")) as run:
            messenger.reply_image("named", "edit-om_1-2000", Path("/tmp/a.png"))
            argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index("--message-id") + 1], "om_1")


class SyntheticTopicResolutionTest(TopicFixture, unittest.TestCase):
    def test_topic_context_and_resolve_reply_target_repair_dirty_roots(self):
        from covey.core.butler import butler_topic_id
        from covey.core.topics import resolve_reply_target, topic_file

        dirty = self.topic("edit-om_orig-1796458598020")
        self.assertEqual(dirty.reply_to_message_id, "om_orig")
        self.assertEqual(resolve_reply_target(self.ctx.state_dir, dirty.topic_id, "edit-om_orig-1796458598020"), "om_orig")
        self.assertEqual(resolve_reply_target(self.ctx.state_dir, dirty.topic_id, "recall-om_orig"), "om_orig")

        clean = self.topic("om_real_root")
        self.assertEqual(resolve_reply_target(self.ctx.state_dir, clean.topic_id, "recall-om_x"), "om_real_root")
        self.assertEqual(resolve_reply_target(self.ctx.state_dir, clean.topic_id, "unknown-synthetic"), "om_real_root")

        recalled = self.topic("recall-om_gone")
        self.assertEqual(recalled.reply_to_message_id, "")
        self.assertEqual(resolve_reply_target(self.ctx.state_dir, recalled.topic_id, "recall-om_gone"), "")

        butler_id = butler_topic_id("oc_chat")
        path = topic_file(self.ctx.state_dir, butler_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"topic_id": butler_id, "chat_id": "oc_chat", "root_id": "",
                                    "workspace_name": self.ctx.workspace_name, "workdir": str(self.ctx.workdir)}))
        remember_topic_message(self.ctx.state_dir, butler_id, "oc_chat", "edit-om_b1-2000")
        remember_topic_message(self.ctx.state_dir, butler_id, "oc_chat", "recall-om_b1")
        with mock.patch("covey.core.butler.enabled", return_value=True):
            edited_ctx = context_for_topic(self.ctx, {"chat_id": "oc_chat", "message_id": "edit-om_b1-2000"}, lambda d: d)
            recalled_ctx = context_for_topic(self.ctx, {"chat_id": "oc_chat", "message_id": "recall-om_b1"}, lambda d: d)
        self.assertEqual((edited_ctx.topic_id, edited_ctx.reply_to_message_id), (butler_id, "om_b1"))
        self.assertEqual((recalled_ctx.topic_id, recalled_ctx.reply_to_message_id), (butler_id, ""))
