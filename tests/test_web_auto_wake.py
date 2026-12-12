"""Topic waiting state & system-triggered turn data contract tests (collector, turn source, sync patches)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.panels import bg_commands, revisits as revisit_panels
from covey.app.web import web_collect, web_sync, web_turns
from covey.core import bg, revisits, turn_source

CHAT = "oc_auto_wake_chat"
TOPIC = "om_auto_wake_topic"
T0 = 1_765_536_000


def _make_bg_cmd(cid: str, label: str, **overrides) -> bg.BgCommand:
    cmd_text = str(overrides.pop("command_text", "python3 run.py"))
    defaults = {
        "id": cid,
        "kind": bg.KIND_MANAGED,
        "label": label,
        "command": tuple(cmd_text.split()),
        "command_text": cmd_text,
        "cwd": "/tmp",
        "log_path": "/tmp/run.log",
        "task_dir": "/tmp",
        "pid": 999999,
        "start_ticks": "12345",
        "boot_id": "boot-1",
        "pgid": 999999,
        "started_at": float(T0),
        "ended_at": None,
        "rc": None,
        "state": bg.STATE_RUNNING,
        "timeout_hook_seconds": 3600,
        "hook_count": 0,
        "last_hook_at": None,
        "hook_due_at": None,
    }
    defaults.update(overrides)
    return bg.BgCommand(**defaults)


class AutoWakeTurnTest(unittest.TestCase):
    def test_auto_wake_of_covers_deterministic_kinds_and_omits_lead_wake(self):
        bg_exit = web_turns.auto_wake_of(
            "bridge_wake",
            "bg-wake-20261212-bg-102a3e-1765532000",
            "[Bridge 叫醒] 这个话题起的长命令有结束的了：\n"
            "- 同卷恢复续跑（bg-102a3e）；退出码 0；日志：/srv/work/project/runs/demo/run.log\n"
            "先看日志末尾判断结果，再决定下一步。",
        )
        self.assertIsNotNone(bg_exit)
        self.assertEqual(bg_exit["kind"], "bg_exit")
        self.assertIn("同卷恢复续跑", bg_exit["summary"])
        self.assertNotIn("/srv/work/", bg_exit["detail"])
        self.assertNotIn("先看日志末尾判断结果", bg_exit["detail"])

        bg_timeout = web_turns.auto_wake_of(
            "bridge_wake",
            "bg-wake-20261212-bg-102a3e-hook1",
            "[Bridge 叫醒] 这个话题起的长命令已超时未结束：\n"
            "- 同卷恢复续跑（bg-102a3e）；已跑 1 小时\n"
            "请检查进程状态和日志活跃度。",
        )
        self.assertEqual(bg_timeout["kind"], "bg_timeout")
        self.assertIn("同卷恢复续跑", bg_timeout["summary"])
        self.assertNotIn("请检查进程状态和日志活跃度", bg_timeout["detail"])

        revisit_check = web_turns.auto_wake_of(
            "bridge_wake",
            "revisit-20261212-2a03bca5",
            "[Bridge 叫醒] 你约的条件满足了，提前回来看：CI 门禁全绿\n先看现在的状态，照常回复。还要接着等，就再写 revisit。",
        )
        self.assertEqual(revisit_check["kind"], "revisit_check")
        self.assertIn("CI 门禁全绿", revisit_check["summary"])
        self.assertNotIn("先看现在的状态", revisit_check["detail"])

        revisit_due = web_turns.auto_wake_of(
            "bridge_wake",
            "revisit-20261212-21e2b943",
            "[Bridge 叫醒] 到了上一轮约定的回看时间，要看的是：合并队列状态\n先看现在的状态。",
        )
        self.assertEqual(revisit_due["kind"], "revisit_due")
        self.assertIn("合并队列状态", revisit_due["summary"])

        sched = web_turns.auto_wake_of(
            "schedule",
            "sched-cc48dd25-1",
            "⏰ 周期任务「每日巡检」到点触发\n检查线上健康与慢查询",
        )
        self.assertEqual(sched["kind"], "schedule")
        self.assertIn("每日巡检", sched["summary"])

        # 负责人自醒轮沿用原有「同步进展」锚点，不下发 lead_wake
        self.assertIsNone(web_turns.auto_wake_of("wake", "lead-123", "负责人按巡检同步进展"))
        self.assertIsNone(web_turns.auto_wake_of("", "om_user_1", "请继续排查"))

    def test_auto_wake_of_real_bg_wake_text_stops_at_next_section_and_counts_overflow(self):
        ended_one = _make_bg_cmd(
            "bg-102a3e",
            "同卷恢复续跑",
            state=bg.STATE_EXITED,
            rc=0,
            ended_at=float(T0 + 600),
            log_path="/srv/work/runs/a.log",
        )
        still_running = _make_bg_cmd(
            "bg-204b5f",
            "编译卷复测",
            state=bg.STATE_RUNNING,
            log_path="/srv/work/runs/b.log",
        )
        text = bg_commands.wake_text([ended_one], running_items=[still_running], now=float(T0 + 600))
        parsed = web_turns.auto_wake_of("bridge_wake", "bg-wake-20261212-1", text)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["kind"], "bg_exit")
        self.assertIn("同卷恢复续跑", parsed["summary"])
        self.assertNotIn("等 2 条", parsed["summary"])
        self.assertNotIn("先看日志末尾判断结果", parsed["detail"])
        self.assertNotIn("叫醒", parsed["detail"])
        self.assertNotIn("/srv/work/", parsed["detail"])

        # 超出 MAX_WAKE_ITEMS 时应把“还有 N 条…”计入总数，不把提示行当命令名
        many_ended = [
            _make_bg_cmd(
                f"bg-00000{i}",
                f"任务{i}",
                state=bg.STATE_EXITED,
                rc=0,
                ended_at=float(T0 + 600 + i),
            )
            for i in range(bg_commands.MAX_WAKE_ITEMS + 2)
        ]
        many_text = bg_commands.wake_text(many_ended, running_items=[still_running], now=float(T0 + 700))
        many_parsed = web_turns.auto_wake_of("bridge_wake", "bg-wake-20261212-2", many_text)
        self.assertEqual(many_parsed["kind"], "bg_exit")
        self.assertIn(f"等 {len(many_ended)} 条", many_parsed["summary"])

        # 超时提醒模板同样不应误计入仍在运行列表，也不泄露模型指令句
        timed_out = _make_bg_cmd(
            "bg-309c7d",
            "长评测回归",
            state=bg.STATE_RUNNING,
            hook_count=1,
            last_hook_at=float(T0 + 3600),
        )
        timeout_text = bg_commands.wake_text([], running_items=[still_running], now=float(T0 + 3600), timed_out_items=[timed_out])
        timeout_parsed = web_turns.auto_wake_of("bridge_wake", "bg-wake-20261212-hook1", timeout_text)
        self.assertEqual(timeout_parsed["kind"], "bg_timeout")
        self.assertIn("长评测回归", timeout_parsed["summary"])
        self.assertNotIn("等 2 条", timeout_parsed["summary"])
        self.assertNotIn("请检查进程状态和日志活跃度", timeout_parsed["detail"])

    def test_auto_wake_of_filters_real_revisit_prompt_tails(self):
        met_text = revisit_panels.WAKE_MET.format(
            look="盯合并门禁",
            command="curl -fsS http://127.0.0.1/status",
            said="ready",
        )
        met = web_turns.auto_wake_of("bridge_wake", "revisit-20261212-met", met_text)
        self.assertEqual(met["kind"], "revisit_check")
        self.assertEqual(met["summary"], "盯合并门禁")
        self.assertNotIn("先看现在的状态", met["detail"])
        self.assertNotIn("再写 revisit", met["detail"])
        self.assertIn("ready", met["detail"])

        err_text = revisit_panels.WAKE_ERROR.format(
            look="盯远端构建",
            command="curl -fsS http://127.0.0.1/build",
            said="退出码 22",
        )
        err = web_turns.auto_wake_of("bridge_wake", "revisit-20261212-err", err_text)
        self.assertEqual(err["kind"], "revisit_check")
        self.assertEqual(err["summary"], "盯远端构建")
        self.assertNotIn("叫醒", err["detail"])
        self.assertNotIn("多半是命令写错了", err["detail"])
        self.assertNotIn("先看现在的状态", err["detail"])

        due_last = revisit_panels.WAKE.format(look="检查发布队列") + revisit_panels.LAST.format(n=3)
        due = web_turns.auto_wake_of("bridge_wake", "revisit-20261212-due", due_last)
        self.assertEqual(due["kind"], "revisit_due")
        self.assertEqual(due["summary"], "检查发布队列")
        self.assertNotIn("先看现在的状态", due["detail"])
        self.assertNotIn("这是连续自动回看的第", due["detail"])
        self.assertNotIn("照常回复用户现在的状态", due["detail"])

    def test_put_source_writes_and_clears_auto_wake(self):
        turn = {"role": "agent", "body": "已完成核对"}
        job = {
            "message_id": "bg-wake-20261212-bg-3100f4-1765531000",
            "turn_source": {"kind": "bridge_wake"},
        }
        web_turns.put_source(
            turn,
            job,
            trigger_text="[Bridge 叫醒] 这个话题起的长命令有结束的了：\n- 编译卷复测（bg-3100f4）；退出码 0",
        )
        self.assertEqual(turn["source"], "bridge_wake")
        self.assertTrue(turn["auto"])
        self.assertEqual(turn["auto_wake"]["kind"], "bg_exit")
        self.assertIn("编译卷复测", turn["auto_wake"]["summary"])

        web_turns.put_source(turn, {"message_id": "om_plain_1"})
        self.assertNotIn("auto_wake", turn)
        self.assertNotIn("source", turn)


class AutoWakeCollectorTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_revisit_cancel_is_in_k5_patches(self):
        self.assertIn("revisit_cancel", web_sync.PATCHES)

    def test_later_and_drafts_preserves_4_key_simple_revisit_and_adds_check_details(self):
        simple_rec = revisits.armed(TOPIC, CHAT, {"minutes": 30, "look": "简单定时回看"}, by="job", round_=1, now=T0)
        with mock.patch.object(revisits, "enabled", return_value=True), \
                mock.patch.object(revisits, "read", return_value=simple_rec), \
                mock.patch.object(web_collect.revisit_rules, "may_revisit", return_value=True), \
                mock.patch.object(web_collect.owner_send, "enabled", return_value=False):
            simple = web_collect.later_and_drafts(self.state, TOPIC)
        self.assertEqual(set(simple["revisit"].keys()), {"at", "what", "set_at", "running"})

        cond_rec = {
            "state": revisits.PENDING,
            "chat_id": CHAT,
            "due_at": T0 + 3600,
            "set_at": T0 + 10,
            "look": "盯合并门禁",
            "round": 2,
            "note": "等待外部门禁返回 0",
            "check": {
                "run": ["curl", "-fsS", "http://127.0.0.1/health"],
                "every": 5,
                "when": "ok",
                "next_at": T0 + 310,
                "runs": 7,
                "errors": 1,
                "last": {"at": T0 + 100, "found": "not", "said": "still running"},
            },
            "hit": {"at": T0 + 200, "why": "met", "said": "ready"},
        }
        with mock.patch.object(revisits, "enabled", return_value=True), \
                mock.patch.object(revisits, "read", return_value=cond_rec), \
                mock.patch.object(web_collect.revisit_rules, "may_revisit", return_value=True), \
                mock.patch.object(web_collect.owner_send, "enabled", return_value=False):
            cond = web_collect.later_and_drafts(self.state, TOPIC)
        rev = cond["revisit"]
        self.assertEqual(rev["round"], 2)
        self.assertEqual(rev["note"], "等待外部门禁返回 0")
        self.assertEqual(rev["check"]["every"], 5)
        self.assertEqual(rev["check"]["when"], "ok")
        self.assertEqual(rev["check"]["runs"], 7)
        self.assertEqual(rev["check"]["errors"], 1)
        self.assertIn("curl -fsS", rev["check"]["run_text"])
        self.assertEqual(rev["check"]["last"]["found"], "not")
        self.assertEqual(rev["check"]["last"]["said"], "still running")
        self.assertEqual(rev["hit"]["why"], "met")
        self.assertEqual(rev["hit"]["said"], "ready")

    def test_secrets_are_scrubbed_in_auto_wake_revisit_and_bg_commands(self):
        # 拼接构造假测试凭据，避免测试文件本身触发 privacy_check 的字面量令牌规则
        secret_sk = "sk" + "-secret1234567890abcdef"
        secret_tok = "tok_" + "very_secret_987654"
        secret_jwt = ".".join(("eyJ" + "hbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0NTYifQ", "sig123456"))
        secret_bearer = "Bearer " + secret_jwt

        # 1. auto_wake detail & summary
        w = web_turns.auto_wake_of(
            "bridge_wake",
            "revisit-20261212-sec",
            f"[Bridge 叫醒] 你约的条件满足了，提前回来看：拉接口\n"
            f"检查命令：curl -fsS https://api.example.com/status?token={secret_tok}\n"
            f"最近输出：Authorization: {secret_bearer} key={secret_sk}",
        )
        self.assertNotIn(secret_sk, w["detail"])
        self.assertNotIn(secret_tok, w["detail"])
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", w["detail"])
        self.assertIn("[已隐藏]", w["detail"])

        # 2. later_and_drafts revisit check.run_text / last.said / hit.said
        cond_rec = {
            "state": revisits.PENDING,
            "chat_id": CHAT,
            "due_at": T0 + 3600,
            "set_at": T0 + 10,
            "look": "检查接口",
            "check": {
                "run": ["curl", "-fsS", f"https://api.example.com/v1?token={secret_tok}", "-H", f"Authorization: {secret_bearer}"],
                "every": 5,
                "when": "ok",
                "runs": 1,
                "errors": 0,
                "last": {"at": T0 + 100, "found": "not", "said": f"api_key={secret_sk}"},
            },
            "hit": {"at": T0 + 200, "why": "met", "said": f"Bearer {secret_sk}"},
        }
        with mock.patch.object(revisits, "enabled", return_value=True), \
                mock.patch.object(revisits, "read", return_value=cond_rec), \
                mock.patch.object(web_collect.revisit_rules, "may_revisit", return_value=True), \
                mock.patch.object(web_collect.owner_send, "enabled", return_value=False):
            out = web_collect.later_and_drafts(self.state, TOPIC)
        rev = out["revisit"]
        self.assertNotIn(secret_tok, rev["check"]["run_text"])
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", rev["check"]["run_text"])
        self.assertNotIn(secret_sk, rev["check"]["last"]["said"])
        self.assertNotIn(secret_sk, rev["hit"]["said"])
        self.assertIn("[已隐藏]", rev["check"]["run_text"])

        # 3. bg_commands_of command text
        log_path = self.state / "secret.log"
        log_path.write_text("ok\n", encoding="utf-8")
        cmd = _make_bg_cmd(
            "bg-99aabb",
            "带密钥命令",
            command_text=f"python3 run.py --api-key {secret_sk} --url https://host/x?token={secret_tok}",
            log_path=str(log_path),
        )
        record = bg.TopicBgRecord(topic_id=TOPIC, chat_id=CHAT, items=(cmd,), updated_at=float(T0))
        bg_path = bg.topic_path(self.state, TOPIC)
        bg_path.parent.mkdir(parents=True, exist_ok=True)
        bg_path.write_text(json.dumps(record.to_dict(), ensure_ascii=False), encoding="utf-8")
        items = web_collect.bg_commands_of(self.state, TOPIC, now=float(T0 + 60))
        self.assertEqual(len(items), 1)
        self.assertNotIn(secret_sk, items[0]["command"])
        self.assertNotIn(secret_tok, items[0]["command"])
        self.assertIn("[已隐藏]", items[0]["command"])

    def test_bg_commands_of_exposes_timeout_hook_when_set(self):
        log_path = self.state / "cmd.log"
        log_path.write_text("line1\n", encoding="utf-8")
        cmd = _make_bg_cmd(
            "bg-102a3e",
            "同卷恢复续跑",
            log_path=str(log_path),
            timeout_hook_seconds=3600,
            hook_count=2,
            last_hook_at=float(T0 + 3600),
            hook_due_at=float(T0 + 7200),
        )
        record = bg.TopicBgRecord(topic_id=TOPIC, chat_id=CHAT, items=(cmd,), updated_at=float(T0))
        bg_path = bg.topic_path(self.state, TOPIC)
        bg_path.parent.mkdir(parents=True, exist_ok=True)
        bg_path.write_text(json.dumps(record.to_dict(), ensure_ascii=False), encoding="utf-8")

        items = web_collect.bg_commands_of(self.state, TOPIC, now=float(T0 + 4000))
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["timeout_hook_seconds"], 3600)
        self.assertEqual(item["hook_count"], 2)
        self.assertEqual(item["last_hook_at"], round(T0 + 3600))
        self.assertEqual(item["hook_due_at"], round(T0 + 7200))

    def test_bound_schedules_index_and_collector_cache(self):
        records = {
            "cc48dd25": {
                "id": "cc48dd25",
                "chat_id": CHAT,
                "title": "直接指定话题巡检",
                "enabled": True,
                "rule": {"every": "day", "at": "09:00"},
                "next_at": T0 + 3600,
                "target": {"kind": "topic", "topic_id": TOPIC},
            },
            "ebb47178": {
                "id": "ebb47178",
                "chat_id": CHAT,
                "title": "经管家触发的巡检",
                "enabled": True,
                "rule": {"every": "day", "at": "18:00"},
                "next_at": T0 + 7200,
                "current": {"topic_id": "om_butler", "message": "sched-msg-42"},
                "runs": [],
            },
            "11223344": {
                "id": "11223344",
                "chat_id": CHAT,
                "title": "毫不相干的巡检",
                "enabled": True,
                "rule": {"every": "day", "at": "12:00"},
                "target": {"kind": "topic", "topic_id": "om_other"},
                "current": {"topic_id": "om_other", "message": "sched-msg-99"},
            },
        }
        job_records = [
            {
                "job_id": 77,
                "topic_id": TOPIC,
                "chat_id": CHAT,
                "status": "running",
                "turn_source": {"kind": "schedule", "origin": {"message_id": "sched-msg-42"}},
            }
        ]
        unindexed = web_collect.bound_schedules_of(records, TOPIC, job_records, CHAT)
        idx = web_collect.index_schedules(records)
        indexed = web_collect.bound_schedules_of(records, TOPIC, job_records, CHAT, index=idx)
        self.assertEqual(indexed, unindexed)
        self.assertEqual([b["id"] for b in indexed], ["cc48dd25", "ebb47178"])
        self.assertTrue(indexed[1].get("running"))
        self.assertEqual(indexed[0]["title"], "直接指定话题巡检")
        self.assertIn("09:00", indexed[0]["rule_text"])

        collector = web_collect.Collector(SimpleNamespace(state_dir=self.state))
        collector.schedule_records = records
        first = collector._bound_schedules(TOPIC, job_records, CHAT)
        second = collector._bound_schedules(TOPIC, job_records, CHAT)
        self.assertIs(first, second)

    def test_tail_turn_does_not_steal_unkeyed_user_row_when_target_mid_is_set(self):
        collector = web_collect.Collector(SimpleNamespace(state_dir=self.state))
        collector.room = SimpleNamespace(relayed_at=lambda _r: None, origin_of=lambda _r: None)
        collector.room_fields = lambda *a, **kw: None
        collector.mark_collab = lambda *a, **kw: None

        failed_job = {
            "job_id": 88,
            "message_id": "revisit-20261212-missing",
            "status": "failed",
            "status_message": "工具超时",
            "updated_at": T0 + 50,
            "turn_source": {"kind": turn_source.BRIDGE_WAKE},
        }
        unrelated_unkeyed_row = {
            "role": "user",
            "content": "[Bridge 叫醒] 到了上一轮约定的回看时间，要看的是：完全不相关的旧消息",
        }
        ctx = SimpleNamespace(
            state=self.state,
            topic=TOPIC,
            now=float(T0 + 60),
            butler=False,
            project=None,
            live_record=None,
            live_checkpoint=None,
            latest=failed_job,
            records=[failed_job],
            hidden=set(),
            form=None,
        )
        turn = collector._tail_turn(ctx, 2, None, [unrelated_unkeyed_row], None)
        self.assertIsNotNone(turn)
        self.assertNotIn("完全不相关的旧消息", json.dumps(turn.get("auto_wake") or {}, ensure_ascii=False))

        # 当 target_mid 与最后一条 user 都没有 message_id 时，仍允许按旧无键记录回退
        unkeyed_job = {
            "job_id": 89,
            "message_id": "",
            "status": "failed",
            "status_message": "工具超时",
            "updated_at": T0 + 50,
            "turn_source": {"kind": turn_source.BRIDGE_WAKE},
        }
        ctx_unkeyed = SimpleNamespace(**{**ctx.__dict__, "latest": unkeyed_job, "records": [unkeyed_job]})
        turn2 = collector._tail_turn(ctx_unkeyed, 2, None, [unrelated_unkeyed_row], None)
        self.assertEqual(turn2["auto_wake"]["kind"], "revisit_due")
        self.assertIn("完全不相关的旧消息", turn2["auto_wake"]["summary"])

    def test_topic_turns_propagates_auto_wake_to_agent_turn(self):
        msg_id = "bg-wake-20261212-bg-102a3e-1765532000"
        trigger_text = (
            "[Bridge 叫醒] 这个话题起的长命令有结束的了：\n"
            "- 同卷恢复续跑（bg-102a3e）；退出码 0\n"
            "先看日志末尾判断结果。"
        )
        job = {"job_id": 91, "message_id": msg_id, "turn_source": {"kind": "bridge_wake"}}
        trigger_turn = {"role": "owner", "body": trigger_text}
        web_turns.put_source(trigger_turn, job, message_id=msg_id, trigger_text=trigger_text)
        agent_turn = {"role": "agent", "body": "已核对 20 份答卷，全部通过。"}
        web_turns.put_source(agent_turn, job, message_id=msg_id, trigger_text=trigger_text)
        self.assertEqual(trigger_turn["auto_wake"]["kind"], "bg_exit")
        self.assertEqual(agent_turn["auto_wake"]["kind"], "bg_exit")
        self.assertIn("同卷恢复续跑", agent_turn["auto_wake"]["summary"])
        self.assertNotIn("先看日志末尾判断结果", agent_turn["auto_wake"]["detail"])


if __name__ == "__main__":
    unittest.main()
