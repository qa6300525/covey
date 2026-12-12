"""Why a turn did not succeed and what next (core/failure.py): the task card's body and buttons, the recovery card and
the web page's turn read one view (C4, 2026-11-18)."""
from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from covey.app.turns import auto_retry
from covey.cards.recovery import DIAGNOSE_KIND, SPLIT_KIND
from covey.core import failure

POLICY = {"kind": "refusal", "category": "frontier_llm", "scope": "subagent", "child_id": "toolu_1", "response_id": "",
          "source_model": "", "target_model": "", "evidence": "refusal_stop"}


def _buttons(elements):
    found = []

    def walk(value):
        if isinstance(value, dict):
            if value.get("tag") == "button":
                found.append(value)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(elements)
    return found


def _value(button):
    return button.get("value") or next((b.get("value") for b in button.get("behaviors") or () if b.get("value")), {})


def failed(**fields):
    return {"job_id": 7, "topic_id": "topic", "status": "failed", "execution_status": "failed", **fields}


class ViewTest(unittest.TestCase):
    def test_each_ending_has_a_plain_reason_and_its_next_steps(self):
        now = time.time()
        cases = {
            "rate_limited": (failed(failure_code="rate_limited", auto_retry_state="pending", auto_retry_at=now + 170,
                                    auto_retry_attempt=1, auto_retry_kind="rate_limited"),
                             "上游限流，和任务内容无关；约 3 分钟后", ["retry", "switch_model"]),
            "quota": (failed(failure_code="quota_exhausted"), "额度用完了", ["switch_model"]),
            "unfinished": (failed(failure_code="root_failed"), "这一轮没做完（主任务中途出错），已做的部分保留着；可以在新会话里接着做",
                           ["continue", "diagnose"]),
            "restart": ({"job_id": 7, "topic_id": "topic", "status": "interrupted", "interrupted_by": "restart"},
                        "Covey 重启时打断了这一轮，已做的保留着；可以接着做", ["continue"]),
            "restart_pending": ({"job_id": 7, "topic_id": "topic", "status": "interrupted", "interrupted_by": "restart",
                                 "auto_retry_state": "pending", "auto_retry_at": now + 60, "auto_retry_attempt": 1,
                                 "auto_retry_kind": "restarted"}, "Covey 重启时打断了这一轮，已做的保留着；约 1 分钟后", []),
            "error": (failed(failure_code="transport_error"), "和模型工具的连接断了，已做的保留着", ["continue", "diagnose"]),
            "timeout": (failed(failure_code="timeout"), "到了任务的时间上限", ["continue", "split"]),
            "policy": ({"job_id": 7, "topic_id": "topic", "status": "cancelled", "policy_stop": POLICY,
                        "failure_detail": "子代理「标注第 1 块」在读 chunk01.txt 第 1201–1600 行时被拦（frontier_llm）。"},
                       "子代理「标注第 1 块」在读 chunk01.txt 第 1201–1600 行时被拦（frontier_llm）；这一轮已停止",
                       ["split", "switch_model"]),
        }
        for name, (record, title, actions) in cases.items():
            with self.subTest(name):
                view = failure.failure_view(record, now=now)
                self.assertIn(title, view["title"])
                self.assertEqual(view["actions"], actions)
                self.assertNotIn("原生会话", view["title"])
        self.assertIn("toolu_1", failure.failure_view(cases["policy"][0])["detail"])  # Internal words go to the detail.
        self.assertIn("错误码 root_failed", failure.failure_view(cases["unfinished"][0])["detail"])

    def test_a_refusal_and_a_model_the_account_lost_say_so_and_a_vague_ending_shows_what_the_backend_said(self):
        """T872: a turn the model service's safety review refused, or on a model the account cannot use, says that and
        offers what can help; one that only did not finish keeps its title, its detail naming what the backend said."""
        view = failure.failure_view(failed(failure_code="policy_refusal",
                                           failure_detail="Codex 报：Invalid prompt（OpenAI 判定这次请求可能违反使用政策）"))
        self.assertIn("模型安全策略拒绝了本轮请求", view["title"])
        self.assertEqual(view["actions"], ["split", "switch_model"])
        self.assertIn("Invalid prompt", view["detail"])
        view = failure.failure_view(failed(failure_code="model_unavailable", failure_detail="Antigravity 不认 gemini-4-neon"))
        self.assertIn("当前账号里用不了", view["title"])
        self.assertEqual(view["actions"], ["switch_model"])
        self.assertIn("gemini-4-neon", view["detail"])
        view = failure.failure_view(failed(failure_code="root_failed", failure_detail="Codex 报的错误类型：badRequest"))
        self.assertIn("这一轮没做完（主任务中途出错）", view["title"])
        self.assertIn("错误码 root_failed；Codex 报的错误类型：badRequest", view["detail"])
        # A code whose own title says it keeps its detail as it was.
        view = failure.failure_view(failed(failure_code="rate_limited", failure_detail="whatever the route said"))
        self.assertNotIn("whatever", view["detail"])

    def test_what_the_harness_said_is_in_the_detail_whatever_the_error(self):
        """T872: the Harness's own words (failure_said) go to 技术详情 under its name, for any error, known or not."""
        for code, backend, name in (("root_failed", "codex", "Codex"), ("rate_limited", "agy", "Antigravity"),
                                    ("process_exit", "claude", "Claude Code"), ("transport_error", "maso", "后端")):
            with self.subTest(code=code):
                view = failure.failure_view(failed(failure_code=code, backend=backend, failure_said="contextWindowExceeded: too long"))
                self.assertIn(f"{name + ' ' if name != '后端' else name}原话：contextWindowExceeded: too long", view["detail"])
        self.assertNotIn("原话", failure.failure_view(failed(failure_code="root_failed"))["detail"])
        said = failure.said_of("bad: token=abc123SECRET key=AIzaSyABCDEF0123456789abcdef at /absolute/x/.codex/auth.json 192.0.2.7")
        for hidden in ("abc123SECRET", "AIzaSyABCDEF0123456789abcdef", "/absolute/x", "192.0.2.7"):
            self.assertNotIn(hidden, said)
        self.assertTrue(said.startswith("bad: token="))

    def test_an_old_record_is_read_from_its_status_line(self):
        view = failure.failure_view(failed(status_message="本轮执行未全部完成，原生会话不可续接"))
        self.assertEqual(view["title"], "这一轮没做完，已做的部分保留着；可以在新会话里接着做，或先看原因")
        self.assertEqual(failure.failure_view(failed(status_message="模型服务限流，本轮没有产出回复"))["actions"],
                         ["retry", "switch_model"])

    def test_no_view_for_a_turn_that_succeeded_runs_or_the_owner_stopped(self):
        for record in ({"status": "done"}, {"status": "running"}, {"status": "waiting_user"},
                       {"status": "cancelled", "cancel_requested_by": "ou_owner"}, {"status": "cancelled"},
                       failed(result_retry_policy="saved_delivery_only", verified_reply_authorized=True,
                              verified_reply_state="authorized", delivery_ok=True)):
            self.assertIsNone(failure.failure_view(record), record)

    def test_steps_the_record_does_not_allow_are_left_out(self):
        self.assertEqual(failure.failure_view(failed(failure_code="root_failed", topic_id=""))["actions"], [])
        # 检查并继续 would redeliver a result that did not go out, not run it again: no 继续, no 看原因.
        undelivered = failed(execution_status="done", delivery_ok=False, final_text="回答")
        self.assertEqual(failure.failure_view(undelivered)["actions"], ["continue"])
        self.assertIn("结果没能发出去", failure.failure_view(undelivered)["title"])
        # A policy stop whose retry on an older model is scheduled: nothing to click beside it.
        retried = {"job_id": 7, "topic_id": "topic", "status": "cancelled", "policy_stop": {**POLICY, "category": "cyber"},
                   "policy_retry_state": "pending", "policy_retry_model": "claude-opus-4-8"}
        view = failure.failure_view(retried)
        self.assertEqual((view["actions"], view["title"].endswith("将换 Opus 4.8 自动重试一次")), ([], True))

    def test_a_task_whose_runner_never_started_says_so_with_the_exception_in_the_detail(self):
        """T650 (A1): the recovery card said "任务进程启动失败（BlockingIOError: …）" in its first words; the web page and the board
        said only "这一轮没有成功"."""
        for status in ("failed", "interrupted"):
            with self.subTest(status):
                record = failed(status=status, runner_start_failed=True, status_message="task runner could not be started",
                                runner_start_error="BlockingIOError: Resource temporarily unavailable")
                view = failure.failure_view(record)
                self.assertEqual(view["title"], "任务进程没能启动，这一轮没有开始；可以接着做，或先看原因")
                self.assertEqual(view["actions"], ["continue", "diagnose"])
                self.assertIn("启动出错 BlockingIOError: Resource temporarily unavailable", view["detail"])
        self.assertIsNone(failure.failure_view(failed(runner_start_failed=True, cancel_requested_by="card")))

    def test_group_member_stop_is_distinguished_from_owner_manual_stop(self):
        self.assertTrue(failure.is_owner_cancel({"status": "cancelled", "cancel_requested_by": "card"}))
        self.assertTrue(failure.is_owner_cancel({"status": "cancelled", "cancel_requested_by": "web"}))
        self.assertTrue(failure.is_owner_cancel({"status": "cancelled", "cancel_requested_by": "owner"}))
        self.assertTrue(failure.is_owner_cancel({"status": "cancelled", "cancel_requested_by": "ou_owner"}))
        self.assertTrue(failure.is_owner_cancel({"status": "cancelled", "never_started": True}))
        self.assertFalse(failure.is_owner_cancel({"status": "cancelled", "cancel_requested_by": "member"}))
        self.assertFalse(failure.is_owner_cancel({"status": "cancelled", "cancel_requested_by": "lead"}))
        self.assertFalse(failure.is_owner_cancel({"status": "cancelled"}))

        member_rec = {"job_id": 9, "topic_id": "topic", "status": "cancelled",
                      "cancel_requested_by": "member", "cancel_requested_by_id": "ou_mem"}
        view = failure.failure_view(member_rec)
        self.assertIsNotNone(view)
        self.assertIn("群里有人停下了这一轮", view["title"])
        self.assertEqual(view["actions"], ["continue"])

        # A guard cancellation with an explicit failure_code keeps its error code instead of being masked.
        guard_rec = {"job_id": 10, "topic_id": "topic", "status": "cancelled",
                     "cancel_requested_by": "guard", "failure_code": "runaway_loop"}
        self.assertEqual(failure.failure_code(guard_rec), "runaway_loop")

    def test_each_button_is_named_as_the_card_names_it(self):
        self.assertEqual(failure.label(failed(failure_code="timeout"), failure.CONTINUE), "检查并继续")
        undelivered = failed(execution_status="done", delivery_ok=False, final_text="回答")
        self.assertEqual(failure.label(undelivered, failure.CONTINUE), "重新发送")
        self.assertEqual([failure.label(failed(), name) for name in (failure.RETRY, failure.DIAGNOSE, failure.SPLIT,
                                                                     failure.SWITCH_MODEL)],
                         ["现在重试", "看原因", "拆小再试", "换个模型"])

    def test_agy_authentication_error_gives_clear_web_relogin_guidance_without_incomplete_status(self):
        from covey.app.web import web_turns
        from covey.core.result import INCOMPLETE_STATUS, STATUS_MESSAGES

        self.assertIn("authentication_error", STATUS_MESSAGES)
        self.assertNotIn("原生会话不可续接", STATUS_MESSAGES["authentication_error"])
        self.assertNotEqual(STATUS_MESSAGES["authentication_error"], INCOMPLETE_STATUS)

        record = failed(
            backend="agy",
            harness_id="agy",
            failure_code="authentication_error",
            status_message=STATUS_MESSAGES["authentication_error"],
            failure_detail="Antigravity 还没有登录：在运行机器人的账号下执行一次 agy，选 Google OAuth 登录，再重试本轮。",
            failure_said="authentication failed or timed out",
        )
        view = failure.failure_view(record)
        head, rest = failure.split_title(view["title"])
        self.assertIn("Antigravity 登录已失效", head)
        self.assertIn("agy", rest)
        self.assertIn("重新登录", rest)
        self.assertNotIn("原生会话不可续接", view["detail"])
        self.assertIn("Antigravity 还没有登录", view["detail"])
        self.assertIn("authentication failed or timed out", view["detail"])

        web_fail = web_turns.failure_of(record)
        self.assertIsNotNone(web_fail)
        self.assertIn("Antigravity 登录已失效", web_fail["title"])
        self.assertIn("agy", web_fail["title"])
        self.assertIn("重新登录", web_fail["title"])
        self.assertNotIn("原生会话不可续接", web_fail["detail"])

    def test_the_follow_ups_say_what_the_owner_asked_for(self):
        record = failed(failure_code="timeout")
        view = failure.failure_view(record)
        shown, prompt = failure.follow_up(failure.DIAGNOSE, record, view)
        self.assertEqual(shown, "看原因：任务 #7 为什么停住了")
        self.assertIn("只读排查", prompt)
        self.assertIn("不要改文件", prompt)
        self.assertIn(view["title"], prompt)
        shown, prompt = failure.follow_up(failure.SPLIT, record, view)
        self.assertEqual(shown, "拆小再试：任务 #7")
        self.assertIn("拆成更小的几步", prompt)


class MidwayTest(unittest.TestCase):
    def test_a_turn_stopped_after_its_steps_says_how_many_are_kept_and_the_request_s_id(self):
        """2026-12-12: a lead's turn ran six steps before Antigravity refused its fifth model request; its card said only
        that the main task failed partway (and its reply, "while wrapping up"). It says how many steps stay done, and
        技术详情 has the failed request's 报错号 beside what Antigravity said."""
        record = failed(failure_code="root_failed", backend="agy", tool_step_count=6,
                        failure_said="INVALID_ARGUMENT (code 400): Request contains an invalid argument.",
                        failure_error_id="6105fd4f-a282-440a-954d-0e9139635948-3017")
        view = failure.failure_view(record)
        self.assertEqual(view["title"], "这一轮没做完（主任务中途出错），前面做的 6 步保留着；可以在新会话里接着做，或先看原因")
        self.assertTrue(view["detail"].endswith(
            "Antigravity 原话：INVALID_ARGUMENT (code 400): Request contains an invalid argument.；"
            "报错号 6105fd4f-a282-440a-954d-0e9139635948-3017"), view["detail"])
        self.assertEqual(failure.split_title(view["title"])[0], "这一轮没做完（主任务中途出错），前面做的 6 步保留着")
        # None run: as before.
        self.assertIn("已做的部分保留着", failure.failure_view(failed(failure_code="root_failed", tool_step_count=0))["title"])

    def test_root_failed_says_partway_as_its_card_and_how_to_go_on_without_inner_words(self):
        from covey.core.result import DETAILS, RECOVERY_DEFAULT, ExecutionOutcome
        self.assertEqual(DETAILS["root_failed"], "主任务中途出错了。")
        reply = ExecutionOutcome("failed", "root_failed").failure_reply()
        self.assertTrue(reply.startswith("本轮任务未全部完成。主任务中途出错了。"), reply)
        for inner in ("原生会话", "已验证公开回复", "可交付"):
            self.assertNotIn(inner, RECOVERY_DEFAULT)
        for plain in ("再发一条消息", "新会话", "最近的对话"):
            self.assertIn(plain, RECOVERY_DEFAULT)


class CardTest(unittest.TestCase):
    def test_a_failed_card_has_its_old_words_in_details_and_its_next_steps(self):
        record = failed(failure_code="root_failed", final_text="本轮任务未全部完成。主任务中途出错了。")
        text = json.dumps(auto_retry.failed_controls("topic", 7, record), ensure_ascii=False)
        self.assertIn("技术详情", text)
        self.assertIn("主任务中途出错了", text)
        self.assertIn(DIAGNOSE_KIND, text)
        self.assertIn("检查并继续", text)
        limited = json.dumps(auto_retry.failed_controls("topic", 7, failed(failure_code="rate_limited")), ensure_ascii=False)
        self.assertIn("现在重试", limited)
        self.assertNotIn(DIAGNOSE_KIND, limited)
        stopped = {"job_id": 7, "topic_id": "topic", "status": "cancelled", "policy_stop": POLICY, "final_text": "本轮已停止。"}
        text = json.dumps(auto_retry.failed_controls("topic", 7, stopped), ensure_ascii=False)
        self.assertIn(SPLIT_KIND, text)
        self.assertNotIn("技术详情", text)  # Its body says who was refused doing what itself.
        self.assertNotIn("检查并继续", text)

    def test_a_failure_a_retry_cannot_fix_offers_another_model_in_its_row(self):
        """换个模型 (2026-11-20): 额度用完 and the like put the 换配置 click in the row as 换个模型, with the topic's
        route; a record without one (no binding) gets no such button, as before."""
        from covey.cards.recovery import Recovery, SWITCH_LABEL, offers_switch, recovery_view
        from covey.cards.topic_actions import SWITCH_OPEN
        bound = failed(failure_code="quota_exhausted", harness_id="claude", binding_revision=3)
        controls = auto_retry.failed_controls("topic", 7, bound)
        switch, = [v for v in map(_value, _buttons(controls)) if v.get("kind") == SWITCH_OPEN]
        # GO_ON (T1056): once the switch is confirmed, the turn goes on (app/launch/harness_switch.py go_on).
        self.assertEqual(switch, {"kind": SWITCH_OPEN, "topic_id": "topic", "job_id": 7, "harness_id": "claude",
                                  "binding_revision": 3, "go_on": True})
        text = json.dumps(controls, ensure_ascii=False)
        self.assertIn(SWITCH_LABEL, text)
        self.assertIn("换个模型：打开换配置", text)
        self.assertNotIn(SWITCH_OPEN, json.dumps(auto_retry.failed_controls("topic", 7, failed(failure_code="quota_exhausted")),
                                                 ensure_ascii=False))
        # The recovery card puts it in the row and leaves out the 换配置 row under 执行过程 that would open the same card.
        row = auto_retry.result_actions("topic", 7, "", follow_ups=("switch_model",), route=("claude", 3))
        card = recovery_view({**bound, "status": "failed"}, "",
                             Recovery(word="stopped", headline="额度用完了", topic="T9", actions=(row,)))
        self.assertTrue(offers_switch([row]))
        self.assertEqual(json.dumps(card, ensure_ascii=False).count(SWITCH_OPEN), 1)
        plain = recovery_view({**bound, "status": "failed"}, "", Recovery(word="stopped", headline="x", topic="T9"))
        self.assertIn('"element_id": "switch_actions"', json.dumps(plain))

    def test_a_limit_offers_another_harness_through_the_switch_card_never_by_itself(self):
        """#36: a rate limit or a used-up quota adds 换个 Harness after 换个模型, the same 换配置 click with ``other``;
        only with another Harness enabled; a topic that had 敏感词脱敏 on (taken out, T947) is offered it like any."""
        import tempfile
        from covey.cards.recovery import OTHER_LABEL
        from covey.cards.topic_actions import SWITCH_OPEN
        from covey.core.state import write_json

        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            write_json(state / "topics" / "topic" / "topic.json", {"topic_id": "topic"})
            both = SimpleNamespace(apps={"claude": object(), "codex": object()})
            for code in ("quota_exhausted", "rate_limited"):
                bound = failed(failure_code=code, harness_id="claude", binding_revision=3)
                self.assertTrue(auto_retry.other_harness(state, bound, both), code)
                controls = auto_retry.failed_controls("topic", 7, bound, other=True)
                values = [v for v in map(_value, _buttons(controls)) if v.get("kind") == SWITCH_OPEN]
                self.assertEqual(values[-1], {"kind": SWITCH_OPEN, "topic_id": "topic", "job_id": 7, "harness_id": "claude",
                                              "binding_revision": 3, "go_on": True, "other": True})
                self.assertIn(OTHER_LABEL, json.dumps(controls, ensure_ascii=False))
                self.assertNotIn(OTHER_LABEL, json.dumps(auto_retry.failed_controls("topic", 7, bound), ensure_ascii=False))
            bound = failed(failure_code="quota_exhausted", harness_id="claude", binding_revision=3)
            self.assertFalse(auto_retry.other_harness(state, bound, SimpleNamespace(apps={"claude": object()})))
            self.assertFalse(auto_retry.other_harness(state, failed(failure_code="root_failed", harness_id="claude",
                                                                    binding_revision=3), both))
            self.assertFalse(auto_retry.other_harness(state, failed(failure_code="quota_exhausted"), both))  # No route.
            write_json(state / "topics" / "topic" / "topic.json", {"topic_id": "topic", "redaction": True})
            self.assertTrue(auto_retry.other_harness(state, bound, both))  # An older topic's ``redaction`` is not read.

    def test_the_body_of_a_failed_card_is_its_reason(self):
        from covey.app.turns.turn_delivery import TurnDelivery
        turn = SimpleNamespace(status="failed", verified_delivery=None, status_message="本轮执行未全部完成，原生会话不可续接",
                               outcome=SimpleNamespace(error_code="root_failed", policy_event=None), failure_detail="",
                               final_text="本轮任务未全部完成。主任务中途出错了。")
        job = SimpleNamespace(topic_id="topic", job_id=7, progress=object(), tool_trace=None)
        delivery = SimpleNamespace(job=job, turn=turn, retry=None)
        delivery.failure_fields = lambda: TurnDelivery.failure_fields(delivery)
        self.assertEqual(TurnDelivery.card_text(delivery, turn.final_text),
                         "**这一轮没做完（主任务中途出错），已做的部分保留着；可以在新会话里接着做，或先看原因**")
        # Stopped after steps of its own (2026-12-12: six, its fifth model request refused): how many are kept.
        job.tool_trace = SimpleNamespace(total=6)
        self.assertEqual(TurnDelivery.card_text(delivery, turn.final_text),
                         "**这一轮没做完（主任务中途出错），前面做的 6 步保留着；可以在新会话里接着做，或先看原因**")
        turn.outcome = SimpleNamespace(error_code="policy_refusal", policy_event=POLICY)
        self.assertEqual(TurnDelivery.card_text(delivery, "本轮已停止：……"), "本轮已停止：……")

    def test_a_turn_that_failed_after_its_reply_went_out_still_names_its_code(self):
        """Three turns of 12-09 to 12-11 ended failed after their verified reply was saved (a transport that closed as
        the turn ended) and their records said failed with no code; an unknown one is root_failed. Their cards still
        go by the saved reply (failure_code ""), and an owner's policy stop after a reply stays without one."""
        from covey.app.turns.turn_delivery import TurnDelivery
        turn = SimpleNamespace(status="failed", verified_delivery=object(), failure_detail="", failure_said="",
                               outcome=SimpleNamespace(error_code="transport_error", policy_event=None))
        delivery = SimpleNamespace(turn=turn)
        self.assertEqual(TurnDelivery.failure_fields(delivery)["failure_code"], "transport_error")
        turn.outcome = None
        self.assertEqual(TurnDelivery.failure_fields(delivery)["failure_code"], "root_failed")
        record = failed(failure_code="transport_error", result_retry_policy="saved_delivery_only",
                        verified_reply_authorized=True, verified_reply_state="authorized", delivery_ok=True)
        self.assertEqual(failure.failure_code(record), "")
        self.assertIsNone(failure.failure_view(record))
        turn.status, turn.outcome = "cancelled", SimpleNamespace(error_code="policy_refusal", policy_event=POLICY)
        self.assertEqual(TurnDelivery.failure_fields(delivery), {})

    def test_a_click_queues_the_follow_up_once_the_topic_is_idle(self):
        from covey.app.submission import Submission
        record = failed(failure_code="timeout")
        queued = []
        submission = SimpleNamespace(
            runtime=SimpleNamespace(jobs=SimpleNamespace(topic_jobs=lambda topic, chat: [])),
            harness=SimpleNamespace(topic_records=lambda ctx, chat: [record]),
            enqueue_chat_job=lambda ctx, content, chat, mid, **kw: queued.append((content, kw["prompt_content"]))
            or SimpleNamespace(job_id=8))
        submission.follow_up_job = lambda *args: Submission.follow_up_job(submission, *args)
        ctx = SimpleNamespace(topic_id="topic")
        self.assertEqual(Submission.queue_follow_up(submission, ctx, "chat", "ev1", 7, failure.SPLIT), "")
        self.assertEqual(queued[0][0], "拆小再试：任务 #7")
        self.assertEqual(Submission.follow_up_job(submission, ctx, "chat", "ev1b", 7, failure.SPLIT), ("", 8))  # Its task's number.
        del queued[1:]
        self.assertEqual(Submission.queue_follow_up(submission, ctx, "chat", "ev2", 7, failure.DIAGNOSE),
                         "这个任务现在没有这一步可做。")  # A timeout offers 拆小再试, not 看原因.
        submission.runtime.jobs.topic_jobs = lambda topic, chat: [object()]
        self.assertIn("还有运行或排队的任务", Submission.queue_follow_up(submission, ctx, "chat", "ev3", 7, failure.SPLIT))
        self.assertEqual(len(queued), 1)
        with mock.patch("covey.app.submission.after_ack", lambda run: run()):
            submission.queue_follow_up = lambda *args: "x"
            submission.messenger = mock.Mock()
            submission.voice = SimpleNamespace(key=lambda *parts: "-".join(parts))
            event = {"chat_id": "chat", "event_id": "ev4", "action_value": {"kind": SPLIT_KIND, "topic_id": "topic",
                                                                             "job_id": 7}}
            self.assertTrue(Submission.follow_up(submission, ctx, event))
            submission.messenger.reply.assert_called_once()

    def test_a_follow_up_is_queued_once_and_its_cards_row_says_what_was_started(self):
        """A17: 看原因 and 拆小再试 left the card as it was, and a click after the follow-up had run queued another round."""
        from covey.app.submission import Submission
        records = [failed(failure_code="timeout", card_id="card-7")]
        submission = SimpleNamespace(
            runtime=SimpleNamespace(jobs=SimpleNamespace(topic_jobs=lambda topic, chat: []), log=mock.Mock()),
            harness=SimpleNamespace(topic_records=lambda ctx, chat: list(records)),
            enqueue_chat_job=lambda ctx, content, chat, mid, **kw: records.append(
                {"job_id": 8, "topic_id": "topic", "user_text": content, "status": "done"}) or SimpleNamespace(job_id=8),
            cards=SimpleNamespace(update_record_elements=mock.Mock(return_value=True)),
            messenger=mock.Mock(), voice=SimpleNamespace(key=lambda *parts: "-".join(parts)))
        submission.follow_up_job = lambda *args: Submission.follow_up_job(submission, *args)
        submission.show_follow_up = lambda *args: Submission.show_follow_up(submission, *args)
        ctx = SimpleNamespace(topic_id="topic")
        event = {"chat_id": "chat", "event_id": "ev1", "action_value": {"kind": SPLIT_KIND, "topic_id": "topic", "job_id": 7}}
        with mock.patch("covey.app.submission.after_ack", lambda run: run()):
            self.assertTrue(Submission.follow_up(submission, ctx, event))
            submission.messenger.reply.assert_not_called()
            record, [line] = submission.cards.update_record_elements.call_args.args[1:]
            self.assertEqual((record["job_id"], line["element_id"]), (7, "result_actions"))  # The row of its buttons.
            self.assertRegex(line["content"], r"^<font color='grey'>↪ 已开始拆小再试 · 任务 #8 · \d\d:\d\d</font>$")
            self.assertTrue(Submission.follow_up(submission, ctx, {**event, "event_id": "ev2"}))  # #8 is over: clicked again.
        self.assertEqual(len(records), 2)  # Not queued again.
        self.assertIn("已经拆小再试过（任务 #8）", submission.messenger.reply.call_args.args[2])
        self.assertEqual(submission.cards.update_record_elements.call_count, 1)
        # Another follow-up of the same task is not the same one: 看原因 is not offered on a timeout either way.
        self.assertEqual(Submission.follow_up_job(submission, ctx, "chat", "ev3", 7, failure.DIAGNOSE),
                         ("这个任务现在没有这一步可做。", None))


if __name__ == "__main__":
    unittest.main()
