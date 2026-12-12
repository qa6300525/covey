"""Tests for unified card delivery exit, Feishu error code enum, shared over-page file fallback, and structured
write-only ``handoff`` persistence in ``jobs/<key>.json``."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context
from support.records import write_topic
from covey.app import artifacts
from covey.app.butler import butler_asks, butler_handoff, butler_projects, butler_topics
from covey.app.clicks import task_card
from covey.app.project import project_talk
from covey.app.turns import runner_spawn
from covey.core import butler, card_limits, projects, turn_source
from covey.core.attachments import ATTACHMENTS_HEADER, ListedAttachment
from covey.core.jobs import BridgeReplyJob, job_key, job_path, read_job_record, record_bridge_job_state, upsert_job_record
from covey.feishu.messenger import CardWriteOp, Messenger, Voice, deliver_card, not_updated_text
from covey.feishu.transport import NOT_SENT, SENT, CardErrorCode, CardWriteError, Failure, card_error_code, classify, set_failure

VOICE = Voice("test", "COVEY_TEST")


class CardErrorCodeAndDeliverCardTest(unittest.TestCase):
    def tearDown(self):
        set_failure(None)

    def test_error_code_enum_and_not_updated_messages(self):
        expected = {
            "230031": CardErrorCode.CARD_EXPIRED,
            "230009": CardErrorCode.RECALL_EXPIRED,
            "300317": CardErrorCode.SEQUENCE_CONFLICT,
            "300305": CardErrorCode.NODES_OVER,
            "200860": CardErrorCode.SIZE_OVER,
            "300315": CardErrorCode.DUPLICATE_ID,
            "230011": CardErrorCode.MESSAGE_RECALLED,
            "230020": CardErrorCode.PATCH_TOO_FREQUENT,
            "230429": CardErrorCode.CARD_TOO_FREQUENT,
            "99991400": CardErrorCode.RATE_LIMITED,
            "2200": CardErrorCode.INTERNAL_ERROR,
        }
        for raw, enum_val in expected.items():
            self.assertIs(card_error_code(raw), enum_val)
            self.assertIs(card_error_code(Failure(category="api_error", code=raw)), enum_val)
        self.assertIsNone(card_error_code("999999"))
        self.assertIsNone(card_error_code(""))

        expired_err = CardWriteError("卡片已过 14 天", code="230031")
        self.assertIs(expired_err.error_code, CardErrorCode.CARD_EXPIRED)

        msg_expired = not_updated_text("任务卡", Failure(category="api_error", code="230031"), NOT_SENT)
        self.assertIn("14 天", msg_expired)
        self.assertIn("网页工作台", msg_expired)

        msg_conflict = not_updated_text("任务卡", Failure(category="api_error", code="300317"), NOT_SENT)
        self.assertIn("序号冲突", msg_conflict)
        self.assertIn("稍后再点一次", msg_conflict)

        msg_recall = not_updated_text("菜单卡", Failure(category="api_error", code="230009"), NOT_SENT)
        self.assertIn("撤回时限", msg_recall)

    def test_deliver_card_routes_all_ops_and_classifies_failures(self):
        messenger = Messenger(lambda _: None)

        with mock.patch.object(messenger, "create_card", return_value={"data": {"card_id": "card_1"}}):
            res = deliver_card(messenger, CardWriteOp.CREATE, None, card={"schema": "2.0"})
            self.assertTrue(res.ok)
            self.assertTrue(bool(res))
            self.assertEqual((res.card_id, res.outcome), ("card_1", SENT))

        with mock.patch.object(messenger, "send_card", return_value=("om_1", False)):
            res = deliver_card(messenger, CardWriteOp.SEND, None, chat_id="oc_1", card_id="card_1", key="k1", voice=VOICE)
            self.assertTrue(res.ok)
            self.assertEqual((res.message_id, res.invalid_card), ("om_1", False))

        with mock.patch.object(messenger, "send_card_to_user", return_value=("om_2", "oc_dm")):
            res = deliver_card(messenger, CardWriteOp.SEND_TO_USER, None, open_id="ou_1", card_id="card_1", key="k2")
            self.assertTrue(res.ok)
            self.assertEqual((res.message_id, res.chat_id), ("om_2", "oc_dm"))

        with mock.patch.object(messenger, "create_and_send_card", return_value=("card_2", "om_3")):
            res = deliver_card(messenger, CardWriteOp.CREATE_AND_SEND, None, chat_id="oc_1",
                               card={"schema": "2.0"}, key="k3", voice=VOICE)
            self.assertTrue(res.ok)
            self.assertEqual((res.card_id, res.message_id), ("card_2", "om_3"))

        def fail_put(*args, **kwargs):
            set_failure(Failure(category="api_error", code="230031", detail="expired"))
            messenger._set_outcome(NOT_SENT)
            return None

        with mock.patch.object(messenger, "put_card", side_effect=fail_put):
            res = deliver_card(messenger, CardWriteOp.PUT, None, card_id="card_1", card={"schema": "2.0"},
                               sequence=2, key="k4")
            self.assertFalse(res.ok)
            self.assertFalse(bool(res))
            self.assertTrue(res.is_expired)
            self.assertEqual((res.code, res.raw_code, res.outcome), (CardErrorCode.CARD_EXPIRED, "230031", NOT_SENT))
            err = res.error()
            self.assertIs(err.error_code, CardErrorCode.CARD_EXPIRED)
            self.assertIn("网页工作台", str(err))

        def fail_write(*args, **kwargs):
            set_failure(Failure(category="api_error", code="300317", detail="sequence conflict"))
            messenger._set_outcome(NOT_SENT)
            return None

        with mock.patch.object(messenger, "write_card", side_effect=fail_write):
            res = deliver_card(messenger, CardWriteOp.WRITE, None, method="POST", card_id="card_1",
                               part="elements", body={}, sequence=3, key="k5")
            self.assertFalse(res.ok)
            self.assertTrue(res.is_sequence_conflict)
            self.assertIs(res.error().error_code, CardErrorCode.SEQUENCE_CONFLICT)

        def fail_patch(*args, **kwargs):
            set_failure(Failure(category="rate_limited", code="230429", detail="rate limit"))
            messenger._set_outcome(NOT_SENT)
            return False

        with mock.patch.object(messenger, "patch_card", side_effect=fail_patch):
            res = deliver_card(messenger, CardWriteOp.PATCH, None, message_id="om_3", card={"schema": "2.0"})
            self.assertFalse(res.ok)
            self.assertTrue(res.is_rate_limited)

        def fail_recall(*args, **kwargs):
            set_failure(Failure(category="api_error", code="230009", detail="cannot recall"))
            messenger._set_outcome(NOT_SENT)
            return False

        with mock.patch.object(messenger, "recall", side_effect=fail_recall):
            res = deliver_card(messenger, CardWriteOp.RECALL, None, message_id="om_old")
            self.assertFalse(res.ok)
            self.assertTrue(res.is_recall_expired)
            self.assertEqual(res.raw_code, "230009")

    def test_write_live_retries_once_on_sequence_conflict(self):
        messenger = Messenger(lambda _: None)
        calls = []

        def fake_write(profile, method, card_id, part, body, *, sequence, key, timeout=15):
            calls.append(sequence)
            if len(calls) == 1:
                set_failure(Failure(category="api_error", code="300317", detail="sequence conflict"))
                messenger._set_outcome(NOT_SENT)
                return None
            return {"code": 0}

        progress = task_card.StreamingReply(card_id="card_live", message_id="om_1", sequence=3)
        with mock.patch.object(messenger, "write_card", side_effect=fake_write):
            res = task_card.write_live(
                messenger, None, progress, "POST", "elements", {"elements": "[]"},
                key=lambda s: f"k-{s}", log=lambda _: None, urgent=True,
            )
        self.assertEqual(res, {"code": 0})
        self.assertEqual(len(calls), 2)
        self.assertGreater(calls[1], calls[0])

    def test_artifact_card_expired_detected_by_error_code_not_chinese_text(self):
        err = CardWriteError("custom text without code brackets", code="230031")
        self.assertIs(err.error_code, CardErrorCode.CARD_EXPIRED)
        other = CardWriteError("其他错误（230031）", code="300305")
        self.assertIs(other.error_code, CardErrorCode.NODES_OVER)
        self.assertIsNot(other.error_code, CardErrorCode.CARD_EXPIRED)

    def test_card_error_code_str_and_rate_limit_classification(self):
        # Python 3.12+ (str, Enum) compat: str() and f-string interpolation must return the raw Feishu code.
        for code in CardErrorCode:
            self.assertEqual(str(code), code.value)
            self.assertEqual(f"{code}", code.value)

        # All Feishu rate-limit codes (230020, 230429, 99991400) classify as retryable rate_limited.
        for raw_code in ("230020", "230429", "99991400"):
            failure = classify({"code": int(raw_code), "msg": "frequency limit"})
            self.assertEqual(failure.category, "rate_limited", raw_code)
            self.assertTrue(failure.retryable, raw_code)
            self.assertFalse(failure.ambiguous, raw_code)
            self.assertEqual(failure.code, raw_code)

        # Feishu 2200 generic internal/gateway error may have landed: classify as retryable & ambiguous network error.
        internal = classify({"code": 2200, "msg": "Something went wrong. Please contact technical support"})
        self.assertEqual((internal.category, internal.retryable, internal.ambiguous, internal.code),
                         ("network", True, True, "2200"))


class OverPageFallbackAndLimitsTest(unittest.TestCase):
    def test_over_page_fallback_under_over_and_failed_upload(self):
        pages_5 = tuple(f"p{i}" for i in range(card_limits.MAX_PAGES))
        unchanged = artifacts.over_page_fallback(pages_5, "简短结论")
        self.assertFalse(unchanged.exceeded)
        self.assertFalse(unchanged.file_sent)

        pages_7 = tuple(f"p{i}" for i in range(card_limits.MAX_PAGES + 2))
        pointer_only = artifacts.over_page_fallback(pages_7, "第一段结论\n\n后面有很多详情", pointer=artifacts.FULL_IN_FILE)
        self.assertTrue(pointer_only.exceeded)
        self.assertFalse(pointer_only.file_sent)
        self.assertEqual(pointer_only.pointer, artifacts.FULL_IN_FILE)
        self.assertIn(artifacts.FULL_IN_FILE, pointer_only.body)

        fake_ok = SimpleNamespace(send_result_file=mock.Mock(return_value=True))
        sent = artifacts.over_page_fallback(
            pages_7, "第一段结论\n\n后面有很多详情", send_file=True,
            artifacts=fake_ok, ctx=SimpleNamespace(), job=SimpleNamespace(),
        )
        self.assertTrue(sent.exceeded)
        self.assertTrue(sent.file_sent)
        self.assertEqual(sent.pointer, artifacts.FILE_SENT_ABOVE)
        self.assertIn(artifacts.FILE_SENT_ABOVE, sent.body)
        fake_ok.send_result_file.assert_called_once()

        fake_fail = SimpleNamespace(send_result_file=mock.Mock(return_value=False))
        failed = artifacts.over_page_fallback(
            pages_7, "第一段结论\n\n后面有很多详情", send_file=True,
            artifacts=fake_fail, ctx=SimpleNamespace(), job=SimpleNamespace(),
        )
        self.assertTrue(failed.exceeded)
        self.assertFalse(failed.file_sent)
        self.assertEqual(failed.pointer, artifacts.FILE_SEND_FAILED)
        self.assertIn(artifacts.FILE_SEND_FAILED, failed.body)

    def test_consolidated_card_limits_constants_are_shared(self):
        from covey.cards import directory, pages, proxy_panel, question_cards, relay_card, review, rich_body, trace_view
        from covey.core import saved_results, trace, ui_samples

        self.assertEqual(pages.MAX_PAGES, card_limits.MAX_PAGES)
        self.assertEqual(pages.MARGIN, card_limits.PAGE_MARGIN)
        self.assertEqual(pages.MIN_ROOM, card_limits.PAGE_MIN_ROOM)
        self.assertEqual(review.ANSWER_CARD_BYTES, card_limits.ANSWER_CARD_BYTES)
        self.assertEqual(review.SENT_BYTES, card_limits.TARGET_BYTES)
        self.assertEqual(review.STREAM_PROGRESS_STATUS_MAX_CHARS, card_limits.STREAM_PROGRESS_STATUS_MAX_CHARS)
        self.assertEqual(relay_card.CARD_TEXT_BYTES, card_limits.RELAY_TEXT_BYTES)
        self.assertEqual(directory.PAGE_SIZE, card_limits.DIRECTORY_PAGE_SIZE)
        self.assertEqual(question_cards.PAGE_SIZE, card_limits.QUESTION_PAGE_SIZE)
        self.assertEqual(proxy_panel.PAGE_NODES, card_limits.PROXY_PAGE_NODES)
        self.assertEqual(proxy_panel.RESULT_NODES, card_limits.PROXY_RESULT_NODES)
        self.assertEqual(proxy_panel.PAGE_FLOOR, card_limits.PROXY_PAGE_FLOOR)
        self.assertEqual(rich_body.NODE_SHARE, card_limits.RICH_NODE_SHARE)
        self.assertEqual(trace_view.OLD_SNAPSHOT_BYTES, card_limits.OLD_SNAPSHOT_BYTES)
        self.assertEqual(trace_view.TRACE_ELEMENTS, card_limits.TRACE_ELEMENTS)
        self.assertEqual(trace_view.WRAPPER_NODES, card_limits.WRAPPER_NODES)
        self.assertEqual(trace_view.TRACE_COST, card_limits.TRACE_COST)
        self.assertEqual(trace_view.WRAPPER_COST, card_limits.WRAPPER_COST)
        self.assertEqual(saved_results.FILE_BYTES, card_limits.RESULT_FILE_BYTES)
        self.assertEqual(trace.TRACE_BYTES, card_limits.TRACE_BYTES)
        self.assertEqual(ui_samples.FILE_BYTES, card_limits.UI_SAMPLE_FILE_BYTES)
        self.assertEqual(ui_samples.SAMPLE_BYTES, card_limits.UI_SAMPLE_BYTES)
        self.assertEqual(task_card.MIN_BODY_COST, card_limits.MIN_BODY_COST)
        self.assertEqual(task_card.PANEL_FLOOR, card_limits.PANEL_FLOOR)
        self.assertEqual(task_card.PANEL_NODES_FLOOR, card_limits.PANEL_NODES_FLOOR)


class StructuredHandoffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_handoff_parses_quote_forward_attachments_and_message_ref_rules(self):
        media = self.state / "incoming_media"
        media.mkdir()
        img = media / "om_src1-1.png"
        img.write_bytes(b"\x89PNG fake")
        att = ListedAttachment("image", "shot.png", str(img))
        now = 1793800123.0
        full_quote = (
            "按这条修\n"
            "[图片: /tmp/leak/secret.png]\n\n"
            "回复上下文：\n"
            "- parent_id: `om_parent_99`\n"
            "被回复消息：发送者 用户，类型 `text`\n"
            "线上报错了\n"
            "[被回复图片: /tmp/leak/other.png]\n"
        )
        owner = butler_handoff.Asked(
            said=(("按这条修", now),),
            full=(full_quote,),
            attachments=(att,),
            message_id="edit-om_src1-1793800100",
            ids=("om_src1",),
            parts=(butler_handoff.Said(id="om_src1", words="按这条修", at=now, full=full_quote, attachments=(att,)),),
        )
        built = butler_handoff.build_handoff(
            "start", by="butler", task_text="修复问题\n[图片: /tmp/leak/t.png]", owner=owner, items=[att],
            meta={
                "request_id": "req-1", "from_job_key": "om_src1#1", "project_id": "proj-1",
                "approval": "SECRET-TOKEN-NEVER-LEAK", "api_key": "sk-secret",
            },
        )
        self.assertEqual(built["v"], 1)
        self.assertEqual(built["kind"], "start")
        self.assertEqual(built["by"], "butler")
        self.assertEqual(built["source_message_id"], "om_src1")
        self.assertNotIn("origin_id", built)
        self.assertEqual(built["origin_text"], "按这条修")
        self.assertNotIn("/tmp/leak", built["task_text"])
        self.assertEqual(built["quoted"]["message_id"], "om_parent_99")
        self.assertIn("线上报错了", built["quoted"]["text"])
        self.assertNotIn("/tmp/leak", built["quoted"]["text"])
        self.assertEqual(len(built["attachments"]), 1)
        self.assertEqual(built["attachments"][0]["kind"], "image")
        self.assertEqual(built["attachments"][0]["path"], str(img.resolve()))
        self.assertEqual(built["attachments"][0]["at"], now)
        self.assertEqual(len(built["attachments"][0]["id"]), 16)
        self.assertNotIn("approval", built)
        self.assertNotIn("api_key", built)

        # Synthetic IDs must NEVER go into source_message_id; merged forward is extracted cleanly.
        fwd_full = "合并转发消息，共 4 条记录。\n1. [10:00] 张三: 检查报错\n[图片: /tmp/leak/f.png]"
        fwd_owner = butler_handoff.Asked(
            said=(("[合并转发 4 条]", now),),
            full=(fwd_full,),
            message_id="web-abc123",
            parts=(butler_handoff.Said(id="om_fwd_msg", words="[合并转发 4 条]", at=now, full=fwd_full),),
        )
        built_fwd = butler_handoff.build_handoff("next", by="butler", task_text="排查转发里的报错", owner=fwd_owner)
        self.assertNotIn("source_message_id", built_fwd)
        self.assertEqual(built_fwd["origin_id"], "web-abc123")
        self.assertEqual(built_fwd["forwarded_from"]["count"], 4)
        self.assertEqual(built_fwd["forwarded_from"]["message_id"], "om_fwd_msg")
        self.assertNotIn("/tmp/leak", built_fwd["forwarded_from"]["summary"])

        # Replacement-suffixed om_ ID is rejected from source_message_id.
        built_repl = butler_handoff.build_handoff(
            "talk", by="owner", task_text="继续", origin_text="继续",
            meta={"source_message_id": "om_abc-replacement-1700000000000"},
        )
        self.assertNotIn("source_message_id", built_repl)
        self.assertEqual(built_repl["origin_id"], "om_abc-replacement-1700000000000")

    def test_job_record_persists_and_preserves_handoff_without_changing_run_dir_dump(self):
        ctx = make_context(self.root, self.state, topic_id="topic-1")
        job = BridgeReplyJob(
            job_id=7, user_text="测试原话", chat_id="oc_1", message_id="main-tok1",
            timeout=60, topic_id=ctx.topic_id, workdir=ctx.workdir,
            history_path=ctx.history_path, session_path=ctx.session_path, sessions_dir=ctx.sessions_dir,
        )
        job.handoff = butler_handoff.build_handoff(
            "start", by="butler", task_text="处理任务", origin_text="测试原话",
            meta={"request_id": "r1", "source_message_id": "om_owner_1"},
        )
        # run_dir handoff dump stays cross-release clean (handoff is in _SKIP_FIELDS).
        dumped = runner_spawn.dump_job(job)
        self.assertNotIn("handoff", dumped["fields"])
        self.assertNotIn("handoff", dumped["extras"])

        # Bridge records queued job with handoff -> persisted to jobs/<key>.json.
        record_bridge_job_state(state_dir=self.state, backend="claude", job=job, status="queued")
        saved = read_job_record(job_path(self.state, job_key("main-tok1", 7)))
        self.assertEqual(saved["handoff"]["kind"], "start")
        self.assertEqual(saved["handoff"]["source_message_id"], "om_owner_1")
        self.assertEqual(saved["handoff"]["origin_text"], "测试原话")

        # Subsequent runner status update without job.handoff preserves existing handoff via merge_job_record.
        reloaded = runner_spawn.load_job(dumped)
        self.assertEqual(reloaded.handoff, {})
        record_bridge_job_state(state_dir=self.state, backend="claude", job=reloaded, status="running")
        after = read_job_record(job_path(self.state, job_key("main-tok1", 7)))
        self.assertEqual(after["status"], "running")
        self.assertEqual(after["handoff"]["source_message_id"], "om_owner_1")

    def test_next_turn_and_requeue_propagate_handoff_and_project_talk_writes_handoff(self):
        handoff = butler_handoff.build_handoff(
            "talk", by="owner", task_text="请补充测试", origin_text="请补充测试",
            meta={"project_id": "p1", "source_message_id": "om_card_1"},
        )
        again = butler_topics.next_turn(
            text="请补充测试", prompt="请补充测试", title="专项A",
            source=turn_source.make(turn_source.OWNER, asserted_by=turn_source.PARTY_OWNER),
            address="lead:p1", handoff=handoff,
        )
        self.assertEqual(again["handoff"], handoff)

        # Verify project_talk.deliver_text passes handoff into enqueue_chat_job.
        chat = "oc_chat"
        pid, lead_tid = "proj-talk-1", "lead-topic-proj-talk-1"
        record = {"id": pid, "name": "测试专项", "chat_id": chat, "lead_topic_id": lead_tid, "state": projects.ACTIVE}
        captured = {}

        def fake_enqueue(lead_ctx, text, chat_id, mid, **kwargs):
            captured.update(text=text, mid=mid, kwargs=kwargs)
            return SimpleNamespace(job_id=99, message_id=mid)

        lead_ctx = make_context(self.root, self.state, topic_id=lead_tid)
        lead_ctx.history_path.parent.mkdir(parents=True, exist_ok=True)
        fake_app = SimpleNamespace(
            runtime=SimpleNamespace(log=lambda _: None, jobs=SimpleNamespace(settling=lambda _: False)),
            submission=SimpleNamespace(precheck=lambda *a, **k: "", enqueue_chat_job=fake_enqueue),
            steering=SimpleNamespace(steer_stage=lambda job: "running"),
        )
        env = SimpleNamespace(
            runtime=SimpleNamespace(log=lambda _: None), messenger=Messenger(lambda _: None), voice=VOICE,
            topics=SimpleNamespace(apps={"claude": fake_app}),
        )
        talk = project_talk.ProjectTalk(env)
        ctx = SimpleNamespace(state_dir=self.state, profile=None)
        with (
            mock.patch.object(butler_projects, "lead_target", return_value=(fake_app, lead_ctx)),
            mock.patch.object(butler_topics, "live_turn", return_value=None),
            mock.patch.object(project_talk, "repaint_card", return_value=True),
        ):
            talk.deliver_text(ctx, chat, record, "om_talk_card", "帮我核对账单", on_retry=lambda *a: None)
        self.assertIn("handoff", captured["kwargs"])
        hf = captured["kwargs"]["handoff"]
        self.assertEqual((hf["kind"], hf["by"], hf["project_id"], hf["source_message_id"]),
                         ("talk", "owner", pid, "om_talk_card"))
        self.assertEqual(hf["origin_text"], "帮我核对账单")

    def test_butler_asks_hand_on_passes_structured_handoff(self):
        chat = "oc_chat"
        topic = "topic-ask-1"
        media = self.state / "topics" / topic / "incoming_media"
        media.mkdir(parents=True)
        doc = media / "om_ask1-1.txt"
        doc.write_text("hello")
        write_topic(self.state, topic_id=topic, chat_id=chat, harness_id="claude", topic_number=12)
        key = "om_ask1#1"
        upsert_job_record(
            self.state, key, job_id=1, message_id="om_ask1", chat_id=chat, topic_id=topic,
            status="done", verified_reply_authorized=True,
            user_text="帮我开一个专项",
            prompt_text=f"帮我开一个专项\n\n{ATTACHMENTS_HEADER}\n- 文件 1（note.txt）: `{doc}`",
        )
        rec = read_job_record(job_path(self.state, key))
        butler_tid = butler.butler_topic_id(chat)
        target_ctx = make_context(self.root, self.state, topic_id=butler_tid)
        target_ctx.history_path.parent.mkdir(parents=True, exist_ok=True)
        enqueued = {}

        def fake_enqueue(tctx, text, cid, mid, **kwargs):
            enqueued.update(kwargs=kwargs)
            return SimpleNamespace(job_id=5, message_id=mid)

        fake_app = SimpleNamespace(
            harness=SimpleNamespace(context=target_ctx),
            submission=SimpleNamespace(precheck=lambda *a, **k: "", event_context=lambda base, ev: target_ctx,
                                       enqueue_chat_job=fake_enqueue),
        )
        runtime = SimpleNamespace(
            log=lambda _: None,
            owner_open_id="ou_owner",
            access=SimpleNamespace(is_owner=lambda uid: True, spaces=SimpleNamespace(personal_groups=())),
        )
        messenger = Messenger(lambda _: None)
        gateway = SimpleNamespace(
            runtime=runtime,
            messenger=messenger,
            voice=VOICE,
            topics=SimpleNamespace(apps={"claude": fake_app}, default="claude"),
            butler=SimpleNamespace(app_for=lambda *a: fake_app, keep_topic=lambda *a: "claude"),
        )
        ctx = make_context(self.root, self.state, topic_id=topic)
        with (
            mock.patch.object(butler_asks, "topic_ok", return_value=True),
            mock.patch.object(butler_asks, "direct", return_value=True),
            mock.patch.object(messenger, "send_text", return_value="om_bot_handover"),
        ):
            butler_asks.hand_on(gateway, SimpleNamespace(job_id=1), ctx, rec,
                                {"ask": "开一个专项跟进", "why": "多步任务", "background": ""})
        self.assertIn("handoff", enqueued["kwargs"])
        hf = enqueued["kwargs"]["handoff"]
        self.assertEqual((hf["kind"], hf["by"], hf["source_topic_id"], hf["source_message_id"]),
                         ("handover", "topic", topic, "om_ask1"))
        self.assertEqual(hf["task_text"], "开一个专项跟进")
        self.assertEqual(len(hf["attachments"]), 1)
        self.assertEqual(hf["attachments"][0]["path"], str(doc.resolve()))

    def test_handoff_record_exception_does_not_block_enqueue_or_leave_orphan_history(self):
        chat = "oc_chat"
        topic = "topic-hf-fail"
        ctx = make_context(self.root, self.state, topic_id=topic)
        ctx.history_path.parent.mkdir(parents=True, exist_ok=True)
        logs = []
        enqueued = {}

        def fake_enqueue(tctx, text, cid, mid, **kwargs):
            enqueued.update(mid=mid, kwargs=kwargs)
            return SimpleNamespace(job_id=12, message_id=mid)

        fake_app = SimpleNamespace(
            harness=SimpleNamespace(context=ctx),
            runtime=SimpleNamespace(jobs=SimpleNamespace(settling=lambda _: False)),
            submission=SimpleNamespace(precheck=lambda *a, **k: "", event_context=lambda base, ev: ctx, enqueue_chat_job=fake_enqueue),
        )
        env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(log=logs.append))
        request = SimpleNamespace(id="req-hf", job_key="k-butler", args={})
        record = {"title": "转交容错"}
        owner = butler_handoff.Asked(said=(("帮我看下", 100.0),), message_id="om_owner_hf")
        with (
            mock.patch.object(butler_topics, "handed", return_value=(owner, [])),
            mock.patch.object(butler_topics, "source_of", return_value=None),
            mock.patch.object(butler_handoff, "build_handoff", side_effect=RuntimeError("boom")),
        ):
            refused = butler_topics._enqueue(env, fake_app, request, record, chat, "处理任务", {"chat_id": chat}, "tok1", "T99")
        self.assertFalse(refused)
        self.assertEqual(enqueued["mid"], "main-tok1")
        self.assertNotIn("handoff", enqueued["kwargs"])
        self.assertTrue(any("handoff record skipped" in line for line in logs))


if __name__ == "__main__":
    unittest.main()
