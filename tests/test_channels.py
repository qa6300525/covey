"""Tests for core/channels.py and app/channels/{registry,feishu_official,plain_presenter,text_router}.py."""
from __future__ import annotations

import unittest
from unittest import mock

from covey.app.answers import MESSAGE
from covey.app.channels.feishu_official import FeishuOfficialChannel
from covey.app.channels.plain_presenter import (
    PlainPresenter,
    render_answer_segments,
    render_owner_send_draft,
    render_question_prompt,
    render_queue_notice,
    render_relay_text,
)
from covey.app.channels.registry import ChannelRegistry
from covey.app.channels.text_router import TextInteractionRouter
from covey.core.channels import (
    CanonicalInboundEvent,
    ChannelAdapter,
    ChannelCapabilities,
    ChannelStatus,
    ChannelTarget,
    FEISHU_OFFICIAL_CAPABILITIES,
    OutboundMessage,
    PLAIN_TEXT_CAPABILITIES,
    PinAdapter,
    ReactionAdapter,
    RichCardAdapter,
    SEND_NOT_SENT,
    SEND_SENT,
    SEND_UNCERTAIN,
    SendResult,
    clean_markdown_for_plain,
    match_option_answer,
    split_text_safe,
)
from covey.core.turn_source import PARTY_OWNER
from covey.feishu import transport
from covey.feishu.messenger import Messenger


class _StubChannel:
    def __init__(
        self,
        channel_id: str,
        *,
        state: str = "connected",
        capabilities: ChannelCapabilities = PLAIN_TEXT_CAPABILITIES,
        results: list[SendResult] | None = None,
    ) -> None:
        self._id = channel_id
        self._state = state
        self._caps = capabilities
        self._results = list(results or [])
        self.sent: list[tuple[ChannelTarget, str, OutboundMessage]] = []
        self.started = False
        self.stopped = False

    @property
    def channel_id(self) -> str:
        return self._id

    @property
    def capabilities(self) -> ChannelCapabilities:
        return self._caps

    def start(self, on_inbound) -> None:
        self.started = True
        self._state = "connected"

    def stop(self) -> None:
        self.stopped = True
        self._state = "stopped"

    def send(self, target: ChannelTarget, ref: str, outbound: OutboundMessage) -> SendResult:
        self.sent.append((target, ref, outbound))
        if self._results:
            return self._results.pop(0)
        return SendResult(outcome=SEND_SENT, message_id=f"m_{self._id}__00000000__s{len(self.sent)}")

    def status(self) -> ChannelStatus:
        return ChannelStatus(channel_id=self._id, state=self._state)


def _owner_event(
    text: str,
    *,
    channel: str = "wechat",
    chat_id: str = "ch_web_owner",
    actor_id: str = "u_wechat__12345678__owner",
    message_id: str = "m_wechat__12345678__msg1",
    event_id: str = "ev-1",
    is_owner: bool = True,
    quoted_text: str = "",
    bot_mentioned: bool = False,
) -> CanonicalInboundEvent:
    return CanonicalInboundEvent(
        channel=channel,
        account_id="acct-1",
        event_id=event_id,
        message_id=message_id,
        chat_id=chat_id,
        actor_id=actor_id,
        text=text,
        is_owner=is_owner,
        quoted_text=quoted_text,
        bot_mentioned=bot_mentioned,
    )


class CoreChannelsTest(unittest.TestCase):
    def test_send_result_and_channel_status_validation(self):
        self.assertTrue(SendResult(outcome=SEND_SENT, message_id="om_1").ok)
        self.assertTrue(SendResult(outcome=SEND_NOT_SENT, retryable=True).should_retry)
        self.assertFalse(SendResult(outcome=SEND_UNCERTAIN, retryable=True).should_retry)
        with self.assertRaises(ValueError):
            SendResult(outcome="bad")  # type: ignore[arg-type]
        self.assertTrue(ChannelStatus(channel_id="wechat", state="connected").ready)
        self.assertFalse(ChannelStatus(channel_id="wechat", state="auth_expired").ready)
        with self.assertRaises(ValueError):
            ChannelStatus(channel_id="wechat", state="running")  # type: ignore[arg-type]

        ev = _owner_event("hi")
        self.assertEqual(ev.reply_target.channel, "wechat")
        self.assertEqual(ev.reply_target.reply_to_message_id, ev.message_id)

    def test_split_text_safe_closes_and_reopens_fences(self):
        code_lines = "\n".join(f"print({i:03d})" for i in range(40))
        doc = f"说明如下：\n```python\n{code_lines}\n```\n结束。"
        parts = split_text_safe(doc, max_chars=120)
        self.assertGreater(len(parts), 2)
        for part in parts:
            self.assertLessEqual(len(part), 120)
            # Every chunk must have balanced triple-backtick fences.
            fences = [line.strip() for line in part.splitlines() if line.strip().startswith("```")]
            self.assertEqual(len(fences) % 2, 0, part)
        self.assertTrue(any(part.startswith("```python\n") for part in parts[1:]))

    def test_split_text_safe_protects_inline_syntax_graphemes_and_truncation(self):
        # Inline link should not be cut in half when room exists.
        text = "请先看文档 " + ("一二三四五六七八九十" * 2) + " [设计说明](https://example.com/a/b/c) 后续步骤"
        parts = split_text_safe(text, max_chars=45)
        self.assertTrue(all(len(p) <= 45 for p in parts))
        self.assertTrue(any("[设计说明](https://example.com/a/b/c)" in p for p in parts))

        # Extended grapheme clusters: ZWJ family emoji and flag pair must never be split.
        family = "👨\u200d👩\u200d👧\u200d👦"
        flag = "🇨🇳"
        emoji_text = f"abc{family}def{flag}ghi"
        chunks = split_text_safe(emoji_text, max_chars=6)
        joined = "".join(chunks)
        self.assertEqual(joined, emoji_text)
        self.assertTrue(any(family in c for c in chunks))
        self.assertTrue(any(flag in c for c in chunks))

        # Truncation past max_segments adds explicit omission notice and keeps max_chars bound.
        long_text = "\n\n".join(f"段落 {i}：" + "内容" * 30 for i in range(12))
        capped = split_text_safe(long_text, max_chars=90, max_segments=3, overflow_note="请在网页查看全文")
        self.assertEqual(len(capped), 3)
        self.assertTrue(all(len(p) <= 90 for p in capped))
        self.assertIn("已省略", capped[-1])
        self.assertIn("网页", capped[-1])

    def test_clean_markdown_for_plain_preserves_code_and_identifiers(self):
        md = (
            "## 测试标题\n\n"
            "这是 **加粗**、*斜体*、~~删除~~、`inline_code` 和 snake_case_name。\n"
            "链接：[主页](https://example.com) 与 ![样图](https://example.com/1.png)\n"
            "| 列A | 列B |\n| --- | --- |\n| 值1 | 值2 |\n\n"
            "```python\n"
            "x = **keep_in_code**\n"
            "```\n"
        )
        plain = clean_markdown_for_plain(md)
        self.assertIn("【测试标题】", plain)
        self.assertIn("加粗", plain)
        self.assertNotIn("**加粗**", plain)
        self.assertIn("snake_case_name", plain)
        self.assertIn("主页 (https://example.com)", plain)
        self.assertIn("[图片: 样图]", plain)
        self.assertIn("列A · 列B", plain)
        self.assertIn("值1 · 值2", plain)
        self.assertNotIn("| --- |", plain)
        self.assertIn("x = **keep_in_code**", plain)

    def test_match_option_answer_supports_formats_and_hard_rejects_unsafe_replies(self):
        options = [
            {"label": "SQLite（推荐）"},
            {"label": "PostgreSQL"},
            {"label": "DuckDB"},
        ]
        # Standard ordinals: Arabic, fullwidth, circled, bracketed, Chinese, English.
        for reply, expected_idx in (
            ("1", 0), ("２", 1), ("③", 2), ("(1)", 0), ("（2）", 1),
            ("选1", 0), ("第二", 1), ("third", 2), ("#3", 2), ("option 2", 1),
        ):
            with self.subTest(reply=reply):
                m = match_option_answer(reply, options)
                self.assertEqual(m.kind, "option")
                self.assertEqual(m.indices, (expected_idx,))

        # Multi-select vs single-select conflict.
        multi = match_option_answer("1, 3", options, multiple=True)
        self.assertEqual((multi.kind, multi.indices), ("option", (0, 2)))
        multi_zh = match_option_answer("①和③", options, multiple=True)
        self.assertEqual((multi_zh.kind, multi_zh.indices), ("option", (0, 2)))
        single_bad = match_option_answer("1, 2", options, multiple=False)
        self.assertEqual((single_bad.kind, single_bad.reason), ("ambiguous", "multiple_in_single"))

        # Exact & unique substring label match.
        self.assertEqual(match_option_answer("SQLite", options).indices, (0,))
        self.assertEqual(match_option_answer("postgres", options).indices, (1,))
        amb = match_option_answer("sql", [{"label": "SQLite"}, {"label": "MySQL"}])
        self.assertEqual((amb.kind, amb.reason), ("ambiguous", "multiple_label_matches"))

        # Hard rejections: negation, question, all wildcard, out of range.
        for bad, reason in (
            ("不要 SQLite", "negation"),
            ("别选 1", "negation"),
            ("no SQLite", "negation"),
            ("1?", "question"),
            ("选1吗", "question"),
            ("全部", "all_wildcard"),
            ("all", "all_wildcard"),
            ("9", "out_of_range"),
            ("0", "out_of_range"),
        ):
            with self.subTest(bad=bad):
                m = match_option_answer(bad, options)
                self.assertEqual((m.kind, m.reason), ("rejected", reason))

        # Conditional reply keeps full text instead of collapsing.
        cond = match_option_answer("1，但不要改线上配置", options)
        self.assertEqual((cond.kind, cond.reason, cond.note), ("free_text", "conditional", "1，但不要改线上配置"))

        # Bare yes / no.
        self.assertEqual(match_option_answer("同意", options).kind, "yes")
        self.assertEqual(match_option_answer("拒绝", options).kind, "no")


class ChannelRegistryTest(unittest.TestCase):
    def test_register_priority_yield_and_push_dedup(self):
        reg = ChannelRegistry()
        feishu = _StubChannel("feishu", capabilities=FEISHU_OFFICIAL_CAPABILITIES)
        personal = _StubChannel("feishup", state="connected")
        wechat = _StubChannel("wechat", state="disconnected")

        reg.register(feishu, priority=100)
        reg.register(personal, priority=200)
        reg.register(wechat, priority=50)
        self.assertEqual([c.channel_id for c in reg.list_channels()], ["feishup", "feishu", "wechat"])
        self.assertEqual(reg.capabilities_of("feishu"), FEISHU_OFFICIAL_CAPABILITIES)

        # Yield rule: feishu yields to feishup for owner /agent when feishup is connected, unless @bot.
        reg.set_yield("feishu", "feishup", predicate=lambda ev: ev.text.startswith("/agent"))
        ev_agent = _owner_event("/agent 查下日志", channel="feishu", event_id="ev-a")
        self.assertEqual(reg.yields("feishu", ev_agent), "feishup")

        # Explicit @bot never yields.
        ev_at = _owner_event("/agent 查下日志", channel="feishu", event_id="ev-b", bot_mentioned=True)
        self.assertEqual(reg.yields("feishu", ev_at), "")

        # When winner disconnects, official channel automatically stops yielding.
        personal.stop()
        self.assertEqual(reg.yields("feishu", ev_agent), "")

        # 3-minute cross-channel push dedup.
        with mock.patch("covey.app.channels.registry.time.monotonic", side_effect=[100.0, 150.0, 200.0, 290.0, 290.0]):
            self.assertTrue(reg.claim_push("digest:2026-12-08", "feishu"))
            self.assertTrue(reg.pushed_lately("digest:2026-12-08"))
            self.assertFalse(reg.claim_push("digest:2026-12-08", "wechat"))
            self.assertFalse(reg.pushed_lately("digest:2026-12-08"))
            self.assertTrue(reg.claim_push("digest:2026-12-08", "wechat"))

        # Preferred notify channel skips disconnected ones and falls back to ready channel.
        picked = reg.preferred_notify_channel(("wechat", "feishup", "feishu"))
        self.assertIsNotNone(picked)
        self.assertEqual(picked.channel_id, "feishu")

        started = reg.start_all(lambda _e: None)
        self.assertEqual(set(started), {"feishu", "feishup", "wechat"})
        reg.stop_all()
        self.assertTrue(feishu.stopped and personal.stopped and wechat.stopped)


class FeishuOfficialChannelTest(unittest.TestCase):
    def test_protocol_conformance_lifecycle_and_explicit_tri_state_send(self):
        messenger = Messenger(log=lambda _m: None)
        ch = FeishuOfficialChannel(messenger, profile="bot-p")
        self.assertIsInstance(ch, ChannelAdapter)
        self.assertIsInstance(ch, RichCardAdapter)
        self.assertIsInstance(ch, ReactionAdapter)
        self.assertIsInstance(ch, PinAdapter)
        self.assertEqual(ch.status().state, "stopped")

        ch.start(lambda _e: None)
        self.assertTrue(ch.status().ready)

        target = ChannelTarget(channel="feishu", chat_id="oc_1", reply_to_message_id="edit-om_root-1796458598020")
        # Validation failures return NOT_SENT without calling messenger.
        self.assertEqual(ch.send(target, "", OutboundMessage(text="hi")).outcome, SEND_NOT_SENT)
        self.assertEqual(ch.send(ChannelTarget(channel="feishu"), "ref-1", OutboundMessage(text="hi")).outcome, SEND_NOT_SENT)

        # Successful markdown reply unwraps edit-om_ and returns SENT with message_id.
        def fake_send_message(profile, chat_id, text, key, *, reply_to_message_id="", voice, card=None, on_sent=None, on_card=None):
            self.assertEqual(reply_to_message_id, "om_root")
            if on_sent:
                on_sent("om_sent_1")
            return True

        with mock.patch.object(messenger, "send_message", side_effect=fake_send_message):
            res = ch.send(target, "ref-ok", OutboundMessage(text="hello", format="markdown"))
        self.assertEqual((res.outcome, res.message_id), (SEND_SENT, "om_sent_1"))

        # Retryable NOT_SENT failure is explicitly surfaced without leaking thread-local state.
        def fake_rate_limited(*args, **kwargs):
            transport.set_failure(transport.Failure("rate_limited", retryable=True, ambiguous=False, code="99991400"))
            messenger._set_outcome(transport.NOT_SENT)
            return False

        with mock.patch.object(messenger, "send_message", side_effect=fake_rate_limited):
            res = ch.send(target, "ref-rl", OutboundMessage(text="hello", format="markdown"))
        self.assertEqual((res.outcome, res.retryable, res.error_code), (SEND_NOT_SENT, True, "99991400"))

        # Timeout / ambiguous failure returns UNCERTAIN and retryable=False.
        def fake_timeout(*args, **kwargs):
            transport.set_failure(transport.Failure("network_timeout", retryable=True, ambiguous=True))
            messenger._set_outcome(transport.UNCERTAIN)
            return False

        with mock.patch.object(messenger, "send_message", side_effect=fake_timeout):
            res = ch.send(target, "ref-to", OutboundMessage(text="hello", format="markdown"))
        self.assertEqual((res.outcome, res.retryable), (SEND_UNCERTAIN, False))

        # Top-level plain message delegates to send_text.
        with mock.patch.object(messenger, "send_text", return_value="om_plain_1") as mock_text:
            res = ch.send(ChannelTarget(channel="feishu", chat_id="oc_1"), "ref-txt", OutboundMessage(text="plain", format="plain"))
        self.assertEqual((res.outcome, res.message_id), (SEND_SENT, "om_plain_1"))
        mock_text.assert_called_once()

        # Trait delegation checks.
        with mock.patch.object(messenger, "react", return_value="r1") as m_react, \
                mock.patch.object(messenger, "pin", return_value=True) as m_pin, \
                mock.patch.object(messenger, "recall", return_value=True) as m_recall:
            self.assertEqual(ch.react("om_1", "DONE"), "r1")
            self.assertTrue(ch.pin("om_1"))
            self.assertTrue(ch.recall("om_1"))
            m_react.assert_called_once()
            m_pin.assert_called_once()
            m_recall.assert_called_once()

        ch.stop()
        self.assertEqual(ch.status().state, "stopped")


class PlainPresenterTest(unittest.TestCase):
    def test_render_helpers_cover_answers_questions_relays_and_owner_send(self):
        segs = render_answer_segments(
            "## 结论\n**已完成**",
            capabilities=PLAIN_TEXT_CAPABILITIES,
            artifacts=("/data/report.md",),
        )
        self.assertEqual(len(segs), 1)
        self.assertIn("【结论】", segs[0])
        self.assertIn("/data/report.md", segs[0])

        q_plain = render_question_prompt(
            {"question": "选哪个库？", "options": [{"label": "A（推荐）", "description": "快"}, {"label": "B"}]},
            index=1,
            total=3,
        )
        self.assertIn("[题 1/3] 选哪个库？", q_plain)
        self.assertIn("1. A（推荐） — 快", q_plain)
        self.assertIn("回复序号选择", q_plain)

        q_risk = render_question_prompt(
            {"question": "是否立即部署到线上服务？", "kind": "deploy", "options": [{"label": "同意"}, {"label": "拒绝"}]},
            index=1,
            total=1,
            approval_code="A12",
        )
        self.assertIn("【高危确认 · 部署】", q_risk)
        self.assertIn("同意 A12", q_risk)

        relay_done = render_relay_text("T12", state="DONE", summary="全部测试通过")
        self.assertIn("【T12 做完】", relay_done)

        relay_stop = render_relay_text(
            "T12",
            state="STOPPED",
            summary="超时中断",
            checkpoint={"phase": "运行测试", "completed": ["建环境", "改代码"], "next_step": "重跑单测"},
            job_id="8772",
        )
        self.assertIn("停在：运行测试", relay_stop)
        self.assertIn("下一步：重跑单测", relay_stop)
        self.assertIn("重试 T12", relay_stop)
        self.assertIn("停重试 #8772", relay_stop)

        draft = render_owner_send_draft("S3", recipient="张三", text="今天下午三点同步", why="确认进度")
        self.assertIn("发送 #S3", draft)
        self.assertIn("取消 #S3", draft)
        self.assertIn("#8772", render_queue_notice("8772"))

    def test_deliver_segments_idempotent_refs_backoff_and_stop_loss(self):
        target = ChannelTarget(channel="wechat", chat_id="ch_web_owner", raw_peer_id="owner@im.example")
        presenter = PlainPresenter(retry_delays=(1.0, 2.0, 4.0))

        # Retryable NOT_SENT retries with the EXACT SAME ref, then succeeds.
        ch1 = _StubChannel("wechat", results=[
            SendResult(outcome=SEND_NOT_SENT, retryable=True, error_code="rate_limited"),
            SendResult(outcome=SEND_SENT, message_id="m_1"),
            SendResult(outcome=SEND_SENT, message_id="m_2"),
        ])
        with mock.patch("covey.app.channels.plain_presenter.time.sleep") as mock_sleep:
            report = presenter.deliver_segments(ch1, target, delivery_key="dk-1", segments=["第一段", "第二段"])
        self.assertEqual((report.outcome, report.sent_count, report.total_count), (SEND_SENT, 2, 2))
        self.assertEqual([r for _, r, _ in ch1.sent], ["dk-1#0", "dk-1#0", "dk-1#1"])
        mock_sleep.assert_called_once_with(1.0)

        # Non-retryable NOT_SENT (e.g. 24h reply_window_expired) stops immediately with zero retries.
        ch2 = _StubChannel("wechat", results=[
            SendResult(outcome=SEND_NOT_SENT, retryable=False, error_code="reply_window_expired"),
        ])
        with mock.patch("covey.app.channels.plain_presenter.time.sleep") as mock_sleep:
            report = presenter.deliver_segments(ch2, target, delivery_key="dk-2", segments=["第一段", "第二段"])
        self.assertEqual((report.outcome, report.sent_count), (SEND_NOT_SENT, 0))
        self.assertEqual(len(ch2.sent), 1)
        mock_sleep.assert_not_called()

        # UNCERTAIN stops immediately with zero retries; partial delivery reports UNCERTAIN overall.
        ch3 = _StubChannel("wechat", results=[
            SendResult(outcome=SEND_SENT, message_id="m_1"),
            SendResult(outcome=SEND_NOT_SENT, retryable=False, error_code="reply_window_expired"),
        ])
        report = presenter.deliver_segments(ch3, target, delivery_key="dk-3", segments=["第一段", "第二段"])
        self.assertEqual((report.outcome, report.sent_count), (SEND_UNCERTAIN, 1))


class TextInteractionRouterTest(unittest.TestCase):
    def test_one_time_owner_approval_token_lifecycle(self):
        router = TextInteractionRouter(approval_ttl_seconds=600.0)
        ev = _owner_event("同意 A12", message_id="m_wechat__12345678__m1")
        with self.assertRaises(PermissionError):
            router.issue_owner_token(_owner_event("hi", is_owner=False))

        with mock.patch("covey.app.channels.text_router.time.monotonic", side_effect=[100.0, 120.0, 125.0, 130.0]):
            tok = router.issue_owner_token(ev)
            self.assertTrue(tok.startswith("oa_"))
            self.assertEqual(len(tok), 27)
            # Wrong actor / channel / message_id fails without consuming.
            self.assertFalse(router.consume_owner_token(tok, channel="feishu", actor_id=ev.actor_id, message_id=ev.message_id))
            # Exact match succeeds once, second reuse fails.
            self.assertTrue(router.consume_owner_token(tok, channel=ev.channel, actor_id=ev.actor_id, message_id=ev.message_id))
            self.assertFalse(router.consume_owner_token(tok, channel=ev.channel, actor_id=ev.actor_id, message_id=ev.message_id))

        # Expired token fails after 10 minutes.
        with mock.patch("covey.app.channels.text_router.time.monotonic", side_effect=[100.0, 701.0]):
            tok2 = router.issue_owner_token(ev)
            self.assertFalse(router.consume_owner_token(tok2, channel=ev.channel, actor_id=ev.actor_id, message_id=ev.message_id))

    def test_high_risk_approval_never_grants_on_free_text(self):
        router = TextInteractionRouter()
        router.register_pending_question(
            "wechat",
            "ch_web_owner",
            question_token="qtok1234",
            question={"question": "确认部署到现网并重启服务？", "kind": "deploy", "options": [{"label": "同意"}, {"label": "拒绝"}]},
            topic_id="t1",
            topic_label="T12",
            approval_code="A12",
        )
        # Free text or bare "同意" must never grant an approval token.
        for loose in ("看着办吧", "同意", "1 同意，但别重启服务"):
            dec = router.route(_owner_event(loose))
            self.assertEqual(dec.action, "answer_clarify", loose)
            self.assertEqual(dec.owner_action_token, "", loose)

        # Explicit "同意 A12" grants a single-use oa_ token bound to this inbound event.
        ev_ok = _owner_event("同意 A12", message_id="m_wechat__12345678__approve1")
        dec_ok = router.route(ev_ok)
        self.assertEqual(dec_ok.action, "approve_high_risk")
        self.assertTrue(dec_ok.owner_action_token.startswith("oa_"))
        self.assertEqual((dec_ok.answer_by.party, dec_ok.answer_by.channel), (PARTY_OWNER, MESSAGE))
        self.assertTrue(router.consume_owner_token(
            dec_ok.owner_action_token, channel=ev_ok.channel, actor_id=ev_ok.actor_id, message_id=ev_ok.message_id
        ))

        # Explicit "1 同意" also works; "拒绝" rejects cleanly.
        self.assertEqual(router.route(_owner_event("1 同意", message_id="m_wechat__12345678__approve2")).action, "approve_high_risk")
        self.assertEqual(router.route(_owner_event("拒绝", message_id="m_wechat__12345678__rej1")).action, "reject_high_risk")

    def test_ordinary_question_and_10_minute_late_answer_guard(self):
        router = TextInteractionRouter(late_answer_window_seconds=600.0)
        router.register_pending_question(
            "wechat",
            "ch_web_owner",
            question_token="qtok99",
            question={"question": "选哪种存储？", "options": [{"label": "SQLite（推荐）"}, {"label": "JSON"}]},
            topic_id="t2",
        )
        # Question/negation asks for clarification rather than guessing.
        self.assertEqual(router.route(_owner_event("不要 SQLite")).action, "answer_clarify")
        self.assertEqual(router.route(_owner_event("1?")).action, "answer_clarify")

        # Valid numbered reply builds AnswerBy(party=owner, channel=message) and form fields.
        dec = router.route(_owner_event("1", message_id="m_wechat__12345678__ans1"))
        self.assertEqual(dec.action, "answer_question")
        self.assertEqual(dict(dec.answer_fields), {"option_0": "0"})
        self.assertEqual((dec.answer_by.party, dec.answer_by.channel, dec.answer_by.message_id),
                         (PARTY_OWNER, MESSAGE, "m_wechat__12345678__ans1"))

        # Conditional reply preserves full text as free text.
        dec_cond = router.route(_owner_event("1，但只用于本地缓存"))
        self.assertEqual(dec_cond.action, "answer_free_text")
        self.assertEqual(dict(dec_cond.answer_fields), {"answer_0": "1，但只用于本地缓存"})

        # Close question and test 10-minute late-answer guard.
        with mock.patch("covey.app.channels.text_router.time.monotonic", side_effect=[1000.0, 1120.0, 1130.0, 1650.0]):
            router.mark_question_closed("wechat", "ch_web_owner", "qtok99")
            # Short reply within 10 minutes is swallowed as late_answer.
            late = router.route(_owner_event("1"))
            self.assertEqual(late.action, "late_answer")
            self.assertIn("已处理完", late.reply_text)
            # Free sentence within 10 minutes is NOT swallowed.
            free = router.route(_owner_event("帮我查一下昨晚的构建日志为什么超时了"))
            self.assertEqual(free.action, "butler")
            # After 10 minutes, short reply is no longer swallowed.
            after = router.route(_owner_event("1"))
            self.assertEqual(after.action, "butler")

    def test_command_topic_addressing_and_priority_routing(self):
        router = TextInteractionRouter()
        # Non-owner blocked.
        self.assertEqual(router.route(_owner_event("你好", is_owner=False)).action, "ignored")

        # /stop preempts even a pending prompt.
        router.register_pending_question("wechat", "ch_web_owner", question_token="q1", question={"question": "q"})
        self.assertEqual(router.route(_owner_event("/stop")).action, "stop")
        self.assertEqual(router.route(_owner_event("/stop T12")).topic_label, "T12")
        router.mark_question_closed("wechat", "ch_web_owner", "q1")

        # Recovery & owner-send commands.
        self.assertEqual((router.route(_owner_event("重试 T12")).action, router.route(_owner_event("重试 T12")).topic_label), ("retry", "T12"))
        self.assertEqual(router.route(_owner_event("看原因 T12")).action, "show_reason")
        self.assertEqual(router.route(_owner_event("停重试 #8772")).job_id, "8772")
        confirm = router.route(_owner_event("发送 #S3", message_id="m_wechat__12345678__send3"))
        self.assertEqual((confirm.action, confirm.draft_id), ("owner_send_confirm", "S3"))
        self.assertTrue(confirm.owner_action_token.startswith("oa_"))
        self.assertEqual(router.route(_owner_event("取消 #S3")).action, "owner_send_cancel")

        # Topic addressing: /t, Txx:, quoted [Txx].
        t1 = router.route(_owner_event("/t T12 补一条测试"))
        self.assertEqual((t1.action, t1.topic_label, t1.text), ("topic_message", "T12", "补一条测试"))
        t2 = router.route(_owner_event("T12：顺便把文档也改了"))
        self.assertEqual((t2.action, t2.topic_label, t2.text), ("topic_message", "T12", "顺便把文档也改了"))
        t3 = router.route(_owner_event("继续这个方向", quoted_text="[T12] 已完成第一步"))
        self.assertEqual((t3.action, t3.topic_label, t3.text), ("topic_message", "T12", "继续这个方向"))

        # /agent direct answer and default butler fallback.
        ag = router.route(_owner_event("/agent 今天北京天气"))
        self.assertEqual((ag.action, ag.text), ("agent_command", "今天北京天气"))
        self.assertEqual(router.route(_owner_event("帮我看看今天的进展")).action, "butler")


if __name__ == "__main__":
    unittest.main()
