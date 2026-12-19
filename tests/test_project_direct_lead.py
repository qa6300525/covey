"""同专项话题直达负责人协调测试 (T419 / T415 #8989 隔离回放):
- 同专项成员话题的协调请求（ask_lead 与同专项 ask_butler 兜底）经系统核实归属后，静默进入所属专项负责人收件箱并唤醒负责人，
  无管家轮次、无私聊顶层转交消息、不触发目标真实执行。
- 跨专项、专项外普通话题、管家专属操作、普通话题仍保留管家路径。
- 与 thread_end 结束回执去重（正序、反序、council_held 释放、token/progress 保留）。
- 并发、重启恢复、归属变化、专项暂停/取消、投递不确定、防重复与防循环、不冒充主人/不扩大授权。
- 保留只读咨询 (collab_ask)、结果交回 (back: true) 与原有开关行为。
"""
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

from support.records import write_topic

from covey.app import butler_asks as asks
from covey.app import detached, project_lead, project_loop, project_members, project_tools
from covey.app.runs import Runs
from covey.core import butler, projects, turn_source
from covey.core.history_storage import append_history
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.state import read_object
from covey.core.topics import topic_file

CHAT = "oc_owner"
OWNER = "ou_owner"
TOPIC_415 = "a1" * 16
TOPIC_407 = "b2" * 16
TOPIC_OTHER_PROJ = "c3" * 16
TOPIC_ORDINARY = "d4" * 16
PID_A = "e8ce922084be"
PID_B = "9a3a14b38f94"
LEAD_A = projects.lead_topic_id(CHAT, PID_A)
LEAD_B = projects.lead_topic_id(CHAT, PID_B)


class DirectLeadCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.enterContext(mock.patch.dict(os.environ, {
            projects.ENV: "1",
            projects.AUTOWAKE_ENV: "1",
            turn_source.SWITCH: "1",
        }))
        self.enterContext(mock.patch.object(butler, "enabled", return_value=True))
        self.logs: list[str] = []

        # Project A: Coding回流Badcase评测集建设 (members: T415, T407)
        rec_a = projects.new_record(chat_id=CHAT, name="Coding回流Badcase评测集建设",
                                    goal="完成Badcase合包与离线打标评测", project_id=PID_A, now=1000.0)
        projects.create(self.state, rec_a)
        write_topic(self.state, topic_id=LEAD_A, chat_id=CHAT, title="负责人A",
                    project=projects.project_field(PID_A, projects.LEAD))
        write_topic(self.state, topic_id=TOPIC_415, chat_id=CHAT, topic_number=415, title="长尾合包线",
                    root_id="om_root_415", project=projects.project_field(PID_A, projects.MEMBER))
        write_topic(self.state, topic_id=TOPIC_407, chat_id=CHAT, topic_number=407, title="离线打标线",
                    root_id="om_root_407", project=projects.project_field(PID_A, projects.MEMBER))
        projects.add_member(self.state, PID_A, TOPIC_415, now=1000.0)
        projects.add_member(self.state, PID_A, TOPIC_407, now=1000.0)

        # Project B: 另一专项 (member: T500)
        rec_b = projects.new_record(chat_id=CHAT, name="模型训练基础设施", goal="维护训练集群",
                                    project_id=PID_B, now=1000.0)
        projects.create(self.state, rec_b)
        write_topic(self.state, topic_id=LEAD_B, chat_id=CHAT, title="负责人B",
                    project=projects.project_field(PID_B, projects.LEAD))
        write_topic(self.state, topic_id=TOPIC_OTHER_PROJ, chat_id=CHAT, topic_number=500, title="训练节点排查",
                    root_id="om_root_500", project=projects.project_field(PID_B, projects.MEMBER))
        projects.add_member(self.state, PID_B, TOPIC_OTHER_PROJ, now=1000.0)

        # Ordinary topic outside any project: T600
        write_topic(self.state, topic_id=TOPIC_ORDINARY, chat_id=CHAT, topic_number=600, title="普通调研话题",
                    root_id="om_root_600")

        self.access = SimpleNamespace(
            owner_turn=lambda chat, sender: sender in ("", OWNER) and chat == CHAT,
            agent_chat=lambda chat, group=None: chat == CHAT,
            spaces=SimpleNamespace(personal_groups=()),
        )
        self.base = SimpleNamespace(profile="prof", state_dir=self.state)
        self.butler_enqueue = mock.Mock(
            side_effect=lambda ctx, text, chat, message, **kwargs: SimpleNamespace(message_id=message)
        )
        self.lead_wakes: list[tuple[str, str, str]] = []

        def lead_enqueue(ctx, text, chat, message, **kwargs):
            self.lead_wakes.append((ctx.topic_id, message, text))
            upsert_job_record(
                self.state, message, status="queued", job_id=9000 + len(self.lead_wakes),
                topic_id=ctx.topic_id, chat_id=chat, message_id=message, user_text=text,
            )
            return SimpleNamespace(message_id=message)

        root_butler = butler.butler_topic_id(CHAT)
        self.butler_app = SimpleNamespace(
            harness=SimpleNamespace(context=self.base),
            submission=SimpleNamespace(
                event_context=lambda context, event: SimpleNamespace(
                    topic_id=root_butler, history_path=self.state / "topics" / root_butler / "history.jsonl"),
                enqueue_chat_job=self.butler_enqueue,
            ),
        )
        self.lead_app = SimpleNamespace(
            harness=SimpleNamespace(context=self.base),
            submission=SimpleNamespace(
                event_context=lambda context, event: SimpleNamespace(
                    topic_id=LEAD_A if str(event.get("message_id") or "").startswith(f"lead-{PID_A}-") else LEAD_B,
                    history_path=self.state / "topics" / (
                        LEAD_A if str(event.get("message_id") or "").startswith(f"lead-{PID_A}-") else LEAD_B
                    ) / "history.jsonl",
                ),
                enqueue_chat_job=lead_enqueue,
            ),
        )
        self.app_for = mock.Mock(return_value=self.butler_app)
        self.send_text = mock.Mock(return_value="om_butler_top")
        self.send_message = mock.Mock(return_value="om_thread_note")
        self.env = SimpleNamespace(
            state_dir=self.state,
            topics=SimpleNamespace(apps={"claude": self.lead_app}, default="claude"),
            chat=lambda: CHAT,
        )
        self.runtime = SimpleNamespace(
            access=self.access, log=self.logs.append, owner_open_id=OWNER, in_runner=False,
        )
        self.loop = project_loop.ProjectLoop(self.runtime, self.env)
        self.gateway = SimpleNamespace(
            runtime=self.runtime,
            topics=self.env.topics,
            butler=SimpleNamespace(app_for=self.app_for, keep_topic=lambda ctx, app, chat: "claude-butler"),
            messenger=SimpleNamespace(send_text=self.send_text, send_message=self.send_message),
            voice=SimpleNamespace(safe_key=lambda key: key, key=lambda *parts: "-".join(map(str, parts))),
            project_loop=self.loop,
            collab=None,
            council_after=None,
        )
        self.ctx = SimpleNamespace(state_dir=self.state, profile="prof")
        self.enterContext(mock.patch.object(asks, "context_for_job", return_value=SimpleNamespace(
            profile="prof", reply_to_message_id="om_thread_reply")))
        self.enterContext(mock.patch("covey.app.butler_harness.chosen", return_value=("claude", "")))

    def make_turn(
        self,
        key="web-6696ddcc-762c-4df9-8d5f-b1da72d9cafe",
        *,
        topic=TOPIC_415,
        job_id=8989,
        user_text="打标并行起来吧。",
        checkpoint=None,
        input_tokens=1200,
        output_tokens=300,
        **fields,
    ):
        cp_path = self.state / f"{key}.cp.json"
        cp_data = {"phase": "已完成阶段交接包", **(checkpoint or {})}
        cp_path.write_text(json.dumps(cp_data, ensure_ascii=False), encoding="utf-8")
        history = topic_file(self.state, topic).parent / "history.jsonl"
        append_history(history, "user", user_text, {"message_id": key})
        rec = {
            "status": "done",
            "verified_reply_authorized": True,
            "job_id": job_id,
            "topic_id": topic,
            "chat_id": CHAT,
            "message_id": key,
            "sender_id": OWNER,
            "user_text": user_text,
            "checkpoint_path": str(cp_path),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "created_at": "2026-12-19T15:30:00+08:00",
            **fields,
        }
        upsert_job_record(self.state, key, **rec)
        return SimpleNamespace(message_id=key, job_id=job_id, topic_id=topic, chat_id=CHAT)


class ReplayT415Test(DirectLeadCase):
    """T415 #8989 隔离样例回放：同专项请求只交负责人一次，无管家轮次、无顶层转交消息、无重复 thread_end、不触发真实打标。"""

    def test_t415_8989_isolated_replay_routes_silently_to_project_lead_once(self):
        # Exact anonymized shape of T415 #8989, including lowercase path token `t404_handoff_manifest` that must NOT
        # be misparsed as an external topic T404.
        ask_payload = {
            "ask": (
                "按主人要求立即启动并行行为打标：请通知专项「Coding回流Badcase评测集建设」的离线打标线 T407，"
                "立即消费 T415 刚原子合并更新的统一交接包（/isolated/t404_doubao_new2/adjudication/t404_handoff_manifest.json）。"
            ),
            "why": "离线行为打标由专项内 T407 负责，本话题（T415）已完成阶段合包，需协调 T407 并行起跑。",
        }
        # Also verify substring project name ("评测") does not falsely classify this as cross-project.
        sub_pid = "112233445566"
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="评测", goal="独立小专项", project_id=sub_pid))

        job = self.make_turn(checkpoint={asks.FIELD: ask_payload})
        detached.after_job(self.gateway, self.lead_app, job, self.ctx)

        # 1. No butler turn, no top-level Feishu handover message, no thread warning.
        self.send_text.assert_not_called()
        self.butler_enqueue.assert_not_called()
        self.send_message.assert_not_called()

        # 2. Exactly one receipt in Project A's inbox: kind=lead_request (no duplicate thread_end).
        items = project_lead.inbox_items(self.state, PID_A)
        self.assertEqual(len(items), 1)
        receipt = items[0]
        self.assertEqual(receipt["kind"], project_lead.LEAD_REQUEST_KIND)
        self.assertEqual(receipt["thread"], TOPIC_415)
        self.assertEqual(receipt["source_job_key"], job.message_id)
        self.assertEqual(receipt["source_job_id"], 8989)
        self.assertEqual(receipt["source_message_id"], job.message_id)
        self.assertEqual(receipt["targets"], [TOPIC_407])
        self.assertIn("T415 任务 #8989", receipt["text"])
        self.assertIn("非主人直接向负责人发令", receipt["text"])
        self.assertIn(f"msg:{job.message_id}", receipt["text"])
        self.assertIn("打标并行起来吧。", receipt["text"])
        self.assertIn("T407", receipt["text"])

        # 3. Tokens counted once; lead woken exactly once (via standard lead-<pid>-1 wake turn).
        proj_after = projects.read_record(self.state, PID_A)
        self.assertEqual(proj_after["tokens_used"], 1500)
        self.assertEqual(len(self.lead_wakes), 1)
        self.assertEqual(self.lead_wakes[0][0], LEAD_A)
        self.assertTrue(self.lead_wakes[0][1].startswith(f"lead-{PID_A}-"))

        # 4. Lead's inbox_block places lead_request in the "先看：" section, and T407 itself has no auto-dispatched job.
        pack = project_lead.inbox_block(self.state, items, proj_after)
        self.assertIn("先看：", pack)
        self.assertIn("lead_request（T415）", pack)
        self.assertEqual(project_loop.topic_job_records(self.state, TOPIC_407), [])

        # 5. Replaying after_job / tick produces no duplicate receipt or second wake.
        detached.after_job(self.gateway, self.lead_app, job, self.ctx)
        self.loop.tick()
        self.assertEqual(len(project_lead.inbox_items(self.state, PID_A)), 1)
        self.assertEqual(len(self.lead_wakes), 1)


class PromptAndRoutingTest(DirectLeadCase):
    def test_prompt_differentiates_project_member_and_ordinary_topic(self):
        runs = SimpleNamespace(runtime=self.runtime)
        ctx_member = SimpleNamespace(state_dir=self.state, topic_id=TOPIC_415)
        job_member = SimpleNamespace(topic_id=TOPIC_415, chat_id=CHAT, message_id="om_m1", sender_id=OWNER)
        note_member = Runs._ask_note(runs, ctx_member, job_member)
        self.assertIn("ask_lead", note_member)
        self.assertIn("Coding回流Badcase评测集建设", note_member)
        self.assertIn("collab_ask", note_member)
        self.assertIn("ask_butler", note_member)
        self.assertIn('"back":true', note_member)
        self.assertEqual(find_job_record(self.state, "om_m1")["ask_project_id"], PID_A)

        ctx_ord = SimpleNamespace(state_dir=self.state, topic_id=TOPIC_ORDINARY)
        job_ord = SimpleNamespace(topic_id=TOPIC_ORDINARY, chat_id=CHAT, message_id="om_o1", sender_id=OWNER)
        note_ord = Runs._ask_note(runs, ctx_ord, job_ord)
        self.assertNotIn("ask_lead", note_ord)
        self.assertIn("要管家办的事", note_ord)

        # Non-owner / lead-dispatched / retry turns get no coordination rule.
        for bad_mid in ("main-tok1", f"lead-{PID_A}-1", "revisit-a1-1-0", "answer-q1"):
            self.assertEqual(
                Runs._ask_note(runs, ctx_member, SimpleNamespace(
                    topic_id=TOPIC_415, chat_id=CHAT, message_id=bad_mid, sender_id=OWNER)),
                "",
            )

    def test_explicit_ask_lead_routes_to_lead_and_cross_project_keeps_butler(self):
        # 1. Explicit ask_lead targeting T407 -> lead inbox, no butler.
        j1 = self.make_turn("om_lead1", job_id=9001, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 启动离线打标", "why": "合包就绪", "targets": ["T407"]}
        })
        detached.after_job(self.gateway, self.lead_app, j1, self.ctx)
        self.assertEqual(len(project_lead.inbox_items(self.state, PID_A)), 1)
        self.butler_enqueue.assert_not_called()
        self.send_text.assert_not_called()

        # 2. Member asks about cross-project topic T500 (Project B) -> butler route preserved!
        j2 = self.make_turn("om_cross1", job_id=9002, user_text="让 T500 一起查一下节点", checkpoint={
            asks.FIELD: {"ask": "请通知 T500 排查训练节点", "why": "跨专项依赖"}
        })
        asks.collect(self.gateway, j2, self.ctx)
        self.assertEqual(self.send_text.call_count, 1)
        self.assertEqual(self.butler_enqueue.call_count, 1)
        self.assertEqual(len(project_lead.inbox_items(self.state, PID_A)), 1)
        self.assertEqual(len(project_lead.inbox_items(self.state, PID_B)), 0)

        # 3. Cross-project topic mistakenly placed in ask_lead -> downgraded to butler route, never sent to Project A lead!
        j3 = self.make_turn("om_cross2", job_id=9003, user_text="把结果给普通话题 T600", checkpoint={
            asks.LEAD_FIELD: {"ask": "请通知 T600 参考这份数据", "why": "外部参考", "targets": ["T600"]}
        })
        asks.collect(self.gateway, j3, self.ctx)
        self.assertEqual(self.send_text.call_count, 2)
        self.assertEqual(self.butler_enqueue.call_count, 2)
        self.assertEqual(len(project_lead.inbox_items(self.state, PID_A)), 1)

        # 4. Butler-only intent (open new project / move out) -> butler route preserved!
        j4 = self.make_turn("om_newproj", job_id=9004, user_text="单独开个专项做这件事", checkpoint={
            asks.FIELD: {"ask": "新开一个专项专门推进评测平台化，把 T415 移出当前专项", "why": "需要独立专项"}
        })
        asks.collect(self.gateway, j4, self.ctx)
        self.assertEqual(self.send_text.call_count, 3)
        self.assertEqual(self.butler_enqueue.call_count, 3)

        # 5. Ordinary topic keeps butler route.
        j5 = self.make_turn("om_ord1", topic=TOPIC_ORDINARY, job_id=9005, user_text="帮我转给 T407", checkpoint={
            asks.FIELD: {"ask": "请转给 T407 处理", "why": "普通话题无法直接协调"}
        })
        asks.collect(self.gateway, j5, self.ctx)
        self.assertEqual(self.send_text.call_count, 4)
        self.assertEqual(self.butler_enqueue.call_count, 4)


class DedupConcurrencyRestartAndBoundariesTest(DirectLeadCase):
    def test_reverse_order_thread_end_is_superseded_by_lead_request(self):
        job = self.make_turn("om_rev1", job_id=9010, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 并行打标", "why": "合包完成", "targets": ["T407"]}
        })
        # Out-of-order: project_loop.after_runner writes thread_end first.
        project_loop.after_runner(self.logs.append, self.state, job)
        before = project_lead.inbox_items(self.state, PID_A)
        self.assertEqual([item["kind"] for item in before], ["thread_end"])
        self.assertEqual(before[0]["source_job_key"], "om_rev1")

        # Then butler_asks.collect writes lead_request and supersedes the unread thread_end.
        asks.collect(self.gateway, job, self.ctx)
        after = project_lead.inbox_items(self.state, PID_A)
        self.assertEqual([item["kind"] for item in after], [project_lead.LEAD_REQUEST_KIND])

    def test_concurrent_collect_and_wake_deliver_once(self):
        job = self.make_turn("om_conc1", job_id=9011, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 并发验证", "why": "就绪", "targets": ["T407"]}
        })
        barrier = threading.Barrier(4)

        def worker():
            barrier.wait()
            detached.after_job(self.gateway, self.lead_app, job, self.ctx)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(project_lead.inbox_items(self.state, PID_A)), 1)
        self.assertEqual(len(self.lead_wakes), 1)
        self.butler_enqueue.assert_not_called()

    def test_restart_recovery_for_interrupted_lead_sending_ledger(self):
        # Case A: process crashed after writing butler-asks state="sending" and BEFORE writing inbox file.
        j1 = self.make_turn("om_crash_a", job_id=9012, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 恢复补跑", "why": "重启演练", "targets": ["T407"]}
        })
        rec_path = asks.record_path(self.state, "om_crash_a")
        rec_path.parent.mkdir(parents=True, exist_ok=True)
        rec_path.write_text(json.dumps({
            "job_key": "om_crash_a", "job_id": 9012, "topic_id": TOPIC_415, "chat_id": CHAT,
            "route": "lead", "project_id": PID_A, "receipt_id": asks.lead_receipt_id("om_crash_a"),
            "ask": "请 T407 恢复补跑", "why": "重启演练", "state": "sending", "at": time.time(),
        }, ensure_ascii=False), encoding="utf-8")

        asks.collect(self.gateway, j1, self.ctx)
        self.assertEqual(read_object(rec_path)["state"], "routed_lead")
        self.assertEqual(len(project_lead.inbox_items(self.state, PID_A)), 1)

        # Case B: process crashed AFTER inbox file was written (and even already taken by a lead turn),
        # before butler-asks ledger updated to routed_lead. Replay must NOT clear taken_by or duplicate.
        j2 = self.make_turn("om_crash_b", job_id=9013, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 核验二", "why": "重启演练2", "targets": ["T407"]}
        })
        rid2 = asks.lead_receipt_id("om_crash_b")
        project_lead.add_receipt(self.state, PID_A, project_lead.LEAD_REQUEST_KIND, "已有回执",
                                 thread=TOPIC_415, receipt_id=rid2)
        project_lead.take_receipts(self.state, PID_A, f"lead-{PID_A}-1")
        rec_path2 = asks.record_path(self.state, "om_crash_b")
        rec_path2.write_text(json.dumps({
            "job_key": "om_crash_b", "job_id": 9013, "topic_id": TOPIC_415, "chat_id": CHAT,
            "route": "lead", "project_id": PID_A, "receipt_id": rid2,
            "ask": "请 T407 核验二", "why": "重启演练2", "state": "sending", "at": time.time(),
        }, ensure_ascii=False), encoding="utf-8")

        asks.collect(self.gateway, j2, self.ctx)
        self.assertEqual(read_object(rec_path2)["state"], "routed_lead")
        taken = [x for x in project_lead.inbox_items(self.state, PID_A) if x["id"] == rid2]
        self.assertEqual(len(taken), 1)
        self.assertEqual(taken[0]["taken_by"], f"lead-{PID_A}-1")

    def test_uncertain_lead_write_never_falls_back_to_butler_or_retries_same_words(self):
        j1 = self.make_turn("om_unc1", job_id=9014, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 启动验证", "why": "盘写失败模拟", "targets": ["T407"]}
        })
        with mock.patch.object(project_lead, "add_receipt", side_effect=OSError("disk timeout")):
            asks.collect(self.gateway, j1, self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_unc1"))["state"], "lead_uncertain")
        self.butler_enqueue.assert_not_called()
        self.send_text.assert_not_called()
        self.assertIn("状态未确认", self.send_message.call_args.args[2])

        # A later turn copying the same checkpoint words must not double-send either.
        j2 = self.make_turn("om_unc2", job_id=9015, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 启动验证", "why": "盘写失败模拟", "targets": ["T407"]}
        })
        asks.collect(self.gateway, j2, self.ctx)
        self.assertEqual(len(project_lead.inbox_items(self.state, PID_A)), 0)
        self.butler_enqueue.assert_not_called()

    def test_membership_changes_and_project_states_are_enforced(self):
        # 1. Source topic moved from Project A to Project B mid-turn: ask_lead must be rejected, not leaked to B!
        j_moved = self.make_turn("om_move1", job_id=9020, ask_project_id=PID_A, checkpoint={
            asks.LEAD_FIELD: {"ask": "请安排下一步", "why": "原专项协调"}
        })
        project_members.move_topic(self.state, PID_A, PID_B, TOPIC_415, why="改归 B")
        asks.collect(self.gateway, j_moved, self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_move1"))["state"], "membership_changed")
        self.assertFalse(any(x["kind"] == project_lead.LEAD_REQUEST_KIND for x in project_lead.inbox_items(self.state, PID_B)))
        self.assertIn("专项归属在执行期间已变更", self.send_message.call_args.args[2])

        # Move back to Project A for next checks; move target T407 to Project B.
        project_members.move_topic(self.state, PID_B, PID_A, TOPIC_415, why="迁回 A")
        project_members.move_topic(self.state, PID_A, PID_B, TOPIC_407, why="T407 移去 B")
        j_target_moved = self.make_turn("om_tmove", job_id=9021, ask_project_id=PID_A, checkpoint={
            asks.FIELD: {"ask": "请通知 T407 启动并行打标", "why": "原本同专项"}
        })
        asks.collect(self.gateway, j_target_moved, self.ctx)
        # Target T407 is now in Project B -> cross-project -> routed to butler, NOT Project A lead!
        self.assertEqual(self.butler_enqueue.call_count, 1)
        self.assertFalse(any(x["kind"] == project_lead.LEAD_REQUEST_KIND for x in project_lead.inbox_items(self.state, PID_A)))

        # Move T407 back to Project A; pause Project A by owner stop -> stored in inbox, NOT woken, NOT reopened!
        project_members.move_topic(self.state, PID_B, PID_A, TOPIC_407, why="T407 迁回 A")
        projects.set_state(self.state, PID_A, projects.PAUSED, projects.OWNER_STOP)
        j_paused = self.make_turn("om_paused", job_id=9022, ask_project_id=PID_A, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 继续打标", "why": "合包完成", "targets": ["T407"]}
        })
        asks.collect(self.gateway, j_paused, self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_paused"))["state"], "lead_paused")
        self.assertEqual(projects.read_record(self.state, PID_A)["state"], projects.PAUSED)
        self.assertEqual(len(self.lead_wakes), 0)
        self.assertIn("处于暂停状态", self.send_message.call_args.args[2])

        # IDLE-folded project auto-reopens and wakes normally.
        projects.update(self.state, PID_A, lambda d: d.update(state=projects.PAUSED, state_reason=projects.IDLE))
        j_idle = self.make_turn("om_idle", job_id=9023, ask_project_id=PID_A, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 展开执行", "why": "空闲恢复", "targets": ["T407"]}
        })
        asks.collect(self.gateway, j_idle, self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_idle"))["state"], "routed_lead")
        self.assertEqual(projects.read_record(self.state, PID_A)["state"], projects.ACTIVE)
        self.assertEqual(len(self.lead_wakes), 1)

    def test_anti_loop_and_no_privilege_escalation_and_switches(self):
        # 1. Lead-dispatched member turn (main-...) or retry or collab_ask cannot trigger ask_lead loop.
        for key, extra in (
            ("main-lead-dispatch", {}),
            ("om_retry1", {"auto_retry": 1}),
            ("om_collab1", {"turn_source": turn_source.make(turn_source.ASK, asserted_by="topic", collab="c1")}),
            ("om_unauth", {"verified_reply_authorized": False}),
            ("om_failed", {"status": "failed"}),
        ):
            j = self.make_turn(key, job_id=9030, checkpoint={
                asks.LEAD_FIELD: {"ask": f"尝试循环 {key}", "why": "循环测试", "targets": ["T407"]}
            }, **extra)
            asks.collect(self.gateway, j, self.ctx)
        self.assertEqual(project_lead.inbox_items(self.state, PID_A), [])
        self.butler_enqueue.assert_not_called()

        # 2. Lead wake turn created by lead_request does NOT impersonate owner and cannot adopt external topics
        # or rewrite locked project goal without explicit authorization.
        j_ok = self.make_turn("om_authcheck", job_id=9031, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 执行打标", "why": "正常协调", "targets": ["T407"]}
        })
        asks.collect(self.gateway, j_ok, self.ctx)
        self.assertEqual(len(self.lead_wakes), 1)
        wake_key = self.lead_wakes[0][1]
        wake_job = find_job_record(self.state, wake_key)
        self.assertFalse(project_lead.owner_message(wake_job))
        projects.update(self.state, PID_A, lambda d: d.update(lead_goal={"text": "已锁定目标", "at": time.time() + 60, "job": "om_0"}))
        req_adopt = SimpleNamespace(job_key=wake_key, args={"threads": ["T600"]})
        self.assertFalse(project_tools._adopt_authorized(self.env, self.state, projects.read_record(self.state, PID_A), req_adopt))
        self.assertFalse(project_tools._goal_change_authorized(
            self.env, self.state, projects.read_record(self.state, PID_A), req_adopt, time.time() + 60))

        # 3. With COVEY_PROJECTS off or butler off: nothing offered, nothing routed.
        with mock.patch.dict(os.environ, {projects.ENV: ""}):
            j_off = self.make_turn("om_off", job_id=9032, checkpoint={
                asks.LEAD_FIELD: {"ask": "开关关闭不应路由", "why": "off", "targets": ["T407"]}
            })
            asks.collect(self.gateway, j_off, self.ctx)
            self.assertFalse(asks.record_path(self.state, "om_off").exists())
        with mock.patch.object(butler, "enabled", return_value=False):
            j_nobutler = self.make_turn("om_nobutler", job_id=9033, checkpoint={
                asks.LEAD_FIELD: {"ask": "管家关闭不应路由", "why": "off", "targets": ["T407"]}
            })
            asks.collect(self.gateway, j_nobutler, self.ctx)
            self.assertFalse(asks.record_path(self.state, "om_nobutler").exists())
        # 4. With COVEY_COLLAB off: member prompt omits LEAD_BACK_RULE.
        with mock.patch.dict(os.environ, {turn_source.SWITCH: ""}):
            self.assertNotIn('"back":true', asks.rule_for(self.state, TOPIC_415, CHAT))

    def test_lead_request_preserves_hand_back_when_collab_enabled(self):
        j_back = self.make_turn("om_back1", job_id=9040, user_text="请 T407 跑完把结果交回 T415", checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 跑完并把结论交回 T415", "why": "需汇总", "targets": ["T407"], "back": True}
        })
        asks.collect(self.gateway, j_back, self.ctx)
        items = project_lead.inbox_items(self.state, PID_A)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].get("back"))
        self.assertIn("要求做完交回 T415", items[0]["text"])

        # Lead takes the receipt on its wake turn and dispatches to T407 -> hand_back linked automatically.
        wake_key = self.lead_wakes[0][1]
        project_lead.take_receipts(self.state, PID_A, wake_key)
        flow = SimpleNamespace(hand_back=mock.Mock(return_value={"collab": {"id": "cb_1"}}))
        env_with_collab = SimpleNamespace(
            state_dir=self.state, topics=self.env.topics, chat=lambda: CHAT, collab=flow,
        )
        req = SimpleNamespace(job_key=wake_key, args={"thread": "T407", "text": "消费交接包开始打标"})
        note = project_tools.link_lead_back(env_with_collab, PID_A, req, TOPIC_407, text="消费交接包开始打标", after=5)
        self.assertIn("交回 T415", note)
        _, kwargs = flow.hand_back.call_args
        self.assertEqual((kwargs["integrator"], kwargs["helper"], kwargs["after"]), (TOPIC_415, TOPIC_407, 5))
        self.assertEqual((kwargs["root"]["message_id"], kwargs["root"]["job_id"]), ("om_back1", 9040))

        # Self-target is never linked back to itself; with collab off (env.collab is None), nothing linked.
        flow.hand_back.reset_mock()
        self.assertEqual(project_tools.link_lead_back(env_with_collab, PID_A, req, TOPIC_415, text="self", after=0), "")
        self.assertEqual(project_tools.link_lead_back(self.env, PID_A, req, TOPIC_407, text="off", after=0), "")
        flow.hand_back.assert_not_called()

    def test_ambiguous_same_target_hand_back_requires_explicit_request_id_and_blocks_misbind(self):
        # Regression for T159 #9017 (test_mix / test_same): two sources targeting T407 in the same lead turn must never
        # misattribute hand_back by filtering back=True first or guessing by order, nor bind unrelated after=0 dispatches.
        topic_416 = "e5" * 16
        write_topic(self.state, topic_id=topic_416, chat_id=CHAT, topic_number=416, root_id="om_root_416",
                    title="另一线", project=projects.project_field(PID_A, projects.MEMBER))
        projects.add_member(self.state, PID_A, topic_416, now=1000.0)

        j_a = self.make_turn("om_mix_a", topic=TOPIC_415, job_id=9050, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 并行打标 A", "why": "合包 A", "targets": ["T407"], "back": True}
        })
        j_b = self.make_turn("om_mix_b", topic=topic_416, job_id=9051, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 并行打标 B", "why": "合包 B", "targets": ["T407"], "back": False}
        })
        j_c = self.make_turn("om_mix_c", topic=topic_416, job_id=9052, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 并行打标 C", "why": "合包 C", "targets": ["T407"], "back": True}
        })
        for j in (j_a, j_b, j_c):
            asks.collect(self.gateway, j, self.ctx)

        wake_key = self.lead_wakes[0][1]
        rows = project_lead.take_receipts(self.state, PID_A, wake_key)
        self.assertEqual(len(rows), 3)
        rid_b = asks.lead_receipt_id("om_mix_b")
        rid_c = asks.lead_receipt_id("om_mix_c")

        flow = SimpleNamespace(hand_back=mock.Mock(return_value={"collab": {"id": "cb_mix"}}))
        env_collab = SimpleNamespace(state_dir=self.state, topics=self.env.topics, chat=lambda: CHAT, collab=flow)

        # 1. Dispatching to T407 without request_id is ambiguous -> refuses auto hand_back and explains why.
        note_amb = project_tools.link_lead_back(env_collab, PID_A, SimpleNamespace(job_key=wake_key, args={}),
                                                TOPIC_407, text="只处理 B", after=5)
        self.assertIn("存在歧义", note_amb)
        self.assertIn("request_id", note_amb)
        flow.hand_back.assert_not_called()

        # 2. Dispatching to unrelated topic (even with after=0) must NOT attach to targeted back=True request A.
        note_unrel = project_tools.link_lead_back(env_collab, PID_A, SimpleNamespace(job_key=wake_key, args={}),
                                                  topic_416, text="无关新任务", after=0)
        self.assertEqual(note_unrel, "")
        flow.hand_back.assert_not_called()

        # 3. Explicit request_id for non-back request B binds nothing.
        note_b = project_tools.link_lead_back(env_collab, PID_A,
                                              SimpleNamespace(job_key=wake_key, args={"request_id": rid_b}),
                                              TOPIC_407, text="只处理 B", after=5)
        self.assertEqual(note_b, "")
        flow.hand_back.assert_not_called()

        # 4. Explicit request_id for second back=True request C binds precisely to C (T416), NOT A (T415).
        note_c = project_tools.link_lead_back(env_collab, PID_A,
                                              SimpleNamespace(job_key=wake_key, args={"request_id": rid_c}),
                                              TOPIC_407, text="只处理 C", after=5)
        self.assertIn("交回 T416", note_c)
        flow.hand_back.assert_called_once()
        _, kw = flow.hand_back.call_args
        self.assertEqual((kw["integrator"], kw["helper"], kw["root"]["job_key"]), (topic_416, TOPIC_407, "om_mix_c"))

        # 5. If source topic moved away before hand_back binding, explicit request_id is rejected.
        flow.hand_back.reset_mock()
        project_members.move_topic(self.state, PID_A, PID_B, topic_416, why="移出测试")
        note_moved = project_tools.link_lead_back(env_collab, PID_A,
                                                  SimpleNamespace(job_key=wake_key, args={"request_id": rid_c}),
                                                  TOPIC_407, text="迁出后尝试交回", after=5)
        self.assertIn("专项归属已变更", note_moved)
        flow.hand_back.assert_not_called()

    def test_late_lead_request_after_claimed_thread_end_is_read_once_for_done_and_running_lead(self):
        # Regression for T159 #9032 (test_done & test_running): reading thread_end does NOT mean the lead saw a late
        # lead_request. The late lead_request must stay unread so the lead actually reads the new content once
        # (quiet re-wake allowed), carry explicit dedup warning, and not be re-read after a done turn claims it.
        j1 = self.make_turn("om_late_done", job_id=9060, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 补充并行打标-done", "why": "迟到协调", "targets": ["T407"], "back": True}
        })
        self.assertIsNone(project_loop.after_runner(self.logs.append, self.state, j1))
        first_key = "lead-first-done"
        upsert_job_record(self.state, first_key, status="running", topic_id=LEAD_A, job_id=9061,
                          message_id=first_key, chat_id=CHAT)
        pack_first = project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), first_key, full=True)
        self.assertNotIn("请 T407 补充并行打标-done", pack_first)
        upsert_job_record(self.state, first_key, status="done")

        asks.collect(self.gateway, j1, self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_late_done"))["state"], "routed_lead")
        self.assertEqual(len(self.lead_wakes), 1)
        pending = project_loop.unread(self.state, PID_A)
        self.assertEqual([(x["kind"], x["source_job_key"]) for x in pending],
                         [(project_lead.LEAD_REQUEST_KIND, "om_late_done")])
        self.assertEqual(pending[0]["late_after_claimed_by"], first_key)
        self.assertIn("已办事项勿重复派活", pending[0]["text"])

        next_key = self.lead_wakes[0][1]
        upsert_job_record(self.state, next_key, status="running")
        pack_next = project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), next_key, full=False)
        self.assertIn("请 T407 补充并行打标-done", pack_next)
        self.assertIn("已办事项勿重复派活", pack_next)
        upsert_job_record(self.state, next_key, status="done")
        # Once read by a finished turn, a subsequent turn does not receive it again.
        self.assertEqual(project_lead.take_receipts(self.state, PID_A, "lead-third-after-done"), [])
        self.assertEqual(project_loop.unread(self.state, PID_A), [])

        # Running lead case: thread_end claimed while lead-running is active, late lead_request lands before it finishes.
        self.lead_wakes.clear()
        j2 = self.make_turn("om_late_run", job_id=9063, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 补充并行打标-running", "why": "在跑迟到", "targets": ["T407"]}
        })
        project_loop.after_runner(self.logs.append, self.state, j2)
        run_key = "lead-first-running"
        upsert_job_record(self.state, run_key, status="running", topic_id=LEAD_A, job_id=9064,
                          message_id=run_key, chat_id=CHAT)
        pack_run = project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), run_key, full=True)
        self.assertNotIn("请 T407 补充并行打标-running", pack_run)
        asks.collect(self.gateway, j2, self.ctx)
        # While lead-first-running is still busy, no concurrent wake fires, yet the receipt remains unread.
        self.assertEqual(len(self.lead_wakes), 0)
        self.assertEqual([(x["kind"], x["source_job_key"]) for x in project_loop.unread(self.state, PID_A)],
                         [(project_lead.LEAD_REQUEST_KIND, "om_late_run")])
        upsert_job_record(self.state, run_key, status="done")
        # Once lead-first-running ends, the loop's next look quietly wakes the lead to read the late request once.
        self.loop.tick()
        self.assertEqual(len(self.lead_wakes), 1)
        wake_key = self.lead_wakes[0][1]
        upsert_job_record(self.state, wake_key, status="running", topic_id=LEAD_A, job_id=9065,
                          message_id=wake_key, chat_id=CHAT)
        pack_after_run = project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), wake_key, full=False)
        self.assertIn("请 T407 补充并行打标-running", pack_after_run)
        upsert_job_record(self.state, wake_key, status="done")
        self.assertEqual(project_lead.take_receipts(self.state, PID_A, "lead-after-run-done"), [])

    def test_ambiguous_dispatch_rejected_before_enqueue_and_retry_with_request_id_enqueues_once(self):
        # Regression for T159 #9032 (test_resend): when multiple lead_requests target the same topic, calling
        # project_topic_send without request_id must fail BEFORE enqueuing any job; retrying with request_id must
        # enqueue exactly 1 job and bind hand_back to that exact request; repeating the same request_id is idempotent.
        from covey.core.butler_requests import Request
        from covey.app import butler_topics as bt

        j1 = self.make_turn("om_amb_a", job_id=9090, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 隔离任务 A", "why": "歧义验证 A", "targets": ["T407"], "back": True}
        })
        j2 = self.make_turn("om_amb_b", job_id=9091, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 隔离任务 B", "why": "歧义验证 B", "targets": ["T407"], "back": True}
        })
        asks.collect(self.gateway, j1, self.ctx)
        asks.collect(self.gateway, j2, self.ctx)
        wake_key = self.lead_wakes[0][1]
        rows = project_lead.take_receipts(self.state, PID_A, wake_key)
        self.assertEqual(len(rows), 2)
        rid_b = next(r["id"] for r in rows if r["source_job_key"] == "om_amb_b")

        hand_back = mock.Mock(return_value={})
        self.env.collab = SimpleNamespace(hand_back=hand_back)
        app = mock.Mock()
        app.questions.pending_questions.return_value = []
        app.workspace_command.return_value = False
        app.runtime.jobs.settling.return_value = False
        target_ctx = SimpleNamespace(topic_id=TOPIC_407, history_path=self.state / "hist.jsonl")
        rec = projects.read_record(self.state, PID_A)
        patches = [
            (project_tools, "lead", (PID_A, rec)),
            (project_tools, "acted", None),
            (bt, "find_topic", (app, target_ctx, {})),
            (bt, "lead_of", rec),
            (bt, "live_turn", None),
            (bt, "workspace_locked", True),
            (bt, "hand_line", None),
            (bt, "dispatch_card", None),
            (bt, "handed", (bt.butler_handoff.Asked(lead="测试"), [])),
            (bt, "link_back", ""),
        ]
        import contextlib
        with contextlib.ExitStack() as stack:
            for mod, name, val in patches:
                stack.enter_context(mock.patch.object(mod, name, return_value=val))
            # Call 0: ambiguous without request_id -> rejected BEFORE topic_send / enqueue_chat_job.
            req0 = Request("call-0", "project_topic_send", {"thread": "T407", "text": "隔离任务"}, wake_key, time.time())
            ans0 = project_tools.project_topic_send(self.env, req0)
            self.assertFalse(ans0["ok"])
            self.assertIn("request_id", ans0["text"])
            self.assertEqual(app.submission.enqueue_chat_job.call_count, 0)
            hand_back.assert_not_called()

            # Call 1: retry with explicit request_id=rid_b -> enqueues exactly once and binds hand_back to om_amb_b.
            req1 = Request("call-1", "project_topic_send",
                           {"thread": "T407", "text": "隔离任务", "request_id": rid_b}, wake_key, time.time())
            ans1 = project_tools.project_topic_send(self.env, req1)
            self.assertTrue(ans1["ok"])
            self.assertEqual(app.submission.enqueue_chat_job.call_count, 1)
            hand_back.assert_called_once()
            self.assertEqual(hand_back.call_args.kwargs["root"]["job_key"], "om_amb_b")

            # Call 2: repeating the already-dispatched request_id to the same target must NOT enqueue a second job.
            req2 = Request("call-2", "project_topic_send",
                           {"thread": "T407", "text": "隔离任务", "request_id": rid_b}, wake_key, time.time())
            ans2 = project_tools.project_topic_send(self.env, req2)
            self.assertFalse(ans2["ok"])
            self.assertIn("未重复派活", ans2["text"])
            self.assertEqual(app.submission.enqueue_chat_job.call_count, 1)

    def test_interleaved_claim_serialized_with_lead_request_delivery(self):
        # Regression for T159 #9032 (test_interleave): take_receipts must be serialized with _deliver_to_lead via
        # projects.lock_records so a concurrent claim cannot slip between find_claimed_thread_end and add_receipt/merge.
        j = self.make_turn("om_ilv", job_id=9095, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 并发互斥验证", "why": "交错领取", "targets": ["T407"], "back": True}
        })
        project_loop.after_runner(self.logs.append, self.state, j)
        first_key = "lead-ilv-first"
        upsert_job_record(self.state, first_key, status="running", topic_id=LEAD_A, job_id=9096,
                          message_id=first_key, chat_id=CHAT)
        real_find = project_lead.find_claimed_thread_end
        got = []
        blocked = []
        worker_threads = []

        def interleaved_find(*a):
            res = real_find(*a)
            th = threading.Thread(target=lambda: got.extend(project_lead.take_receipts(self.state, PID_A, first_key)))
            worker_threads.append(th)
            th.start()
            th.join(0.3)
            blocked.append(th.is_alive())
            return res

        with mock.patch.object(project_lead, "find_claimed_thread_end", side_effect=interleaved_find):
            asks.collect(self.gateway, j, self.ctx)
        for th in worker_threads:
            th.join(5)
        upsert_job_record(self.state, first_key, status="done")
        later = project_lead.take_receipts(self.state, PID_A, "lead-ilv-other")

        self.assertEqual(blocked, [True])
        self.assertEqual([(r["kind"], r["source_job_key"]) for r in got + later],
                         [(project_lead.LEAD_REQUEST_KIND, "om_ilv")])

    def test_target_moved_before_claim_blocks_old_lead_receipt_and_pre_dispatch(self):
        # Regression for T159 #9032 (test_target_move): if a named target moves out of the project after lead_request
        # enters the inbox and before take_receipts, the old lead must neither peek nor claim that stale request.
        j = self.make_turn("om_tmove1", job_id=9098, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 目标迁出验证", "why": "目标归属重验", "targets": ["T407"], "back": True}
        })
        asks.collect(self.gateway, j, self.ctx)
        self.assertTrue(project_lead.has_lead_request(self.state, PID_A, "om_tmove1"))
        project_members.move_topic(self.state, PID_A, PID_B, TOPIC_407, why="目标迁去 B")

        # peek_receipts must filter out stale-target lead_request so ProjectLoop does not keep waking the old lead.
        self.assertFalse(any(r["kind"] == project_lead.LEAD_REQUEST_KIND for r in project_lead.peek_receipts(self.state, PID_A)))
        # take_receipts must void it and not return it to the old lead.
        rows = project_lead.take_receipts(self.state, PID_A, self.lead_wakes[0][1])
        self.assertFalse(any(r["kind"] == project_lead.LEAD_REQUEST_KIND for r in rows))
        self.assertFalse(project_lead.has_lead_request(self.state, PID_A, "om_tmove1"))

        # Even if claimed BEFORE target moved, pre-dispatch validation rejects using that request_id after target moves.
        project_members.move_topic(self.state, PID_B, PID_A, TOPIC_407, why="迁回 A 验证派活前校验")
        j2 = self.make_turn("om_tmove2", job_id=9099, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 派活前目标迁出验证", "why": "派活前归属重验", "targets": ["T407"]}
        })
        asks.collect(self.gateway, j2, self.ctx)
        wake_key = self.lead_wakes[-1][1]
        taken = [r for r in project_lead.take_receipts(self.state, PID_A, wake_key)
                 if r.get("kind") == project_lead.LEAD_REQUEST_KIND]
        self.assertEqual(len(taken), 1)
        project_members.move_topic(self.state, PID_A, PID_B, TOPIC_407, why="领取后派活前迁去 B")
        chosen, err = project_tools._resolve_lead_request_for_dispatch(
            self.state, PID_A, SimpleNamespace(job_key=wake_key, args={"request_id": taken[0]["id"]}), TOPIC_407,
        )
        self.assertIsNone(chosen)
        self.assertIn("归属已变更", err)

    def _real_dispatch_harness(self):
        """Build an isolated real ButlerTools + project_topic_send + butler_topics.topic_send harness that counts
        actual enqueue_chat_job calls and simulates local job completion without network calls."""
        import contextlib
        import dataclasses
        import json
        from covey.app import butler_topics as bt
        from covey.app.butler_tools import ButlerTools
        from covey.core import butler_requests as br
        from covey.core.butler_requests import Request

        butler.configure_state(self.state)
        hand_back = mock.Mock(return_value={})
        self.env.collab = SimpleNamespace(hand_back=hand_back)
        app = mock.Mock()
        app.questions.pending_questions.return_value = []
        app.workspace_command.return_value = False
        app.runtime.jobs.settling.return_value = False
        target_ctx = SimpleNamespace(topic_id=TOPIC_407, history_path=self.state / "hist.jsonl")
        self.env.topics.target = (
            lambda state, tid, chat: (app, target_ctx, read_object(topic_file(state, tid)))
            if tid == TOPIC_407 and chat == CHAT else None
        )
        self.env.runtime = self.runtime
        self.env.serving = lambda chat: contextlib.nullcontext()
        sent: list[str] = []

        def enqueue(ctx, content, chat, mid, **opts):
            sent.append(mid)
            upsert_job_record(
                self.state, mid, topic_id=TOPIC_407, job_id=9200 + len(sent), chat_id=CHAT,
                status="done", message_id=mid, user_text=content,
                verified_reply_authorized=True, final_text="隔离任务已完成",
            )
            return SimpleNamespace(message_id=mid)

        app.submission.enqueue_chat_job.side_effect = enqueue
        tools = ButlerTools(self.env, {"project_topic_send": project_tools.project_topic_send})

        def run_batch(*reqs):
            folder = br.folder(self.state)
            for r in reqs:
                br._write(folder / (r.id + ".json"), dataclasses.asdict(r))
            tools.tick()
            return [json.loads((folder / (r.id + ".answer.json")).read_text(encoding="utf-8")) for r in reqs]

        def make_req(lead_key: str, seq: int, text: str, rid: str = ""):
            args = {"thread": "T407", "text": text}
            if rid:
                args["request_id"] = rid
            return Request(str(seq).zfill(32), "project_topic_send", args, lead_key, time.time())

        stack = contextlib.ExitStack()
        for name, val in [
            ("live_turn", None), ("workspace_locked", True), ("hand_line", None),
            ("dispatch_card", None), ("handed", (bt.butler_handoff.Asked(lead="测试"), [])),
        ]:
            stack.enter_context(mock.patch.object(bt, name, return_value=val))
        self.addCleanup(stack.close)
        return app, sent, hand_back, run_batch, make_req

    def test_late_lead_request_same_work_dedups_enqueue_and_different_work_same_target_still_dispatches(self):
        # Regression for T159 #9055 (test_late) + same-target different-work check:
        # 1. Same work already dispatched via thread_end -> late lead_request is still readable in state_pack,
        #    retrying with request_id keeps total enqueue count at 1 and supplements hand_back without re-enqueuing.
        # 2. Different work to the SAME target T407 after a thread_end dispatch is NOT swallowed -> total enqueues = 2.
        _, sent, hand_back, run_batch, make_req = self._real_dispatch_harness()
        task_a = "请 T407 处理隔离批次甲"
        j1 = self.make_turn("om_r4_late_same", job_id=9301, checkpoint={
            "phase": task_a,
            asks.LEAD_FIELD: {"ask": task_a, "why": "同一批次", "targets": ["T407"], "back": True},
        })
        project_loop.after_runner(self.logs.append, self.state, j1)
        k1 = "lead-r4-first"
        upsert_job_record(self.state, k1, status="running", topic_id=LEAD_A, job_id=9302, message_id=k1, chat_id=CHAT)
        pack1 = project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k1, full=True)
        self.assertIn(task_a, pack1)
        ans1 = run_batch(make_req(k1, 1, task_a))
        self.assertTrue(ans1[0]["ok"])
        self.assertEqual(len(sent), 1)
        upsert_job_record(self.state, k1, status="done")

        asks.collect(self.gateway, j1, self.ctx)
        k2 = self.lead_wakes[0][1]
        upsert_job_record(self.state, k2, status="running")
        pack2 = project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k2, full=True)
        self.assertIn("已办事项勿重复派活", pack2)
        self.assertIn(task_a, pack2)
        ans2 = run_batch(make_req(k2, 2, task_a, project_lead.lead_receipt_id("om_r4_late_same")))
        self.assertFalse(ans2[0]["ok"])
        self.assertIn("未重复派活", ans2[0]["text"])
        self.assertEqual(len(sent), 1)
        hand_back.assert_called_once()
        upsert_job_record(self.state, k2, status="done")

        # Now test same target T407 with genuinely DIFFERENT work in a late lead_request: must still enqueue!
        self.lead_wakes.clear()
        task_b1 = "请 T407 先跑样本预处理"
        task_b2 = "请 T407 追加执行隔离批次乙验收"
        j2 = self.make_turn("om_r4_late_diff", job_id=9303, checkpoint={
            "phase": task_b1,
            asks.LEAD_FIELD: {"ask": task_b2, "why": "新增不同批次", "targets": ["T407"], "back": True},
        })
        project_loop.after_runner(self.logs.append, self.state, j2)
        k3 = "lead-r4-diff-first"
        upsert_job_record(self.state, k3, status="running", topic_id=LEAD_A, job_id=9304, message_id=k3, chat_id=CHAT)
        project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k3, full=True)
        ans3 = run_batch(make_req(k3, 3, task_b1))
        self.assertTrue(ans3[0]["ok"])
        self.assertEqual(len(sent), 2)
        upsert_job_record(self.state, k3, status="done")

        asks.collect(self.gateway, j2, self.ctx)
        k4 = self.lead_wakes[0][1]
        upsert_job_record(self.state, k4, status="running")
        pack4 = project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k4, full=True)
        self.assertIn(task_b2, pack4)
        ans4 = run_batch(make_req(k4, 4, task_b2, project_lead.lead_receipt_id("om_r4_late_diff")))
        self.assertTrue(ans4[0]["ok"])
        self.assertEqual(len(sent), 3)

    def test_dispatch_write_failure_and_uncertain_intent_reconcile_without_duplicate_enqueue(self):
        # Regression for T159 #9055 (test_gap):
        # 1. Enqueue succeeds then record_lead_request_dispatch raises OSError -> retry with new request call id & same
        #    request_id reconciles against the persisted pre-dispatch intent + job record -> total enqueues == 1.
        # 2. Genuinely uncertain outcome without job record on disk -> retry refuses blind resend -> total enqueues == 0.
        from covey.app import butler_topics as bt

        _, sent, _, run_batch, make_req = self._real_dispatch_harness()
        j1 = self.make_turn("om_r4_gap1", job_id=9310, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 处理写失败恢复", "why": "持久化验证", "targets": ["T407"], "back": True},
        })
        asks.collect(self.gateway, j1, self.ctx)
        k1 = self.lead_wakes[0][1]
        upsert_job_record(self.state, k1, status="running")
        project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k1, full=True)
        rid1 = project_lead.lead_receipt_id("om_r4_gap1")

        with mock.patch.object(project_lead, "record_lead_request_dispatch", side_effect=OSError("模拟写失败")):
            ans1 = run_batch(make_req(k1, 11, "请 T407 处理写失败恢复", rid1))
        self.assertFalse(ans1[0]["ok"])
        self.assertEqual(len(sent), 1)
        ans2 = run_batch(make_req(k1, 12, "请 T407 处理写失败恢复", rid1))
        self.assertFalse(ans2[0]["ok"])
        self.assertIn("未重复派活", ans2[0]["text"])
        self.assertEqual(len(sent), 1)
        upsert_job_record(self.state, k1, status="done")

        # Uncertain outcome with no job record on disk must NEVER blind-resend on retry.
        self.lead_wakes.clear()
        j2 = self.make_turn("om_r4_gap2", job_id=9311, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 处理不确定结果", "why": "不盲重发验证", "targets": ["T407"]},
        })
        asks.collect(self.gateway, j2, self.ctx)
        k2 = self.lead_wakes[0][1]
        upsert_job_record(self.state, k2, status="running")
        project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k2, full=True)
        rid2 = project_lead.lead_receipt_id("om_r4_gap2")

        with mock.patch.object(bt, "topic_send", return_value={"ok": False, "text": "送达未确认", "uncertain": True}):
            ans_u1 = run_batch(make_req(k2, 13, "请 T407 处理不确定结果", rid2))
        self.assertFalse(ans_u1[0]["ok"])
        self.assertEqual(len(sent), 1)
        ans_u2 = run_batch(make_req(k2, 14, "请 T407 处理不确定结果", rid2))
        self.assertFalse(ans_u2[0]["ok"])
        self.assertIn("结果不确定", ans_u2[0]["text"])
        self.assertEqual(len(sent), 1)

    def test_target_moved_after_precheck_blocks_enqueue_and_serializes_with_move_topic(self):
        # Regression for T159 #9055 (test_target_after_check):
        # 1. Moving T407 from A to B after project_topic_send pre-check and before butler_topics.topic_send must
        #    result in 0 enqueues for the old lead.
        # 2. While final enqueue is running inside topic_lock, concurrent move_topic blocks (mutual exclusion) while
        #    projects.lock_records is NOT held (zero record lock held during enqueue/network calls, AGENTS rule 1).
        from covey.app import butler_topics as bt

        app, sent, _, run_batch, make_req = self._real_dispatch_harness()
        j1 = self.make_turn("om_r4_tmove1", job_id=9320, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 校验后迁出验证", "why": "并发迁移", "targets": ["T407"], "back": True},
        })
        asks.collect(self.gateway, j1, self.ctx)
        k1 = self.lead_wakes[0][1]
        upsert_job_record(self.state, k1, status="running")
        project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k1, full=True)
        rid1 = project_lead.lead_receipt_id("om_r4_tmove1")

        orig_send = bt.topic_send

        def move_before_send(env, req):
            project_members.move_topic(self.state, PID_A, PID_B, TOPIC_407, why="校验后迁出")
            return orig_send(env, req)

        with mock.patch.object(bt, "topic_send", side_effect=move_before_send):
            ans = run_batch(make_req(k1, 21, "请 T407 校验后迁出验证", rid1))
        self.assertFalse(ans[0]["ok"])
        self.assertIn("已不在当前专项内", ans[0]["text"])
        self.assertEqual(sent, [])
        upsert_job_record(self.state, k1, status="done")

        # Move T407 back to A and verify concurrent move_topic blocks during enqueue while lock_records stays free.
        project_members.move_topic(self.state, PID_B, PID_A, TOPIC_407, why="迁回 A 测并发互斥")
        self.lead_wakes.clear()
        j2 = self.make_turn("om_r4_tmove2", job_id=9321, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 锁互斥验证", "why": "互斥与无锁网络", "targets": ["T407"]},
        })
        asks.collect(self.gateway, j2, self.ctx)
        k2 = self.lead_wakes[0][1]
        upsert_job_record(self.state, k2, status="running")
        project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k2, full=True)
        rid2 = project_lead.lead_receipt_id("om_r4_tmove2")

        orig_enqueue = app.submission.enqueue_chat_job.side_effect
        move_blocked: list[bool] = []
        record_lock_free: list[bool] = []
        threads: list[threading.Thread] = []

        def enqueue_with_concurrent_move(ctx, content, chat, mid, **opts):
            # Confirm projects.lock_records is NOT held during enqueue_chat_job (AGENTS rule 1).
            def check_record_lock():
                with projects.lock_records(self.state, PID_A):
                    record_lock_free.append(True)

            t_rec = threading.Thread(target=check_record_lock)
            t_rec.start()
            t_rec.join(1.0)
            # Confirm concurrent move_topic IS serialized behind topic_lock during enqueue.
            t_move = threading.Thread(
                target=lambda: project_members.move_topic(self.state, PID_A, PID_B, TOPIC_407, why="并发迁出"),
            )
            threads.append(t_move)
            t_move.start()
            t_move.join(0.25)
            move_blocked.append(t_move.is_alive())
            return orig_enqueue(ctx, content, chat, mid, **opts)

        app.submission.enqueue_chat_job.side_effect = enqueue_with_concurrent_move
        ans2 = run_batch(make_req(k2, 22, "请 T407 锁互斥验证", rid2))
        for t in threads:
            t.join(5.0)
        self.assertTrue(ans2[0]["ok"])
        self.assertEqual(len(sent), 1)
        self.assertEqual(record_lock_free, [True])
        self.assertEqual(move_blocked, [True])
        self.assertEqual(projects.topic_project(self.state, TOPIC_407).id, PID_B)

    def test_steer_uncertain_blocks_retry_idle_and_restart_while_steer_refused_allows_retry(self):
        # Regression for T159 #9071 (test_uncertain & test_idle) + restart reconciliation + explicit SteerRefused:
        # 1. SteerUncertain (reply puts uncertain=True in data) -> retry while running, retry after target turns idle,
        #    and retry after crash/restart reading opened/<call_id>.json ALL keep (steer=1, enqueue=0).
        # 2. Explicit SteerRefused (not delivered) clears submitting -> retry after target turns idle enqueues once.
        from covey.app import butler_topics as bt
        from covey.core.state import write_json

        def run_case(key_name: str, job_num: int, mode: str):
            app, sent, _, run_batch, make_req = self._real_dispatch_harness()
            self.lead_wakes.clear()
            j = self.make_turn(key_name, job_id=job_num, checkpoint={
                asks.LEAD_FIELD: {"ask": f"请 T407 处理补充-{mode}", "why": mode, "targets": ["T407"], "back": True},
            })
            asks.collect(self.gateway, j, self.ctx)
            k = self.lead_wakes[0][1]
            upsert_job_record(self.state, k, status="running")
            project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k, full=True)
            rid = project_lead.lead_receipt_id(key_name)
            running_job = SimpleNamespace(job_id=3000 + job_num, message_id=f"om_run_{mode}")
            fn = app.steering.deliver_steer
            if mode == "refused":
                fn.side_effect = bt.SteerRefused("目标进程明确拒收")
            else:
                fn.side_effect = bt.SteerUncertain("送达未确认")

            seq1, seq2 = job_num * 10 + 1, job_num * 10 + 2
            with mock.patch.object(bt, "live_turn", return_value=running_job):
                ans1 = run_batch(make_req(k, seq1, f"请 T407 处理补充-{mode}", rid))
            self.assertFalse(ans1[0]["ok"])

            if mode == "restart":
                # Simulate crash after butler_topics.topic_send persisted opened/<seq1>.json (with data.uncertain=True)
                # and before settle_lead_request_dispatch promoted submitting -> uncertain.
                rpath = project_lead.inbox_dir(self.state, PID_A) / f"{rid}.json"
                saved = read_object(rpath)
                saved["dispatched"][0]["state"] = "submitting"
                write_json(rpath, saved, ensure_ascii=False, indent=1)

            if mode in ("idle", "restart", "refused"):
                with mock.patch.object(bt, "live_turn", return_value=None):
                    ans2 = run_batch(make_req(k, seq2, f"请 T407 处理补充-{mode}", rid))
            else:
                with mock.patch.object(bt, "live_turn", return_value=running_job):
                    ans2 = run_batch(make_req(k, seq2, f"请 T407 处理补充-{mode}", rid))

            upsert_job_record(self.state, k, status="done")
            return fn.call_count, len(sent), ans2[0]

        st_u, enq_u, ans_u = run_case("om_r5_unc", 9401, "uncertain")
        self.assertEqual((st_u, enq_u), (1, 0))
        self.assertFalse(ans_u["ok"])
        self.assertTrue(project_lead.answer_uncertain(ans_u))

        st_i, enq_i, ans_i = run_case("om_r5_idle", 9402, "idle")
        self.assertEqual((st_i, enq_i), (1, 0))
        self.assertFalse(ans_i["ok"])
        self.assertTrue(project_lead.answer_uncertain(ans_i))

        st_r, enq_r, ans_r = run_case("om_r5_rst", 9403, "restart")
        self.assertEqual((st_r, enq_r), (1, 0))
        self.assertFalse(ans_r["ok"])
        self.assertTrue(project_lead.answer_uncertain(ans_r))

        st_ref, enq_ref, ans_ref = run_case("om_r5_ref", 9404, "refused")
        self.assertEqual((st_ref, enq_ref), (1, 1))
        self.assertTrue(ans_ref["ok"])

    def test_late_dedup_preserves_ids_punctuation_actions_and_prefers_work_id(self):
        # Regression for T159 #9071 (test_review & test_id) + traceable work_id priority:
        # 1. Incremental/action change ("批次甲" -> "批次甲的独立复审") must dispatch separately (2 enqueues).
        # 2. Identifier punctuation ("批次 A-1" -> "批次 A1") must dispatch separately (2 enqueues).
        # 3. Prefix numbers ("第1批" -> "第10批") must dispatch separately (2 enqueues).
        # 4. Explicit traceable work_id: same work_id dedups to 1 enqueue; distinct work_ids ("A-1" vs "A1") enqueue 2.
        from covey.core.butler_requests import Request

        def run_pair(key_name: str, job_num: int, prior_text: str, new_text: str, *,
                     prior_wid: str = "", new_wid: str = ""):
            _, sent, _, run_batch, _ = self._real_dispatch_harness()
            self.lead_wakes.clear()
            ask_payload = {"ask": new_text, "why": "边界核对", "targets": ["T407"], "back": True}
            if new_wid:
                ask_payload["work_id"] = new_wid
            j = self.make_turn(key_name, job_id=job_num, checkpoint={"phase": prior_text, asks.LEAD_FIELD: ask_payload})
            project_loop.after_runner(self.logs.append, self.state, j)
            k1 = f"lead-r5-a-{job_num}"
            upsert_job_record(self.state, k1, status="running", topic_id=LEAD_A, job_id=job_num + 100,
                              message_id=k1, chat_id=CHAT)
            project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k1, full=True)
            args1 = {"thread": "T407", "text": prior_text, **({"work_id": prior_wid} if prior_wid else {})}
            ans1 = run_batch(Request(str(job_num * 10 + 1).zfill(32), "project_topic_send", args1, k1, time.time()))
            self.assertTrue(ans1[0]["ok"])
            upsert_job_record(self.state, k1, status="done")

            asks.collect(self.gateway, j, self.ctx)
            k2 = self.lead_wakes[0][1]
            upsert_job_record(self.state, k2, status="running")
            pack2 = project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k2, full=True)
            self.assertIn(new_text, pack2)
            rid = project_lead.lead_receipt_id(key_name)
            args2 = {"thread": "T407", "text": new_text, "request_id": rid,
                     **({"work_id": new_wid} if new_wid else {})}
            ans2 = run_batch(Request(str(job_num * 10 + 2).zfill(32), "project_topic_send", args2, k2, time.time()))
            upsert_job_record(self.state, k2, status="done")
            return len(sent), ans2[0]

        enq_review, ans_review = run_pair("om_r5_rev", 9411, "请 T407 处理批次甲", "请 T407 处理批次甲的独立复审")
        self.assertEqual(enq_review, 2)
        self.assertTrue(ans_review["ok"])

        enq_id, ans_id = run_pair("om_r5_id", 9412, "请 T407 处理批次 A-1", "请 T407 处理批次 A1")
        self.assertEqual(enq_id, 2)
        self.assertTrue(ans_id["ok"])

        enq_prefix, ans_prefix = run_pair("om_r5_pfx", 9413, "请 T407 处理第1批", "请 T407 处理第10批")
        self.assertEqual(enq_prefix, 2)
        self.assertTrue(ans_prefix["ok"])

        enq_wid_same, ans_wid_same = run_pair(
            "om_r5_widsame", 9414, "先跑 A-1 初轮", "按协调请求执行 A-1 初轮",
            prior_wid="batch:A-1", new_wid="batch:A-1",
        )
        self.assertEqual(enq_wid_same, 1)
        self.assertFalse(ans_wid_same["ok"])

        enq_wid_diff, ans_wid_diff = run_pair(
            "om_r5_widdiff", 9415, "处理批次 A-1", "处理批次 A1",
            prior_wid="batch:A-1", new_wid="batch:A1",
        )
        self.assertEqual(enq_wid_diff, 2)
        self.assertTrue(ans_wid_diff["ok"])

    def test_length_boundaries_199_200_201_240_400_and_long_dispatch_body(self):
        # Regression for T159 #9090 (boundary.py):
        # 1. Requests of 199/200/201/240/400 chars (up to ASK_CHARS=400) with tail constraints must be 100% readable
        #    verbatim in state_pack alongside provenance, targets and late warning, and dedup to 1 enqueue when repeated.
        # 2. Short 15-char request paired with identical 240-char or 2000-char dispatch body dedups to 1 enqueue.
        # 3. Same 240-char or 2000-char prefix with different tail ("末尾ABC" vs "末尾XYZ") dispatches separately (2).
        tail_ok = "末尾约束：仅处理样本Z999且不外推"
        filler = "请 T407 核验以下隔离样本并按序返回结果，样本编号为：" + "、".join(f"X{i:04}" for i in range(400))

        def build_text(length: int, suffix: str) -> str:
            return filler[:length - len(suffix)] + suffix

        def run_case(key_name: str, job_num: int, prior_body: str, ask_text: str, second_body: str, *,
                     why_text: str = "隔离验证边界长度与末尾约束完整保留"):
            _, sent, _, run_batch, make_req = self._real_dispatch_harness()
            self.lead_wakes.clear()
            j = self.make_turn(key_name, job_id=job_num, checkpoint={
                "phase": "请 T407 核验以下隔离样本",
                asks.LEAD_FIELD: {"ask": ask_text, "why": why_text, "targets": ["T407"], "back": True},
            })
            project_loop.after_runner(self.logs.append, self.state, j)
            k1 = f"lead-r6-a-{job_num}"
            upsert_job_record(self.state, k1, status="running", topic_id=LEAD_A, job_id=job_num + 200,
                              message_id=k1, chat_id=CHAT)
            project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k1, full=True)
            ans1 = run_batch(make_req(k1, job_num * 10 + 1, prior_body))
            self.assertTrue(ans1[0]["ok"])
            upsert_job_record(self.state, k1, status="done")

            asks.collect(self.gateway, j, self.ctx)
            k2 = self.lead_wakes[0][1]
            upsert_job_record(self.state, k2, status="running")
            pack2 = project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k2, full=True)
            rid = project_lead.lead_receipt_id(key_name)
            ans2 = run_batch(make_req(k2, job_num * 10 + 2, second_body, rid))
            upsert_job_record(self.state, k2, status="done")
            return len(sent), pack2, ans2[0]

        # 199, 200, 201, 240, 400 chars: full ask + tail constraint readable in state_pack, same dispatch -> 1 enqueue.
        max_why = "边界原因说明：" + "原" * 110  # near WHY_CHARS=120 to stress full receipt length budget
        for idx, length in enumerate((199, 200, 201, 240, 400)):
            body = build_text(length, tail_ok)
            self.assertEqual(len(body), length)
            enq, pack, ans2 = run_case(f"om_r6_len_{length}", 9500 + idx, body, body, body, why_text=max_why)
            self.assertIn(body, pack, f"length={length} ask truncated in state_pack")
            self.assertIn(tail_ok, pack)
            self.assertIn("来自 T415", pack)
            self.assertIn("涉及同专项目标：T407", pack)
            self.assertIn("已办事项勿重复派活", pack)
            self.assertEqual(enq, 1, f"length={length} duplicated enqueue")
            self.assertFalse(ans2["ok"])

        # Short 15-char request paired with identical 240-char and 2000-char dispatch body -> 1 enqueue each.
        for idx, length in enumerate((240, 2000)):
            short_ask = f"请 T407 核验样本-{idx}"
            body = build_text(length, "末尾ABC")
            enq, pack, ans2 = run_case(f"om_r6_short_{length}", 9510 + idx, body, short_ask, body)
            self.assertIn(short_ask, pack)
            self.assertEqual(enq, 1)
            self.assertFalse(ans2["ok"])

        # Same 240-char and 2000-char prefix with DIFFERENT tail ("末尾ABC" vs "末尾XYZ") -> 2 enqueues each!
        for idx, length in enumerate((240, 2000)):
            body_a = build_text(length, "末尾ABC")
            body_b = build_text(length, "末尾XYZ")
            ask_b = body_b if length <= 400 else build_text(400, "末尾XYZ")
            enq, pack, ans2 = run_case(f"om_r6_diff_{length}", 9520 + idx, body_a, ask_b, body_b)
            self.assertIn("末尾XYZ", pack)
            self.assertEqual(enq, 2)
            self.assertTrue(ans2["ok"])

    def test_legacy_dispatched_record_without_work_hash_compatibility(self):
        # Verify backward compatibility for legacy thread_end dispatched entries lacking work_hash:
        # 1. Legacy truncated entry (>=199 chars, no work_hash) recovers full user_text from original job record:
        #    same 240-char body -> deduped (1 enqueue); different tail -> dispatched (2 enqueues).
        # 2. Legacy truncated entry when original job record is unavailable and prefix matches -> refuses blind resend
        #    with uncertain=True (stays 1 enqueue); unrelated prefix -> dispatched (2 enqueues).
        from covey.core.state import write_json
        from covey.core.jobs import job_path

        filler = "请 T407 核验旧记录样本并按序返回结果，编号为：" + "、".join(f"L{i:03}" for i in range(80))
        body_a = filler[:235] + "末尾ABC"
        body_b = filler[:235] + "末尾XYZ"

        def setup_legacy(key_name: str, job_num: int, *, delete_orig_job: bool):
            _, sent, _, run_batch, make_req = self._real_dispatch_harness()
            self.lead_wakes.clear()
            j = self.make_turn(key_name, job_id=job_num, checkpoint={
                "phase": "请 T407 核验旧记录样本",
                asks.LEAD_FIELD: {"ask": f"请 T407 核验旧记录样本-{job_num}", "why": "旧记录兼容", "targets": ["T407"], "back": True},
            })
            project_loop.after_runner(self.logs.append, self.state, j)
            k1 = f"lead-leg-a-{job_num}"
            upsert_job_record(self.state, k1, status="running", topic_id=LEAD_A, job_id=job_num + 300,
                              message_id=k1, chat_id=CHAT)
            te_rows = project_lead.take_receipts(self.state, PID_A, k1)
            te_path = project_lead.inbox_dir(self.state, PID_A) / f"{te_rows[0]['id']}.json"
            self.assertTrue(run_batch(make_req(k1, job_num * 10 + 1, body_a))[0]["ok"])
            upsert_job_record(self.state, k1, status="done")

            # Downgrade the persisted thread_end dispatch row to legacy format (no work_hash, 200-char truncated work_key).
            saved = read_object(te_path)
            row = saved["dispatched"][0]
            orig_mid = row["message_id"]
            row.pop("work_hash", None)
            row.pop("work_len", None)
            row["work_key"] = body_a[:200]
            write_json(te_path, saved, ensure_ascii=False, indent=1)
            if delete_orig_job:
                job_path(self.state, orig_mid).unlink(missing_ok=True)

            asks.collect(self.gateway, j, self.ctx)
            k2 = self.lead_wakes[0][1]
            upsert_job_record(self.state, k2, status="running")
            project_lead.state_pack(self.state, projects.read_record(self.state, PID_A), k2, full=True)
            return sent, run_batch, make_req, k2, project_lead.lead_receipt_id(key_name)

        # 1a. Legacy + original job present + same 240-char body -> deduped (1 enqueue).
        sent1, rb1, mr1, k2_1, rid1 = setup_legacy("om_r6_leg_same", 9531, delete_orig_job=False)
        ans1 = rb1(mr1(k2_1, 95312, body_a, rid1))[0]
        self.assertEqual(len(sent1), 1)
        self.assertFalse(ans1["ok"])
        upsert_job_record(self.state, k2_1, status="done")

        # 1b. Legacy + original job present + different tail -> dispatched (2 enqueues).
        sent2, rb2, mr2, k2_2, rid2 = setup_legacy("om_r6_leg_diff", 9532, delete_orig_job=False)
        ans2 = rb2(mr2(k2_2, 95322, body_b, rid2))[0]
        self.assertEqual(len(sent2), 2)
        self.assertTrue(ans2["ok"])
        upsert_job_record(self.state, k2_2, status="done")

        # 2. Legacy + original job missing + matching prefix -> refuses blind resend as uncertain (1 enqueue).
        sent3, rb3, mr3, k2_3, rid3 = setup_legacy("om_r6_leg_miss", 9533, delete_orig_job=True)
        ans3 = rb3(mr3(k2_3, 95332, body_a, rid3))[0]
        self.assertEqual(len(sent3), 1)
        self.assertFalse(ans3["ok"])
        self.assertTrue(project_lead.answer_uncertain(ans3))
        self.assertIn("疑似截断", ans3["text"])
        upsert_job_record(self.state, k2_3, status="done")

    def test_crash_after_lead_write_before_merge_recovers_to_single_claimable_receipt(self):
        # Regression for T159 #9017 (test_crash): crash between add_receipt and supersede_thread_ends must leave only
        # one claimable receipt both after restart recovery and even if take_receipts runs before recovery.
        j1 = self.make_turn("om_crash_m1", job_id=9070, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 崩溃恢复验证1", "why": "合并前中断", "targets": ["T407"]}
        })
        project_loop.after_runner(self.logs.append, self.state, j1)
        with mock.patch.object(project_lead, "supersede_thread_ends", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                asks.collect(self.gateway, j1, self.ctx)
        # Restart recovery runs collect again: must repair merge BEFORE marking routed_lead.
        asks.collect(self.gateway, j1, self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_crash_m1"))["state"], "routed_lead")
        self.assertEqual(len(project_lead.inbox_items(self.state, PID_A)), 1)
        upsert_job_record(self.state, "lead-crash-1", status="done", topic_id=LEAD_A, job_id=9072,
                          message_id="lead-crash-1", chat_id=CHAT)
        taken1 = project_lead.take_receipts(self.state, PID_A, "lead-crash-1")
        self.assertEqual([x["kind"] for x in taken1], [project_lead.LEAD_REQUEST_KIND])

        # Even if take_receipts runs BEFORE collect restarts, lock-checked self-heal claims only the single lead_request.
        j2 = self.make_turn("om_crash_m2", job_id=9071, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 崩溃恢复验证2", "why": "先领取自愈", "targets": ["T407"]}
        })
        project_loop.after_runner(self.logs.append, self.state, j2)
        with mock.patch.object(project_lead, "supersede_thread_ends", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                asks.collect(self.gateway, j2, self.ctx)
        taken2 = project_lead.take_receipts(self.state, PID_A, "lead-crash-2")
        self.assertEqual([(x["kind"], x["source_job_key"]) for x in taken2], [(project_lead.LEAD_REQUEST_KIND, "om_crash_m2")])

    def test_concurrent_move_during_delivery_and_before_claim_blocks_old_lead(self):
        # Regression for T159 #9017 (test_move): moving source topic out concurrently with _deliver_to_lead must never
        # deliver a lead_request into the old project, and moving out before take_receipts must void any stale request.
        j1 = self.make_turn("om_move_race1", job_id=9080, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 并发迁出验证", "why": "并发测试", "targets": ["T407"]}
        })
        orig_deliver = asks._deliver_to_lead

        def move_then_deliver(*a, **kw):
            project_members.move_topic(self.state, PID_A, PID_B, TOPIC_415, why="并发移去 B")
            return orig_deliver(*a, **kw)

        with mock.patch.object(asks, "_deliver_to_lead", side_effect=move_then_deliver):
            asks.collect(self.gateway, j1, self.ctx)

        self.assertEqual(read_object(asks.record_path(self.state, "om_move_race1"))["state"], "membership_changed")
        self.assertFalse(any(x["kind"] == project_lead.LEAD_REQUEST_KIND for x in project_lead.inbox_items(self.state, PID_A)))
        self.assertEqual(len(self.lead_wakes), 0)

        # Move T415 back to Project A; deliver normally, then move T415 away BEFORE lead claims the receipt.
        project_members.move_topic(self.state, PID_B, PID_A, TOPIC_415, why="迁回 A")
        j2 = self.make_turn("om_move_race2", job_id=9081, ask_project_id=PID_A, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 领取前迁出验证", "why": "消费前复查", "targets": ["T407"]}
        })
        asks.collect(self.gateway, j2, self.ctx)
        self.assertTrue(project_lead.has_lead_request(self.state, PID_A, "om_move_race2"))
        project_members.move_topic(self.state, PID_A, PID_B, TOPIC_415, why="领取前移去 B")
        claimed = project_lead.take_receipts(self.state, PID_A, "lead-after-move")
        self.assertFalse(any(x["kind"] == project_lead.LEAD_REQUEST_KIND for x in claimed))
        self.assertFalse(project_lead.has_lead_request(self.state, PID_A, "om_move_race2"))

    def test_direct_owner_ask_lead_turn_is_not_marked_handed_back_and_member_project_preserved(self):
        # W51 Wave 5 guardrails #1 and #3:
        # 1) Direct owner message in a project member topic triggering T419 ask_lead MUST NOT be marked handed_back,
        #    and neither may an owner answer to a question asked by that direct turn;
        # 2) Only a lead-handed turn (main-<token> from lead topic) in the active project gets handed_back;
        # 3) butler_asks.member_project() keeps bidirectional topic.json <-> project.threads validation and PAUSED routing
        #    while core.projects.active_member() strictly requires ACTIVE state.
        from covey.app import web_collect, web_turns
        from covey.core import butler_opened
        from covey.core.state import write_json

        # Direct owner turn triggering ask_lead -> finishes done, must NOT be marked handed_back.
        direct_job = self.make_turn("om_direct_ask_lead_1", job_id=9101, checkpoint={
            asks.LEAD_FIELD: {"ask": "请 T407 协助检查单测", "why": "需要 T407 补充", "targets": ["T407"]}
        })
        asks.collect(self.gateway, direct_job, self.ctx)
        self.assertTrue(project_lead.has_lead_request(self.state, PID_A, "om_direct_ask_lead_1"))
        direct_rec = find_job_record(self.state, direct_job.message_id)
        self.assertEqual(direct_rec["status"], "done")
        self.assertEqual(web_turns.handed_back(self.state, direct_rec), "")

        # Owner answer to a question asked by that direct turn -> still must NOT be marked handed_back.
        qtok = "a1b2c3d4e5f60708"
        write_json(self.state / "questions" / f"{qtok}.json", {
            "token": qtok, "topic_id": TOPIC_415, "chat_id": CHAT,
            "job_id": 9101, "job_key": direct_job.message_id, "status": "answered",
            "answer_event": "ev_owner_reply",
        })
        ans_mid = f"answer-{qtok}"
        upsert_job_record(self.state, ans_mid, job_id=9102, topic_id=TOPIC_415, chat_id=CHAT, status="done")
        self.assertEqual(web_turns.handed_back(self.state, find_job_record(self.state, ans_mid)), "")

        # Lead-handed turn (main-<token> from LEAD_A) -> finished done, MUST get handed_back via web_turns & Collector.
        lead_job_mid = "lead-wake-9100"
        upsert_job_record(self.state, lead_job_mid, job_id=9100, topic_id=LEAD_A, chat_id=CHAT, status="done")
        req = SimpleNamespace(id="r1")
        tok = butler_opened.request_token(req)
        butler_opened.save(butler_opened.record_path(self.state, req),
                           {"request": "r1", "job_key": lead_job_mid, "chat_id": CHAT, "topic_id": TOPIC_415})
        handed_mid = f"main-{tok}"
        upsert_job_record(self.state, handed_mid, job_id=9103, topic_id=TOPIC_415, chat_id=CHAT,
                          status="done", updated_at="2026-12-19T12:00:00+08:00")
        append_history(topic_file(self.state, TOPIC_415).parent / "history.jsonl", "user", "负责人派活",
                       {"message_id": handed_mid})
        append_history(topic_file(self.state, TOPIC_415).parent / "history.jsonl", "assistant", "已完成派活",
                       {"job_id": 9103})
        handed_rec = find_job_record(self.state, handed_mid)
        expected = f"已交回「{projects.read_record(self.state, PID_A)['name']}」负责人续推，无需你操作"
        self.assertEqual(web_turns.handed_back(self.state, handed_rec), expected)
        collector = web_collect.Collector(self.state)
        self.assertEqual(collector.handed_back(self.state, handed_rec), expected)
        self.assertEqual(collector.handed_back(self.state, direct_rec), "")

        # Guardrail #1: butler_asks.member_project() keeps PAUSED routing and bidirectional threads check,
        # distinct from core.projects.active_member().
        projects.update(self.state, PID_A, lambda d: d.update(state=projects.PAUSED, state_reason=projects.IDLE))
        self.assertIsNotNone(asks.member_project(self.state, TOPIC_415, CHAT))
        self.assertEqual(projects.active_member(self.state, TOPIC_415, CHAT), {})
        # Remove TOPIC_415 from threads while topic.json still points to PID_A -> member_project must reject mismatch.
        projects.update(self.state, PID_A, lambda d: d.update(state=projects.ACTIVE, threads=[TOPIC_407]))
        self.assertIsNone(asks.member_project(self.state, TOPIC_415, CHAT))


if __name__ == "__main__":
    unittest.main()
