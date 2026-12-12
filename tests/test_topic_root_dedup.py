"""Thread follow-ups stop re-pasting the topic root message once the native session has seen it.

- Resumed native session (group or private thread) whose session already saw the root message omits the
  Bridge-generated TOPIC_ROOT_HEAD background block (and reconciles trailing document_link_note).
- Fresh sessions (first turn replying to an unmentioned root, cleared session), model/Harness switches
  (app/binding.py switch_topic), unresumable reopens (worker._should_reopen_unresumable) and account relays
  (sessions.relay) keep the root background so the new model does not lose thread context.
- Explicit quotes of non-root messages, replies under a different root card, butler threads, and sessions
  whose prior turns never saw the root message keep their context intact.
"""
from __future__ import annotations

import json
import os
import unittest
import uuid
from unittest import mock

from support.world import UnifiedCase
from covey.app.binding import switch_topic
from covey.core.groups import activated, save_group
from covey.core.harness import RunResult
from covey.core.jobs import context_for_job
from covey.core.result import ExecutionOutcome
from covey.core.state import write_json
from covey.core.topics import read_topic
from covey.feishu.events import REPLY_CONTEXT
from covey.feishu.media import enrich_incoming_event

BOT = {"id": "ou_bot", "key": "@_user_1", "name": "Covey"}
GROUP_CHAT = "oc_team_root_dedup"
PRIVATE_CHAT = "oc_private_root_dedup"
MEMBER = "ou_member0012345678"
ROSTER = [{"id": "owner", "name": "李四"}, {"id": MEMBER, "name": "张三"}]


def _detail_item(mid: str, text: str, sender_id: str = MEMBER, *, msg_type: str = "text") -> dict:
    body = json.dumps({"text": text}, ensure_ascii=False) if msg_type == "text" else text
    return {
        "ok": True,
        "data": {
            "items": [{
                "message_id": mid,
                "msg_type": msg_type,
                "create_time": "1796000000000",
                "sender": {"id": sender_id, "sender_type": "user"},
                "body": {"content": body},
            }]
        },
    }


def _group_event(mid: str, text: str, sender: str = MEMBER, **fields) -> dict:
    return {
        "chat_id": GROUP_CHAT,
        "chat_type": "group",
        "sender_type": "user",
        "sender_id": sender,
        "message_id": mid,
        "message_type": "text",
        "content": json.dumps({"text": f"@_user_1 {text}"}, ensure_ascii=False),
        "mentions": [BOT],
        REPLY_CONTEXT: True,
        **fields,
    }


def _private_event(mid: str, text: str, **fields) -> dict:
    return {
        "chat_id": PRIVATE_CHAT,
        "chat_type": "p2p",
        "sender_type": "user",
        "sender_id": "owner",
        "message_id": mid,
        "message_type": "text",
        "content": json.dumps({"text": text}, ensure_ascii=False),
        REPLY_CONTEXT: True,
        **fields,
    }


class TopicRootDedupTests(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.access = self.app.runtime.access
        self.access.identify(app_id="cli_app", bot_open_id="ou_bot")
        self.access.lookup = lambda profile, chat_id: {"external": False}
        self.access.members = lambda profile, chat_id: ROSTER
        write_json(self.ctx.state_dir / "bot-identity.json", {"owner": "owner", "owner_name": "李四"})
        save_group(self.ctx.state_dir, GROUP_CHAT, lambda record: activated(record, "owner", False))
        self.details: dict[str, dict] = {}
        self.recorded: list[tuple[str, str | None, str]] = []
        self.default_app = self.app.apps["claude"]
        self.app.topics.default_harness = "claude"
        for name, app in self.app.apps.items():
            app.cards.streaming = False
            self._install_runner(name, app)

    def _install_runner(self, name: str, app, handler=None) -> None:
        def _default_run(request):
            sid = request.session_id or str(uuid.uuid4())
            self.recorded.append((name, request.session_id, request.prompt))
            request.callbacks.session(sid)
            return RunResult(f"答复-{len(self.recorded)}", sid)

        app.harness.backend.run = handler or _default_run

    def _fetch_detail(self, message_id: str, _profile=None) -> dict:
        return self.details.get(message_id, {"ok": False, "error": f"missing {message_id}"})

    def _send_and_run(self, event: dict, *, env: dict[str, str] | None = None):
        real = enrich_incoming_event
        patches = [
            mock.patch(
                "covey.app.app.enrich_incoming_event",
                side_effect=lambda *a, **k: real(*a, **{**k, "message_detail_fetcher": self._fetch_detail}),
            ),
            mock.patch("covey.app.panels.group_context.block", return_value=""),
        ]
        if env:
            patches.append(mock.patch.dict(os.environ, env))
        with patches[0], patches[1], (patches[2] if len(patches) > 2 else mock.MagicMock()):
            self.app.handle_event(event, self.ctx)
            for app in self.app.apps.values():
                while not app.runtime.jobs.queue.empty():
                    job = app.runtime.jobs.queue.get_nowait()
                    app.process_reply_job(job, context_for_job(self.ctx, job))
                    return app, job
        self.fail("expected a queued job to run")

    def test_group_thread_resumed_omits_root_while_fresh_keeps_it(self) -> None:
        # Case 1: Thread starts from an unmentioned root message; Turn 1 is fresh so it keeps root background,
        # and Turn 2 resumes the native session so it omits the repeated root block.
        root_text = "第一轮根消息：请核查服务启动超时的原因"
        self.details["om_unmentioned_root"] = _detail_item("om_unmentioned_root", root_text)

        self._send_and_run(_group_event(
            "om_d1", "帮忙先看看这个问题",
            root_id="om_unmentioned_root", parent_id="om_unmentioned_root", thread_id="omt_unmentioned",
        ))
        self.assertIsNone(self.recorded[-1][1])
        self.assertIn("话题起始消息（背景参考）：", self.recorded[-1][2])
        self.assertIn(root_text, self.recorded[-1][2])

        self._send_and_run(_group_event(
            "om_d2", "顺便查一下另一台机器的报错",
            root_id="om_unmentioned_root", parent_id="om_unmentioned_root", thread_id="omt_unmentioned",
            mentions=[BOT, {"id": "ou_peer", "key": "@_user_2", "name": "王五"}],
        ))
        self.assertIsNotNone(self.recorded[-1][1])
        resumed_prompt = self.recorded[-1][2]
        self.assertIn("发送者：张三（群成员）", resumed_prompt)
        self.assertIn("顺便查一下另一台机器的报错", resumed_prompt)
        self.assertIn("提及信息：", resumed_prompt)
        self.assertNotIn("话题起始消息（背景参考）：", resumed_prompt)
        self.assertNotIn(root_text, resumed_prompt)

        # Case 2: Standard group thread where Turn 1 itself is the root message; Turn 2 resumes and omits root.
        direct_root = "根消息：默认模式偶发停住怎么排查"
        self.details["om_direct_root"] = _detail_item("om_direct_root", direct_root)
        self._send_and_run(_group_event("om_direct_root", direct_root))
        self.assertIsNone(self.recorded[-1][1])
        self.assertIn(direct_root, self.recorded[-1][2])

        self._send_and_run(_group_event(
            "om_direct_2", "换问一个新问题：登录报错排查",
            root_id="om_direct_root", parent_id="om_direct_root", thread_id="omt_direct",
        ))
        self.assertIsNotNone(self.recorded[-1][1])
        self.assertIn("换问一个新问题：登录报错排查", self.recorded[-1][2])
        self.assertNotIn("话题起始消息（背景参考）：", self.recorded[-1][2])
        self.assertNotIn(direct_root, self.recorded[-1][2])

    def test_model_switch_keeps_root_on_first_turn_then_omits_on_resumed(self) -> None:
        root_text = "根问题：先排查队列限流策略"
        self.details["om_sw_root"] = _detail_item("om_sw_root", root_text)

        app1, job1 = self._send_and_run(_group_event("om_sw_root", root_text))
        ctx_topic = context_for_job(self.ctx, job1)

        # Turn 2 resumes original session -> omits root.
        self._send_and_run(_group_event(
            "om_sw_2", "继续查下游重试日志",
            root_id="om_sw_root", parent_id="om_sw_root", thread_id="omt_sw",
        ))
        self.assertIsNotNone(self.recorded[-1][1])
        self.assertNotIn("话题起始消息（背景参考）：", self.recorded[-1][2])

        # Switch model/Harness via switch_topic (clears session pointer and starts fresh on new binding).
        topic_data = read_topic(ctx_topic)
        form = {"harness_id": topic_data["harness_id"], "binding_revision": topic_data.get("binding_revision", 1), "job_id": job1.job_id}
        target_harness = "codex" if "codex" in self.app.apps else app1.spec.name
        switch_topic(self.app.topics, ctx_topic, GROUP_CHAT, form, target_harness, f"{target_harness}-model-v2", "high")

        # Turn 3 is the first turn after switching model -> session_id is None, keeps root once on latest message
        # without duplicating the root block inside earlier history rows.
        self._send_and_run(_group_event(
            "om_sw_3", "换模型后请基于前面结论总结", sender="owner",
            root_id="om_sw_root", parent_id="om_sw_root", thread_id="omt_sw",
        ))
        self.assertIsNone(self.recorded[-1][1])
        switched_prompt = self.recorded[-1][2]
        self.assertEqual(switched_prompt.count("话题起始消息（背景参考）："), 1)
        self.assertIn(root_text, switched_prompt)
        self.assertIn("继续查下游重试日志", switched_prompt)

        # Turn 4 resumes the new model's native session -> omits root again.
        self._send_and_run(_group_event(
            "om_sw_4", "再补查最后一条指标", sender="owner",
            root_id="om_sw_root", parent_id="om_sw_root", thread_id="omt_sw",
        ))
        self.assertIsNotNone(self.recorded[-1][1])
        self.assertIn("再补查最后一条指标", self.recorded[-1][2])
        self.assertNotIn("话题起始消息（背景参考）：", self.recorded[-1][2])
        self.assertNotIn(root_text, self.recorded[-1][2])

    def test_unresumable_reopen_and_session_relay_keep_topic_root(self) -> None:
        root_text = "根问题：批量任务卡在排队阶段"
        self.details["om_unres_root"] = _detail_item("om_unres_root", root_text)

        app, _ = self._send_and_run(_group_event("om_unres_root", root_text))

        # Turn 2: first attempt tries to resume (omits root), fails as unresumable;
        # worker automatically reopens fresh (session_id=None) and restores the topic root.
        attempts: list[tuple[str | None, str]] = []

        def flaky_resume(request):
            attempts.append((request.session_id, request.prompt))
            if request.session_id:
                outcome = ExecutionOutcome("failed", "root_failed", cleanup_confirmed=True, protection_confirmed=True)
                return RunResult("No conversation found with session ID", request.session_id, True, None, outcome,
                                 failure_detail="No conversation found with session ID")
            fresh_sid = str(uuid.uuid4())
            request.callbacks.session(fresh_sid)
            return RunResult("重开后已排查完成", fresh_sid)

        self._install_runner(app.spec.name, app, handler=flaky_resume)
        self._send_and_run(_group_event(
            "om_unres_2", "看看是不是锁文件残留",
            root_id="om_unres_root", parent_id="om_unres_root", thread_id="omt_unres",
        ))
        self.assertEqual(len(attempts), 2)
        self.assertIsNotNone(attempts[0][0])
        self.assertNotIn("话题起始消息（背景参考）：", attempts[0][1])
        self.assertIsNone(attempts[1][0])
        self.assertIn("话题起始消息（背景参考）：", attempts[1][1])
        self.assertIn(root_text, attempts[1][1])
        self.assertIn("[会话续接摘要]", attempts[1][1])

        # Turn 3: sessions.relay refuses the old session (e.g. account quota exhausted) -> fresh turn keeps root.
        self._install_runner(app.spec.name, app)
        with mock.patch.object(app.harness.backend, "session_refusal", create=True, return_value="原账号额度已用完"):
            self._send_and_run(_group_event(
                "om_unres_3", "再确认一下重启后的状态",
                root_id="om_unres_root", parent_id="om_unres_root", thread_id="omt_unres",
            ))
        self.assertIsNone(self.recorded[-1][1])
        self.assertIn("话题起始消息（背景参考）：", self.recorded[-1][2])
        self.assertIn(root_text, self.recorded[-1][2])

    def test_private_chat_thread_matches_group_behavior(self) -> None:
        root_text = "私聊根消息：整理本周发布清单"
        self.details["om_p_root"] = _detail_item("om_p_root", root_text, sender_id="owner")
        env = {"COVEY_BUTLER": "0"}

        app, job1 = self._send_and_run(_private_event("om_p_root", root_text), env=env)
        ctx_topic = context_for_job(self.ctx, job1)

        # Resumed turn in private thread omits root.
        self._send_and_run(_private_event(
            "om_p_2", "再补上回滚步骤",
            root_id="om_p_root", parent_id="om_p_root", thread_id="omt_p1",
        ), env=env)
        self.assertIsNotNone(self.recorded[-1][1])
        self.assertIn("再补上回滚步骤", self.recorded[-1][2])
        self.assertNotIn("话题起始消息（背景参考）：", self.recorded[-1][2])
        self.assertNotIn(root_text, self.recorded[-1][2])

        # Cleared session (fresh session) in private thread keeps root.
        rev, sid = app.sessions.capture_session(ctx_topic)
        with app.runtime.session_lock:
            app.sessions.clear_session(ctx_topic, rev, sid)
        self._send_and_run(_private_event(
            "om_p_3", "重新汇总成一页",
            root_id="om_p_root", parent_id="om_p_root", thread_id="omt_p1",
        ), env=env)
        self.assertIsNone(self.recorded[-1][1])
        self.assertIn("话题起始消息（背景参考）：", self.recorded[-1][2])
        self.assertIn(root_text, self.recorded[-1][2])

    def test_explicit_quote_butler_different_root_and_unseen_root_are_preserved(self) -> None:
        # 1) Turn 1 in a group thread quoted a non-root message (om_mid != om_seen_root), so sid1 never saw om_seen_root.
        # Turn 2 replies to om_seen_root -> keeps root once; Turn 3 resumes -> omits root.
        root_text = "最初需求：把数据迁移到新表"
        mid_text = "中间消息：第三张表字段名已更新"
        self.details["om_seen_root"] = _detail_item("om_seen_root", root_text)
        self.details["om_mid"] = _detail_item("om_mid", mid_text)

        app, job1 = self._send_and_run(_group_event(
            "om_m1", "按这条更新一下脚本",
            root_id="om_seen_root", parent_id="om_mid", thread_id="omt_seen",
        ))
        self.assertIn("回复上下文：", self.recorded[-1][2])
        self.assertIn(mid_text, self.recorded[-1][2])
        self.assertNotIn(root_text, self.recorded[-1][2])

        # Turn 2 resumes sid1, which has not yet seen om_seen_root -> must keep root background.
        self._send_and_run(_group_event(
            "om_m2", "继续对照最初需求检查",
            root_id="om_seen_root", parent_id="om_seen_root", thread_id="omt_seen",
        ))
        self.assertIsNotNone(self.recorded[-1][1])
        self.assertIn("话题起始消息（背景参考）：", self.recorded[-1][2])
        self.assertIn(root_text, self.recorded[-1][2])

        # Turn 3 resumes sid1 after Turn 2 showed om_seen_root -> now omits root background.
        self._send_and_run(_group_event(
            "om_m3", "收尾检查单测",
            root_id="om_seen_root", parent_id="om_seen_root", thread_id="omt_seen",
        ))
        self.assertIsNotNone(self.recorded[-1][1])
        self.assertNotIn("话题起始消息（背景参考）：", self.recorded[-1][2])
        self.assertNotIn(root_text, self.recorded[-1][2])

        # 2) Explicit quote of a non-root message in the same thread on a resumed session is kept.
        self._send_and_run(_group_event(
            "om_m4", "再核对一下你刚才提的字段名",
            root_id="om_seen_root", parent_id="om_mid", thread_id="omt_seen",
        ))
        self.assertIsNotNone(self.recorded[-1][1])
        self.assertIn("回复上下文：", self.recorded[-1][2])
        self.assertIn(mid_text, self.recorded[-1][2])

        # 3) Different thread root card (e.g. quoting a relay card in its own thread) is not stripped.
        ctx_topic = context_for_job(self.ctx, job1)
        other_root_prompt = (
            "发送者：张三（群成员）\n\n看下这张卡\n\n"
            "话题起始消息（背景参考）：\n"
            "- parent_id: `om_other_card`\n"
            "- root_id: `om_other_card`\n"
            "- thread_id: `omt_other`\n"
            "话题起始消息：发送者 机器人，类型 `interactive`\n汇总卡内容"
        )
        other_job = type(job1)(
            job_id=99, user_text="看下这张卡", prompt_text=other_root_prompt,
            chat_id=GROUP_CHAT, message_id="om_other_reply", topic_id=ctx_topic.topic_id, timeout=60,
        )
        _, msg_other = app.runs._turn_message(ctx_topic, other_job, self.recorded[-1][1])
        self.assertIn("汇总卡内容", msg_other)

        # 4) Butler session replying inside a panel-card thread never strips the card root.
        from covey.core.butler import butler_topic_id
        butler_tid = butler_topic_id(PRIVATE_CHAT)
        butler_job = type(job1)(
            job_id=100, user_text="展开看第一条",
            prompt_text=(
                "展开看第一条\n\n"
                "话题起始消息（背景参考）：\n"
                "- parent_id: `om_panel`\n"
                "- root_id: `om_panel`\n"
                "- thread_id: `omt_panel`\n"
                "话题起始消息：发送者 机器人，类型 `interactive`\n早间汇总卡"
            ),
            chat_id=PRIVATE_CHAT, message_id="om_b_reply", topic_id=butler_tid, timeout=60,
        )
        _, msg_butler = app.runs._turn_message(self.ctx, butler_job, str(uuid.uuid4()))
        self.assertIn("早间汇总卡", msg_butler)

    def test_drop_topic_root_handles_doc_links_literal_text_and_merged_supplements(self) -> None:
        from covey.core.attachments import document_link_note, drop_topic_root

        root_doc = "https://example.feishu.cn/docx/RootDoc001"
        own_doc = "https://example.feishu.cn/docx/OwnDoc002"
        root_block = (
            "话题起始消息（背景参考）：\n"
            "- parent_id: `om_root`\n"
            "- root_id: `om_root`\n"
            "- thread_id: `omt_1`\n"
            "飞书话题中的 parent_id 可指向话题起始消息，不代表本条消息要补充话题的第一个任务。\n"
            "话题起始消息：发送者 张三，类型 `text`\n"
            f"用户原话：先看文档 {root_doc}"
        )

        # 1) Ghost document_link_note caused solely by the dropped root block disappears; root body lines like
        #    "用户原话：" do not leak out of the dropped block.
        only_root_doc = f"发送者：张三（群成员）\n\n跟进排查\n\n{root_block}\n\n{document_link_note(root_doc)}"
        cleaned = drop_topic_root(only_root_doc, "om_root")
        self.assertEqual(cleaned, "发送者：张三（群成员）\n\n跟进排查")

        # 2) When both follow-up and root have Feishu doc links, link count is reconciled from 2 to 1.
        both_docs = (
            f"发送者：张三（群成员）\n\n新文档 {own_doc}\n\n{root_block}\n\n"
            f"{document_link_note(own_doc + ' ' + root_doc)}"
        )
        reconciled = drop_topic_root(both_docs, "om_root")
        self.assertIn(own_doc, reconciled)
        self.assertNotIn(root_doc, reconciled)
        self.assertIn("消息中有 1 个飞书文档链接", reconciled)
        self.assertNotIn("消息中有 2 个飞书文档链接", reconciled)

        # 3) User's own literal line mentioning "话题起始消息（背景参考）：" without "- parent_id:" is preserved.
        literal = f"为什么每轮都会贴\n话题起始消息（背景参考）：\n这一段？\n\n{root_block}"
        kept_literal = drop_topic_root(literal, "om_root")
        self.assertEqual(kept_literal, "为什么每轮都会贴\n话题起始消息（背景参考）：\n这一段？")

        # 4) Merged pre-start supplement drops both root blocks and reconciles doc notes per segment.
        merged = (
            f"发送者：张三（群成员）\n\n看下 {own_doc}\n\n{root_block}\n\n"
            f"{document_link_note(own_doc + ' ' + root_doc)}\n\n"
            f"用户在任务开始前补充：\n发送者：张三（群成员）\n\n顺便看日志\n\n{root_block}\n\n"
            f"{document_link_note(root_doc)}"
        )
        cleaned_merged = drop_topic_root(merged, "om_root")
        self.assertIn(f"看下 {own_doc}", cleaned_merged)
        self.assertIn("消息中有 1 个飞书文档链接", cleaned_merged)
        self.assertEqual(cleaned_merged.count("消息中有 1 个飞书文档链接"), 1)
        self.assertIn("用户在任务开始前补充：\n发送者：张三（群成员）\n\n顺便看日志", cleaned_merged)
        self.assertNotIn(root_doc, cleaned_merged)
        self.assertNotIn("- parent_id: `om_root`", cleaned_merged)


if __name__ == "__main__":
    unittest.main()
