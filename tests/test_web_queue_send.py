"""网页端运行中排队式发送、单条撤回、待执行气泡与原地修改 (data contract v72 / v75)."""
from __future__ import annotations

import dataclasses
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.fake_backends import codex_context
from support.records import write_job, write_topic

from covey.app.clicks.task_controls import TaskControls
from covey.app.runtime import job_stage
from covey.app.turns import detached
from covey.core import projects, web_sync
from covey.core.attachments import ATTACHMENTS_HINT
from covey.core.history_storage import append_history, recent_history
from covey.core.jobs import BridgeReplyJob, job_path, read_job_record
from covey.core.state import read_json, write_json
from test_project_lead import CHAT, LEAD, PID
from test_web_sync import T0, TOPIC, WebCase, at


def make_live_job(job_id: int, message_id: str, *, topic_id: str = TOPIC, started: bool = False,
                  cancelled_before_start: bool = False, steer_target: int = 0,
                  user_text: str = "排队任务", prompt_text: str = "", history_path: Path | None = None,
                  history_snapshot: list | None = None, progress: object | None = None):
    return SimpleNamespace(
        job_id=job_id,
        message_id=message_id,
        topic_id=topic_id,
        chat_id=CHAT,
        user_text=user_text,
        prompt_text=prompt_text or user_text,
        history_path=history_path,
        history_snapshot=history_snapshot,
        progress=progress,
        execution_lock=threading.Lock(),
        execution_started=started,
        cancelled_before_start=cancelled_before_start,
        cancel_event=threading.Event(),
        answer_finalized=False,
        backend_control=object() if started else None,
        steer_target_job_id=steer_target,
    )


class WebQueueSendOpsTest(WebCase):
    def setUp(self):
        super().setUp()
        self.app.steering = SimpleNamespace(steer_stage=job_stage, deliver_steer=self.app.deliver)
        self.cancel_result = True
        self.cancel_calls = []

        def fake_cancel(ctx, action, chat, message, others=0, operator="", queued_only=False):
            self.cancel_calls.append((action, queued_only))
            if self.cancel_result:
                self.app.stopped.append(action)
            return self.cancel_result

        self.app.controls = SimpleNamespace(cancel_reply_job_from_card=fake_cancel)
        orig_enqueue = self.app.enqueue

        def enqueue_with_target(ctx, content, chat, message, **fields):
            job = orig_enqueue(ctx, content, chat, message, **fields)
            existing = self.jobs.get(ctx.topic_id, [])
            job.steer_target_job_id = existing[-1].job_id if existing else 0
            return job

        self.app.submission = SimpleNamespace(precheck=lambda *a, **k: "", event_context=self.app.event_context,
                                              enqueue_chat_job=enqueue_with_target)

    def test_say_delivery_queue_skips_steer_and_enqueues_behind_running_job(self):
        self.topic(status="running", lines=(("user", "先跑任务一"),))
        running = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [running]

        self.web.op("say", 1, "op-q1", TOPIC, text="下一轮再改文档", delivery="queue")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.app.steered, [])
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-q1", "下一轮再改文档")])
        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(self.web.acks[0]["message"], "已排到下一轮，将在 #4 结束后执行")

    def test_say_delivery_queue_on_idle_topic_starts_immediately(self):
        self.topic(status="done")
        self.web.op("say", 1, "op-q2", TOPIC, text="马上执行", delivery="queue")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.app.steered, [])
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-q2", "马上执行")])
        self.assertEqual((self.web.acks[0]["state"], self.web.acks[0]["message"]), ("done", "已开下一轮"))

    def test_say_default_delivery_still_steers_running_job(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [running]

        self.web.op("say", 1, "op-s1", TOPIC, text="这一轮顺便加日志")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.app.steered, [(4, "web-op-s1", "这一轮顺便加日志")])
        self.assertEqual(self.app.queued, [])

    def test_say_rejects_unknown_delivery(self):
        self.topic(status="done")
        self.web.op("say", 1, "op-bad", TOPIC, text="你好", delivery="instant")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.web.acks[0]["state"], "failed")
        self.assertIn("不支持", self.web.acks[0]["message"])

    def test_stop_with_job_id_withdraws_only_queued_job_without_stopping_running_job(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "web-op-q", started=False, steer_target=4)
        self.jobs[TOPIC] = [running, queued]

        self.web.op("stop", 1, "op-w1", TOPIC, job_id="5")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(self.web.acks[0]["message"], "已撤回排队的任务 #5")
        self.assertEqual(len(self.cancel_calls), 1)
        action, queued_only = self.cancel_calls[0]
        self.assertEqual((action["job_id"], action["message_id"], queued_only), ("5", "web-op-q", True))

    def test_stop_with_job_id_refuses_already_running_job(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [running]

        self.web.op("stop", 1, "op-w2", TOPIC, job_id="4")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.web.acks[0]["state"], "failed")
        self.assertIn("已经开始执行", self.web.acks[0]["message"])
        self.assertEqual(self.cancel_calls, [])

    def test_stop_with_job_id_is_idempotent_when_already_cancelled_before_start(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "web-op-q", started=False, cancelled_before_start=True, steer_target=4)
        self.jobs[TOPIC] = [running, queued]

        self.web.op("stop", 1, "op-w3", TOPIC, job_id="5")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual((self.web.acks[0]["state"], self.web.acks[0]["message"]), ("done", "排队任务 #5 已经撤回"))
        self.assertEqual(self.cancel_calls, [])

    def test_queue_edit_updates_unstarted_job_disk_history_and_refreshes_card(self):
        self.topic(status="running", lines=(("user", "先跑任务一"),))
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "原排队问题", {"message_id": "web-q5", "display_content": "旧展示"})
        write_job(self.state, "web-q5", topic_id=TOPIC, chat_id=CHAT, job_id=5, message_id="web-q5",
                  status="queued", user_text="原排队问题", prompt_text="原排队问题", steer_target_job_id=4, model="opus")
        refreshed = []
        self.app.cards = SimpleNamespace(refresh_queued_request=lambda ctx, job: refreshed.append((job.job_id, job.user_text)) or True)
        running = make_live_job(4, "om_run", started=True, user_text="先跑任务一")
        queued = BridgeReplyJob(
            job_id=5, user_text="原排队问题", prompt_text="原排队问题", chat_id=CHAT, message_id="web-q5",
            timeout=60, topic_id=TOPIC, steer_target_job_id=4,
            history_snapshot=[{"role": "user", "message_id": "web-q5", "content": "原排队问题", "display_content": "旧展示"}],
        )
        queued.progress = SimpleNamespace(card_id="card_q5")
        queued_file = detached.queued_path(self.state, "web-q5")
        write_json(queued_file, {"backend": "claude", "job": {"job_id": 5, "user_text": "原排队问题"}})
        later = make_live_job(6, "web-q6", started=False, steer_target=5, user_text="排在后面")
        self.jobs[TOPIC] = [running, queued, later]

        self.web.op("queue_edit", 1, "op-e1", TOPIC, job_id="5", text="修改后的 case009_a6c4733dad91")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual((self.web.acks[0]["state"], self.web.acks[0]["message"]), ("done", "已修改排队的任务 #5"))
        self.assertEqual(queued.user_text, "修改后的 case009_a6c4733dad91")
        self.assertEqual(queued.prompt_text, "修改后的 case009_a6c4733dad91")
        self.assertEqual(queued.history_snapshot[0]["content"], "修改后的 case009_a6c4733dad91")
        self.assertNotIn("display_content", queued.history_snapshot[0])
        self.assertEqual([j.job_id for j in self.jobs[TOPIC]], [4, 5, 6])

        record = read_job_record(job_path(self.state, "web-q5"))
        self.assertEqual(record["user_text"], "修改后的 case009_a6c4733dad91")
        self.assertEqual(record["prompt_text"], "修改后的 case009_a6c4733dad91")
        saved_queued = read_json(queued_file)
        self.assertEqual(saved_queued["job"]["fields"]["user_text"], "修改后的 case009_a6c4733dad91")
        rows = recent_history(hpath, 20)
        edited_row = next(r for r in rows if r.get("message_id") == "web-q5")
        self.assertEqual(edited_row["content"], "修改后的 case009_a6c4733dad91")
        self.assertNotIn("display_content", edited_row)
        self.assertEqual(refreshed, [(5, "修改后的 case009_a6c4733dad91")])

    def test_queue_edit_preserves_attachments_and_prestart_merged_supplement(self):
        self.topic(status="running", lines=(("user", "先跑任务一"),))
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        att_block = f"收到的附件（已下载到本地）：\n- 图片 1: `/fake/work/shot.png`\n{ATTACHMENTS_HINT}"
        orig_user = f"原说明\n\n{att_block}"
        orig_prompt = f"{orig_user}\n\n用户在任务开始前补充：\n请顺便看下日志"
        append_history(hpath, "user", orig_user, {"message_id": "web-qa"})
        write_job(self.state, "web-qa", topic_id=TOPIC, chat_id=CHAT, job_id=5, message_id="web-qa",
                  status="queued", user_text=orig_user, prompt_text=orig_prompt, steer_target_job_id=4, model="opus")
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "web-qa", started=False, steer_target=4, user_text=orig_user,
                               prompt_text=orig_prompt, history_path=hpath)
        self.jobs[TOPIC] = [running, queued]

        self.web.op("queue_edit", 1, "op-e2", TOPIC, job_id="5", text="改成新说明")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(queued.user_text, f"改成新说明\n\n{att_block}")
        self.assertEqual(queued.prompt_text, f"改成新说明\n\n{att_block}\n\n用户在任务开始前补充：\n请顺便看下日志")

        # Clearing user words while attachments remain is allowed and preserves the attachment block.
        self.web.op("queue_edit", 2, "op-e3", TOPIC, job_id="5", text="   ")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[1]["state"], "done")
        self.assertEqual(queued.user_text, att_block)
        self.assertEqual(queued.prompt_text, f"{att_block}\n\n用户在任务开始前补充：\n请顺便看下日志")

    def test_queue_edit_refuses_empty_started_cancelled_and_left_group(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True, user_text="在跑")
        queued = make_live_job(5, "web-q5", started=False, steer_target=4, user_text="普通文字")
        cancelled = make_live_job(6, "web-q6", started=False, cancelled_before_start=True, steer_target=5, user_text="已撤回")
        self.jobs[TOPIC] = [running, queued, cancelled]

        self.web.op("queue_edit", 1, "op-bad-empty", TOPIC, job_id="5", text="   ")
        self.web.op("queue_edit", 2, "op-bad-run", TOPIC, job_id="4", text="改运行中")
        self.web.op("queue_edit", 3, "op-bad-cancel", TOPIC, job_id="6", text="改已撤回")
        self.web.op("queue_edit", 4, "op-bad-id", TOPIC, job_id="0", text="非法编号")
        self.assertEqual(self.sync.inbox_once(), 4)

        acks = {a["op_id"]: a for a in self.web.acks}
        self.assertEqual(acks["op-bad-empty"]["state"], "failed")
        self.assertIn("不能为空", acks["op-bad-empty"]["message"])
        self.assertEqual(acks["op-bad-run"]["state"], "failed")
        self.assertIn("已经开始执行", acks["op-bad-run"]["message"])
        self.assertEqual(acks["op-bad-cancel"]["state"], "failed")
        self.assertIn("已撤回", acks["op-bad-cancel"]["message"])
        self.assertEqual(acks["op-bad-id"]["state"], "failed")
        self.assertIn("不合法", acks["op-bad-id"]["message"])
        self.assertNotIn("queue_edit", web_sync.LEFT_GROUP_OPS)

    def test_stop_with_target_job_id_stops_matching_job_and_refuses_finished_job(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "web-q5", started=False, steer_target=4)
        self.jobs[TOPIC] = [running, queued]

        with mock.patch("covey.app.runner_ipc.forward_card_action", return_value=False):
            self.web.op("stop", 1, "op-st-ok", TOPIC, target_job_id="4")
            self.assertEqual(self.sync.inbox_once(), 1)
            self.assertEqual(self.web.acks[0]["state"], "done")
            self.assertIn("#4", self.web.acks[0]["message"])
            self.assertEqual([a["job_id"] for a in self.app.stopped], ["4"])

            # Task #4 finished and task #5 started running; a delayed stop targeting #4 must not stop #5.
            self.app.stopped.clear()
            next_running = make_live_job(5, "web-q5", started=True)
            self.jobs[TOPIC] = [next_running]
            self.web.op("stop", 2, "op-st-late", TOPIC, target_job_id="4")
            self.assertEqual(self.sync.inbox_once(), 1)
            self.assertEqual(self.web.acks[1]["state"], "failed")
            self.assertIn("已经结束", self.web.acks[1]["message"])
            self.assertIn("#5", self.web.acks[1]["message"])
            self.assertEqual(self.app.stopped, [])

            # Topic already idle when delayed stop arrives.
            self.jobs[TOPIC] = []
            self.web.op("stop", 3, "op-st-idle", TOPIC, target_job_id="4")
            self.assertEqual(self.sync.inbox_once(), 1)
            self.assertEqual(self.web.acks[2]["state"], "failed")
            self.assertIn("已经结束", self.web.acks[2]["message"])

    def test_say_supplement_with_target_job_id_checks_running_target_and_keeps_compat(self):
        from covey.app.steer.steering import SteerRefused

        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [running]

        # Matching running target receives the supplement normally.
        self.web.op("say", 1, "op-sup-ok", TOPIC, text="补给当前轮", target_job_id="4")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(self.app.steered, [(4, "web-op-sup-ok", "补给当前轮")])

        # Target #4 already ended and #5 is now running: must refuse and never merge into #5.
        self.app.steered.clear()
        next_running = make_live_job(5, "om_run2", started=True)
        self.jobs[TOPIC] = [next_running]
        self.web.op("say", 2, "op-sup-next", TOPIC, text="迟到的补充", target_job_id="4")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[1]["state"], "failed")
        self.assertIn("已经结束", self.web.acks[1]["message"])
        self.assertIn("#5", self.web.acks[1]["message"])
        self.assertEqual(self.app.steered, [])
        self.assertEqual(self.app.queued, [])

        # Invalid target_job_id rejected; old clients omitting target_job_id still work.
        self.web.op("say", 3, "op-sup-bad", TOPIC, text="非法号", target_job_id="0")
        self.web.op("say", 4, "op-sup-legacy", TOPIC, text="旧版无目标号")
        self.assertEqual(self.sync.inbox_once(), 2)
        acks = {a["op_id"]: a for a in self.web.acks}
        self.assertEqual(acks["op-sup-bad"]["state"], "failed")
        self.assertIn("不合法", acks["op-sup-bad"]["message"])
        self.assertEqual(acks["op-sup-legacy"]["state"], "done")
        self.assertEqual(self.app.steered[-1], (5, "web-op-sup-legacy", "旧版无目标号"))

        # Target #4 ended and an open question appeared: must refuse rather than answering the question.
        self.jobs[TOPIC] = []
        self.question()
        self.web.op("say", 5, "op-sup-ask", TOPIC, text="迟到补充别答题", target_job_id="4")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertIn("已经结束", self.web.acks[-1]["message"])
        self.assertEqual(self.app.answers, [])
        self.assertEqual(self.app.queued, [])

        # Target paused waiting for answer: refuse supplement.
        paused = make_live_job(6, "om_pause", started=True)
        paused.backend_control = SimpleNamespace(pause_for_question="tok")
        self.jobs[TOPIC] = [paused]
        self.web.op("say", 6, "op-sup-pause", TOPIC, text="暂停时的补充", target_job_id="6")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertIn("暂停", self.web.acks[-1]["message"])

        # Target finishes right during deliver_steer (SteerRefused + ended): refuse instead of enqueueing.
        dying = make_live_job(7, "om_die", started=True)
        self.jobs[TOPIC] = [dying]

        def refuse_and_end(where, live, prompt, message, **kw):
            live.answer_finalized = True
            raise SteerRefused("ended")

        orig_deliver = self.app.steering.deliver_steer
        self.app.steering.deliver_steer = refuse_and_end
        try:
            self.web.op("say", 7, "op-sup-race", TOPIC, text="竞态补充", target_job_id="7")
            self.assertEqual(self.sync.inbox_once(), 1)
        finally:
            self.app.steering.deliver_steer = orig_deliver
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertIn("已经结束", self.web.acks[-1]["message"])
        self.assertEqual(self.app.queued, [])

    def test_say_delivery_queue_while_stopping_enqueues_with_reuse_images_without_error(self):
        self.topic(status="running", lines=(("user", "原问题"),))
        stopping_job = make_live_job(4, "om_stop", started=True)
        stopping_job.cancel_event.set()
        self.jobs[TOPIC] = [stopping_job]

        img_id = "0123456789abcdef0123456789abcdef"
        src = self.state / "topics" / TOPIC / "incoming_media" / "shot.png"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"\x89PNG\r\n\x1a\nfake-png")
        write_json(self.state / "web" / "images.json", {
            "files": {str(src): [src.stat().st_size, int(src.stat().st_mtime), img_id]},
        })

        # Stopping job has cancel_event set; delivery="queue" skips steer & target_job_id guard and enqueues next turn cleanly.
        self.web.op("say", 1, "op-stop-q1", TOPIC, text="停完马上按新要求重跑", delivery="queue",
                    target_job_id="4", reuse_images=[img_id])
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(self.app.steered, [])
        self.assertEqual(len(self.app.queued), 1)
        self.assertIn("停完马上按新要求重跑", self.app.queued[0][2])
        self.assertIn("web-reuse-", self.app.queued[0][2])

    def test_runner_ipc_steer_refuses_when_job_cancel_event_is_set(self):
        from covey.app import runner_ipc

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            ctx = dataclasses.replace(codex_context(Path(tmp), "app-server"), topic_id=TOPIC)
            job = BridgeReplyJob(
                job_id=9, user_text="原任务", chat_id=CHAT, message_id="om_run9",
                timeout=60, topic_id=TOPIC,
            )
            job.execution_started = True
            job.cancel_event.set()
            steered = []
            held = []
            job.backend_control = SimpleNamespace(steer=lambda text, eid: steered.append((text, eid)))
            app = SimpleNamespace(
                harness=SimpleNamespace(context=ctx),
                runtime=SimpleNamespace(jobs=SimpleNamespace(find=lambda jid: job if jid == 9 else None)),
                steering=SimpleNamespace(
                    steer_stage=job_stage,
                    hold_steer=lambda *a, **k: held.append(a),
                    note_latest_request=lambda *a, **k: None,
                ),
            )
            gateway = SimpleNamespace(runtime=SimpleNamespace(log=lambda _m: None))
            inbox = run_dir / runner_ipc.INBOX
            inbox.mkdir(parents=True, exist_ok=True)
            write_json(inbox / "001-req.json", {
                "id": "req-stop-race",
                "kind": "steer",
                "text": "迟到的补充",
                "event_id": "evt-1",
            })
            runner_ipc.take_inbox(gateway, app, job, ctx, run_dir)
            ack_data = read_json(run_dir / runner_ipc.ACKS / "req-stop-race.json")
            self.assertEqual(ack_data.get("ok"), False)
            self.assertEqual(ack_data.get("refused"), True)
            self.assertEqual(steered, [])
            self.assertEqual(held, [])


class TaskControlsQueuedOnlyTest(unittest.TestCase):
    def _controls(self, job):
        recorded = []
        closed = []
        left = []
        runtime = SimpleNamespace(
            jobs=SimpleNamespace(find=lambda jid, mid="": job if jid == job.job_id else None),
            log=lambda msg: None,
        )
        cards = SimpleNamespace(
            leave_streaming=lambda ctx, j: left.append(j.job_id),
            show_stopping=lambda ctx, j: False,
            render_stream_status=lambda *a, **k: "",
            update_job_streaming_reply=lambda *a, **k: False,
        )
        controls = TaskControls(
            SimpleNamespace(voice=SimpleNamespace(key=lambda *parts: ":".join(parts))),
            runtime=runtime,
            messenger=SimpleNamespace(reply=lambda *a, **k: None),
            cards=cards,
            questions=SimpleNamespace(),
            artifacts=SimpleNamespace(),
            models=SimpleNamespace(),
            steering=SimpleNamespace(close_task_controls=lambda *a, **k: None),
            record_job_state=lambda ctx, j, status, msg="": recorded.append((j.job_id, status, msg)),
        )
        controls.close_unstarted_job = lambda ctx, j, *a, **k: closed.append(j.job_id)
        return controls, recorded, closed, left

    def test_queued_only_cancels_unstarted_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = dataclasses.replace(codex_context(Path(tmp), "app-server"), topic_id=TOPIC)
            job = BridgeReplyJob(job_id=12, user_text="下一轮", chat_id=CHAT, message_id="web-q12",
                                 timeout=60, topic_id=TOPIC)
            controls, recorded, closed, left = self._controls(job)

            ok = controls.cancel_reply_job_from_card(
                ctx, {"job_id": "12", "message_id": "web-q12", "by": "web"}, CHAT, "web-stop1", queued_only=True
            )
            self.assertTrue(ok)
            self.assertTrue(job.cancelled_before_start)
            self.assertTrue(job.cancel_event.is_set())
            self.assertEqual(left, [12])
            self.assertEqual(closed, [12])
            self.assertEqual(recorded, [(12, "cancelled", "已取消排队，未执行")])

    def test_queued_only_refuses_started_job_without_setting_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = dataclasses.replace(codex_context(Path(tmp), "app-server"), topic_id=TOPIC)
            job = BridgeReplyJob(job_id=12, user_text="在跑", chat_id=CHAT, message_id="web-q12",
                                 timeout=60, topic_id=TOPIC)
            job.execution_started = True
            controls, recorded, closed, left = self._controls(job)

            ok = controls.cancel_reply_job_from_card(
                ctx, {"job_id": "12", "message_id": "web-q12", "by": "web"}, CHAT, "web-stop2", queued_only=True
            )
            self.assertFalse(ok)
            self.assertFalse(job.cancelled_before_start)
            self.assertFalse(job.cancel_event.is_set())
            self.assertEqual((recorded, closed, left), ([], [], []))


class WebQueueCollectAndPairingTest(WebCase):
    def setUp(self):
        super().setUp()
        self._pushed_turns = {}
        self._step = 0

    def _topic_and_turns(self):
        self._step += 10
        self.sync.push_once(T0 + self._step)
        topic = next(item["data"] for item in reversed(self.web.items("topic")) if item["key"] == TOPIC)
        last_seq = int(topic.get("last_seq") or 0)
        for item in self.web.items("turn"):
            if item["data"]["topic_key"] == TOPIC:
                self._pushed_turns[item["data"]["seq"]] = item["data"]
        for seq in list(self._pushed_turns):
            if seq > last_seq:
                del self._pushed_turns[seq]
        ordered = [self._pushed_turns[seq] for seq in sorted(self._pushed_turns)]
        return topic, ordered

    def test_queued_jobs_stay_out_of_running_turn_and_align_when_executed(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "排队测试"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        # Stage 1: Job 1 running, Job 2 & Job 3 queued behind Job 1
        append_history(hpath, "user", "任务一", {"message_id": "m1"})
        append_history(hpath, "user", "任务二（排队）", {"message_id": "web-q2"})
        append_history(hpath, "user", "任务三（排队）", {"message_id": "web-q3"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="running", user_text="任务一", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="queued", user_text="任务二（排队）", steer_target_job_id=1, model="opus")
        write_job(self.state, "k3", topic_id=TOPIC, chat_id=CHAT, job_id=3, message_id="web-q3",
                  status="queued", user_text="任务三（排队）", steer_target_job_id=2, model="opus")

        topic, turns = self._topic_and_turns()
        self.assertEqual([(q["job_id"], q["message_id"], q["text"]) for q in topic.get("queued_jobs", [])], [
            ("2", "web-q2", "任务二（排队）"),
            ("3", "web-q3", "任务三（排队）"),
        ])
        self.assertEqual([(t["seq"], t["role"], t["body"], t["status"]) for t in turns], [
            (1, "owner", "任务一", "done"),
            (2, "agent", "", "running"),
        ])

        # Stage 2: Job 2 is withdrawn before starting
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="cancelled", never_started=True, status_message="已取消排队，未执行",
                  user_text="任务二（排队）", steer_target_job_id=1, model="opus")
        topic, turns = self._topic_and_turns()
        self.assertEqual([q["job_id"] for q in topic.get("queued_jobs", [])], ["3"])
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "任务一"),
            (2, "agent", ""),
        ])

        # Stage 3: Job 1 finishes and Job 3 starts running
        append_history(hpath, "assistant", "任务一答复", {"job_id": 1})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="任务一", model="opus")
        write_job(self.state, "k3", topic_id=TOPIC, chat_id=CHAT, job_id=3, message_id="web-q3",
                  status="running", user_text="任务三（排队）", steer_target_job_id=2, model="opus")
        topic, turns = self._topic_and_turns()
        self.assertNotIn("queued_jobs", topic)
        self.assertEqual([(t["seq"], t["role"], t["body"], t["status"]) for t in turns], [
            (1, "owner", "任务一", "done"),
            (2, "agent", "任务一答复", "done"),
            (3, "owner", "任务三（排队）", "done"),
            (4, "agent", "", "running"),
        ])

        # Stage 4: Job 3 finishes
        append_history(hpath, "assistant", "任务三答复", {"job_id": 3})
        write_job(self.state, "k3", topic_id=TOPIC, chat_id=CHAT, job_id=3, message_id="web-q3",
                  status="done", user_text="任务三（排队）", steer_target_job_id=2, model="opus")
        topic, turns = self._topic_and_turns()
        self.assertNotIn("queued_jobs", topic)
        self.assertEqual([(t["seq"], t["role"], t["body"], t["status"]) for t in turns], [
            (1, "owner", "任务一", "done"),
            (2, "agent", "任务一答复", "done"),
            (3, "owner", "任务三（排队）", "done"),
            (4, "agent", "任务三答复", "done"),
        ])

    def test_supplement_stays_with_first_turn_while_queued_job_moves_after_it(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "补充与排队共存"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "任务一", {"message_id": "m1"})
        append_history(hpath, "user", "补一句给任务一", {"message_id": "web-s1"})
        append_history(hpath, "user", "任务二排队", {"message_id": "web-q2"})
        append_history(hpath, "assistant", "任务一答复", {"job_id": 1})
        append_history(hpath, "assistant", "任务二答复", {"job_id": 2})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="任务一", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="done", user_text="任务二排队", steer_target_job_id=1, model="opus")

        _, turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "任务一"),
            (2, "owner", "补一句给任务一"),
            (3, "agent", "任务一答复"),
            (4, "owner", "任务二排队"),
            (5, "agent", "任务二答复"),
        ])

    def test_lead_internal_wakeup_is_not_exposed_in_queued_jobs(self):
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "chat_id": CHAT, "title": "测试专项", "goal": "验证",
            "state": projects.ACTIVE, "lead_topic_id": LEAD, "members": [],
        })
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude", workspace_name="ws1")
        write_job(self.state, "kl1", topic_id=LEAD, chat_id=CHAT, job_id=1, message_id="m-lead",
                  status="running", user_text="整理进度", model="opus")
        write_job(self.state, "kl2", topic_id=LEAD, chat_id=CHAT, job_id=2, message_id="lead-wake-1",
                  status="queued", user_text="成员回执", model="opus")
        self.sync.push_once(T0 + 20)
        lead = next(item["data"] for item in reversed(self.web.items("topic")) if item["key"] == LEAD)
        self.assertNotIn("queued_jobs", lead)

    def test_queued_turn_with_supplement_keeps_stable_order_before_and_after_completion(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "排队轮再收补充"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "任务一", {"message_id": "m1"})
        append_history(hpath, "user", "任务二排队", {"message_id": "web-q2"})
        append_history(hpath, "assistant", "任务一答复", {"job_id": 1})
        append_history(hpath, "user", "给任务二的补充", {"message_id": "web-s2"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="任务一", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="running", user_text="任务二排队", steer_target_job_id=1, model="opus")

        _, running_turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in running_turns[:4]], [
            (1, "owner", "任务一"),
            (2, "agent", "任务一答复"),
            (3, "owner", "任务二排队"),
            (4, "owner", "给任务二的补充"),
        ])

        append_history(hpath, "assistant", "任务二答复", {"job_id": 2})
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="done", user_text="任务二排队", steer_target_job_id=1, model="opus")
        _, done_turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in done_turns], [
            (1, "owner", "任务一"),
            (2, "agent", "任务一答复"),
            (3, "owner", "任务二排队"),
            (4, "owner", "给任务二的补充"),
            (5, "agent", "任务二答复"),
        ])

    def test_over_twenty_queued_jobs_keeps_fifo_head_exposes_total_and_hides_all_from_turns(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "超长排队"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "主任务", {"message_id": "m1"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="running", user_text="主任务", model="opus")
        for idx in range(2, 25):
            mid = f"web-q{idx}"
            append_history(hpath, "user", f"排队第 {idx} 条", {"message_id": mid})
            write_job(self.state, f"k{idx}", topic_id=TOPIC, chat_id=CHAT, job_id=idx, message_id=mid,
                      status="queued", user_text=f"排队第 {idx} 条", steer_target_job_id=idx - 1, model="opus")

        topic, turns = self._topic_and_turns()
        self.assertEqual(len(topic.get("queued_jobs", [])), 20)
        self.assertEqual(topic["queued_jobs"][0]["job_id"], "2")
        self.assertEqual(topic["queued_jobs"][-1]["job_id"], "21")
        self.assertEqual(topic.get("queued_total"), 23)
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "主任务"),
            (2, "agent", ""),
        ])

    def test_lead_queued_job_stays_after_previous_reply_before_and_after_dispatch(self):
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "chat_id": CHAT, "title": "测试专项", "goal": "验证",
            "state": projects.ACTIVE, "lead_topic_id": LEAD, "members": [],
        })
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude", workspace_name="ws1")
        hpath = self.state / "topics" / LEAD / "history.jsonl"
        hpath.parent.mkdir(parents=True, exist_ok=True)
        hpath.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in (
            {"role": "user", "content": "第一句", "message_id": "lm1", "time": at(0)},
            {"role": "user", "content": "排队第二句", "message_id": "web-lq2", "time": at(5)},
            {"role": "assistant", "content": "第一句答复", "job_id": 1, "time": at(20)},
        )) + "\n", encoding="utf-8")
        write_job(self.state, "kl1", topic_id=LEAD, chat_id=CHAT, job_id=1, message_id="lm1",
                  status="done", user_text="第一句", model="opus", timings={"backend_started": T0}, updated_at=at(20))
        write_job(self.state, "kl2", topic_id=LEAD, chat_id=CHAT, job_id=2, message_id="web-lq2",
                  status="queued", user_text="排队第二句", steer_target_job_id=1, model="opus",
                  timings={"queued": T0 + 5}, updated_at=at(21))

        self.sync.push_once(T0 + 22)
        turns_before = sorted(
            [item["data"] for item in self.web.items("turn") if item["data"]["topic_key"] == LEAD],
            key=lambda item: item["seq"],
        )
        self.assertEqual([(t["role"], t["body"]) for t in turns_before[:3]], [
            ("owner", "第一句"),
            ("agent", "第一句答复"),
            ("owner", "排队第二句"),
        ])

        write_job(self.state, "kl2", topic_id=LEAD, chat_id=CHAT, job_id=2, message_id="web-lq2",
                  status="running", user_text="排队第二句", steer_target_job_id=1, model="opus",
                  timings={"queued": T0 + 5, "dispatched": T0 + 20}, updated_at=at(23))
        self.sync.push_once(T0 + 24)
        latest_by_seq = {}
        for item in self.web.items("turn"):
            if item["data"]["topic_key"] == LEAD:
                latest_by_seq[item["data"]["seq"]] = item["data"]
        turns_after = [latest_by_seq[seq] for seq in sorted(latest_by_seq)]
        self.assertEqual([(t["role"], t["body"]) for t in turns_after[:3]], [
            ("owner", "第一句"),
            ("agent", "第一句答复"),
            ("owner", "排队第二句"),
        ])

    def test_withdrawn_queued_job_does_not_attach_unstarted_words_to_previous_turn(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "撤回不误挂"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "主任务", {"message_id": "m1"})
        append_history(hpath, "user", "被撤回的排队消息", {"message_id": "web-q2"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="主任务", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="cancelled", never_started=True, status_message="已取消排队，未执行",
                  user_text="被撤回的排队消息", steer_target_job_id=1, model="opus")

        _, turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "主任务"),
        ])

    def test_queued_jobs_v75_supports_4000_chars_truncated_attachments_and_body_empty(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "长正文与附件队列"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        long_mid = "正" * 1500
        too_long = "长" * 4500
        with_att = f"请先核对这张图\n\n收到的附件（已下载到本地）：\n- 图片 1: `/fake/secret/shot.png`\n{ATTACHMENTS_HINT}"
        only_att = f"收到的附件（已下载到本地）：\n- 文件 1: `/fake/secret/report.pdf`\n{ATTACHMENTS_HINT}"
        append_history(hpath, "user", "主任务", {"message_id": "m1"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="running", user_text="主任务", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="queued", user_text=long_mid, steer_target_job_id=1, model="opus")
        write_job(self.state, "k3", topic_id=TOPIC, chat_id=CHAT, job_id=3, message_id="web-q3",
                  status="queued", user_text=too_long, steer_target_job_id=2, model="opus")
        write_job(self.state, "k4", topic_id=TOPIC, chat_id=CHAT, job_id=4, message_id="web-q4",
                  status="queued", user_text=with_att, steer_target_job_id=3, model="opus")
        write_job(self.state, "k5", topic_id=TOPIC, chat_id=CHAT, job_id=5, message_id="web-q5",
                  status="queued", user_text=only_att, steer_target_job_id=4, model="opus")

        topic, _ = self._topic_and_turns()
        q = {item["job_id"]: item for item in topic.get("queued_jobs", [])}
        self.assertEqual(len(q["2"]["text"]), 1500)
        self.assertNotIn("truncated", q["2"])

        self.assertEqual(len(q["3"]["text"]), 4000)
        self.assertTrue(q["3"].get("truncated"))

        self.assertEqual(q["4"]["text"], "请先核对这张图")
        self.assertEqual(q["4"].get("attachments"), ["附件：图片 1 张"])
        self.assertNotIn("body_empty", q["4"])
        self.assertNotIn("/fake/secret", json.dumps(q["4"], ensure_ascii=False))

        self.assertTrue(q["5"].get("body_empty"))
        self.assertEqual(q["5"].get("attachments"), ["附件：文件 1 个"])
        self.assertTrue(q["5"]["text"])
        self.assertNotIn("/fake/secret", json.dumps(q["5"], ensure_ascii=False))

    def test_say_and_steer_write_source_op_and_collect_exposes_it_on_web_turns(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=9,
                    origin={"title": "source_op 对账"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "飞书发起的首轮", {"message_id": "om_feishu_1"})
        append_history(hpath, "user", "网页补充一条", {"message_id": "web-op-steer-1", "source_op": "op-steer-1"})
        append_history(hpath, "user", "仅靠前缀的旧历史", {"message_id": "web-op-legacy-2"})
        append_history(hpath, "assistant", "首轮回复", {"job_id": 1})
        append_history(hpath, "assistant", "新轮次回复", {"job_id": 2})
        write_job(self.state, "om_feishu_1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="om_feishu_1",
                  status="done", user_text="飞书发起的首轮", model="opus")
        write_job(self.state, "web-op-q9", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-op-q9",
                  status="done", user_text="网页新轮次无历史行", source_op="op-q9", model="opus")

        # 验证 web_ops.say 在 steer 与入队时都会写入结构化 source_op
        running = make_live_job(1, "om_feishu_1", started=True)
        self.jobs[TOPIC] = [running]
        self.web.op("say", 1, "op-steer-live", TOPIC, text="实时补充一句")
        self.assertEqual(self.sync.inbox_once(), 1)
        rec_run = read_job_record(job_path(self.state, "om_feishu_1"))
        self.assertEqual(rec_run.get("last_source_op"), "op-steer-live")
        self.assertIn("op-steer-live", rec_run.get("source_ops") or [])

        # 验证新入队任务也会落盘 source_op 到 history.jsonl 和已有 job 记录
        orig_enqueue = self.app.submission.enqueue_chat_job

        def enqueue_and_persist(ctx, content, chat, message, **fields):
            job = orig_enqueue(ctx, content, chat, message, **fields)
            write_job(self.state, message, topic_id=ctx.topic_id, chat_id=chat, job_id=job.job_id,
                      message_id=message, status="queued", user_text=content, model="opus")
            return job

        self.app.submission = SimpleNamespace(precheck=lambda *a, **k: "", event_context=self.app.event_context,
                                              enqueue_chat_job=enqueue_and_persist)
        self.web.op("say", 2, "op-new-q", TOPIC, text="排到下一轮的新话", delivery="queue")
        self.assertEqual(self.sync.inbox_once(), 1)
        rec_new = read_job_record(job_path(self.state, "web-op-new-q"))
        self.assertEqual(rec_new.get("source_op"), "op-new-q")
        hist_rows = recent_history(hpath, 20)
        new_hist = next(r for r in hist_rows if r.get("message_id") == "web-op-new-q")
        self.assertEqual(new_hist.get("content"), "排到下一轮的新话")

        # 验证 web_collect 仅对网页来源 owner 轮次透出 source_op 与 web-<op_id> message_id，不污染飞书轮次
        _, turns = self._topic_and_turns()
        by_body = {t["body"]: t for t in turns if t["role"] == "owner"}
        self.assertNotIn("source_op", by_body["飞书发起的首轮"])
        self.assertEqual(by_body["网页补充一条"].get("source_op"), "op-steer-1")
        self.assertEqual(by_body["网页补充一条"].get("message_id"), "web-op-steer-1")
        self.assertEqual(by_body["仅靠前缀的旧历史"].get("source_op"), "op-legacy-2")
        self.assertEqual(by_body["仅靠前缀的旧历史"].get("message_id"), "web-op-legacy-2")
        self.assertEqual(by_body["网页新轮次无历史行"].get("source_op"), "op-q9")
        self.assertEqual(by_body["网页新轮次无历史行"].get("message_id"), "web-op-q9")
