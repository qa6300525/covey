"""Tests for scripts/reply_taste_stats.py."""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("reply_taste_stats_script", REPO / "scripts" / "reply_taste_stats.py")
stats = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stats)


class ReplyTasteStatsTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.state)
        (self.state / "jobs").mkdir()

    def write_job(self, name: str, **fields):
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        row = {"job_id": 1, "status": "done", "created_at": now_iso, "model": "claude-opus", "topic_id": "t1", **fields}
        (self.state / "jobs" / f"{name}.json").write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")

    def test_aggregates_roles_models_and_ai_taste_patterns(self):
        chat_id = "oc_test_owner_dm"
        butler_slot0 = hashlib.sha256(f"main-thread\x00{chat_id}".encode()).hexdigest()[0:32]
        butler_track1 = hashlib.sha256(f"main-thread-track\x001\x00{chat_id}".encode()).hexdigest()[0:32]
        lead_tid = hashlib.sha256(f"project-lead\x00p1\x00{chat_id}".encode()).hexdigest()[0:32]
        proj_dir = self.state / "projects"
        proj_dir.mkdir(parents=True)
        (proj_dir / "p1.json").write_text(json.dumps({"id": "p1", "lead_topic_id": lead_tid}), encoding="utf-8")

        self.write_job("j1", topic_id=butler_slot0, chat_id=chat_id, user_text="帮我看下报错",
                       final_text="已经查完，接口返回 500 是因为配置缺了 timeout。")
        self.write_job("j1b", topic_id=butler_track1, chat_id=chat_id, user_text="再看下磁盘",
                       final_text="磁盘还有 120 GB 可用。")
        self.write_job("j2", topic_id=lead_tid, chat_id=chat_id, message_id="lead-p1-2", model="gemini-neon",
                       turn_source={"v": 1, "kind": "wake", "origin": {}}, user_text="汇报一下进展",
                       final_text="- **核心结论**：本轮已收口闭环（原因一）（原因二）（原因三）（原因四）。请主人确认，已按规则执行。")
        self.write_job("j2_owner", topic_id=lead_tid, chat_id=chat_id, message_id="lead-p1-3", model="gemini-neon",
                       owner_present=True, turn_source={"v": 1, "kind": "wake", "origin": {}},
                       user_text="先停一下", final_text="已经停掉当前步骤。")
        self.write_job("j2_origin", topic_id=lead_tid, chat_id=chat_id, message_id="lead-p1-4", model="gemini-neon",
                       turn_source={"v": 1, "kind": "wake", "origin": {"message_id": "om_1"}},
                       user_text="按方案 B 推进", final_text="已派 T12 按方案 B 做。")
        long_en = ("This patch introduces structured validation across every worker ingress point "
                   "so malformed configuration entries are rejected immediately before dispatch "
                   "instead of failing silently deep inside the task runner loop, and adds full "
                   "regression coverage for boundary parsing across all supported adapters.")
        self.write_job("j3", topic_id="aa" * 32, chat_id=chat_id, model="gpt-5", user_text="这次改动做了什么？",
                       final_text=long_en)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = stats.main(["--state", str(self.state), "--days", "7", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        ov = data["overall"]
        self.assertEqual(ov["replies"], 6)
        self.assertEqual(ov["jargon_pct"], 16.7)
        self.assertEqual(ov["bold_list_pct"], 16.7)
        self.assertEqual(ov["bookkeeping_pct"], 16.7)
        self.assertEqual(ov["multi_paren_pct"], 16.7)
        self.assertEqual(ov["old_address_pct"], 16.7)
        self.assertEqual(ov["english_drift_pct"], 16.7)
        self.assertEqual(ov["long_para_pct"], 16.7)
        self.assertEqual(ov["long_item_pct"], 0.0)
        self.assertEqual(ov["details_pct"], 0.0)
        self.assertEqual(ov["raw_path_sha_pct"], 0.0)
        self.assertEqual(data["by_role"]["butler"]["replies"], 2)
        self.assertEqual(data["by_role"]["butler"]["jargon_pct"], 0.0)
        self.assertEqual(data["by_role"]["lead"]["replies"], 2)
        self.assertEqual(data["by_role"]["lead_wake"]["replies"], 1)
        self.assertEqual(data["by_role"]["lead_wake"]["jargon_pct"], 100.0)
        self.assertEqual(data["by_role"]["topic"]["replies"], 1)

        text_out = io.StringIO()
        with contextlib.redirect_stdout(text_out):
            code = stats.main(["--state", str(self.state), "--days", "7"])
        self.assertEqual(code, 0)
        self.assertIn("近 7 天回复 AI 味观测基线", text_out.getvalue())
        self.assertIn("硬译=", text_out.getvalue())
        self.assertIn("长段=", text_out.getvalue())
        self.assertIn("折叠=", text_out.getvalue())

    def test_detects_calque_and_stiff_two_char_jargon_without_false_positives(self):
        stiff = ("阶段 1 快闸已推进到 123 / 180，整体运行平稳。\n"
                 "- 网关累计 9,707 次 HTTP 200 零报错；此前 2 次网络闪断已重跑，另有 1 路纯重构臂超时。\n"
                 "- 按已落盘快照看，三臂的召回阻断分别为 3/17、5/17、2/17；到点还没完我会 20:06 兜底回来看。")
        plain = ("第一轮快测已经跑到 123 / 180，剩下的还在正常跑。\n\n"
                 "- 网关 9,707 次请求都没有报错；中途沙箱网络断了 2 次，已经自动重跑，另外纯重构那组有 1 条超时。\n"
                 "- 从已经存好的 123 条结果看，三组方案被拦下来的情况分别是 3/17、5/17、2/17；到 20:06 如果还没结束我会再回来看一次。\n"
                 "- 机械臂测试和 `gate1.done.json` 文件里的 `arm` 参数不算问题。")
        m_stiff = stats.measure_reply({"user_text": "看下进度", "final_text": stiff})
        m_plain = stats.measure_reply({"user_text": "看下进度", "final_text": plain})
        self.assertTrue(m_stiff["calque"])
        self.assertFalse(m_plain["calque"])
        self.assertFalse(m_plain["jargon"])
        self.assertFalse(m_plain["bold_list"])
        self.assertFalse(m_plain["long_para"])

    def test_measures_readability_indicators(self):
        self.write_job(
            "r1",
            user_text="汇报一下预检结果",
            final_text=(
                "预检通过。\n\n"
                "- " + "这是一条超过八十个字符的很长列表项用来验证列表项长度统计是否按预期工作。" * 3 + "\n\n"
                "输出在 `/data/workspace/misc/runs/20261204-demo-9532bac7/r1-ff-precheck/`，"
                "提交号 d7b8355352062ae8df3b66f042a5facd7d97d325。\n\n"
                "<details><summary>明细</summary>\nok\n</details>"
            ),
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = stats.main(["--state", str(self.state), "--days", "7", "--json"])
        self.assertEqual(code, 0)
        ov = json.loads(out.getvalue())["overall"]
        self.assertEqual(ov["long_item_pct"], 100.0)
        self.assertEqual(ov["details_pct"], 100.0)
        self.assertEqual(ov["raw_path_sha_pct"], 100.0)

    def test_distinguishes_hollow_bold_labels_and_tracks_flat_long_and_glued_headings(self):
        hollow = "- **核心结论**：今天改完了。"
        key_sentence = (
            "结论一句话。\n\n"
            "### 原因\n"
            "- **核心原因：上传命中 HTTP 426 后流水线静默取消，但远程构图轮询完全不响应取消信号。**\n"
            "- **防线一已合入主干（MR !194 / `7206ea6`）**：致命错误置位取消前立刻记 ERROR 日志。"
        )
        flat_wall = (
            "这是一段很长的纯文本回复，里面没有任何加粗也没有任何标题，"
            "用户扫过去只能看到一片同一字重的灰字，必须逐字从头读到尾才能找到重点。"
        ) * 5
        glued = (
            "结论。\n\n"
            "一、为什么卡住\n"
            "- 触发源：命中 426 强制升级。\n"
            "二、后续如何避免\n"
            "- 防线一：已合入主干。"
        )
        self.assertTrue(stats.measure_text(hollow)["bold_list"])
        m_key = stats.measure_text(key_sentence)
        self.assertFalse(m_key["bold_list"])
        self.assertFalse(m_key["flat_long"])
        self.assertFalse(m_key["glued_heading"])
        m_flat = stats.measure_text(flat_wall)
        self.assertTrue(m_flat["flat_long"])
        m_glued = stats.measure_text(glued)
        self.assertTrue(m_glued["glued_heading"])

    def test_detects_cr_calques_and_scans_projects_and_git_commits(self):
        import subprocess

        cr_samples = [
            "补齐外置机队护栏并同步单测",
            "完成单机边车首验与压测记录",
            "按 0 节点待命口径更新说明文档",
            "推理机默认边车透传至网关",
            "修复 solo_reattach 刚完成时的 2 分钟幽灵背离与幽灵缺口",
            "节点未删除时误判成机器原地卡死",
            "新增单测覆盖新鲜隔离与混合背离场景",
        ]
        for sample in cr_samples:
            terms = stats.match_terms(sample)
            self.assertTrue(terms["calque"] or terms["jargon"], sample)

        plain_cr = (
            "为外部实例配置补充防误扩缩限制，完成单机 sidecar 首次验证并按 0 节点待命写清启动方式；"
            "sidecar 直接转发 OpenAI 请求，修掉刚重新接入时 2 分钟的误报差异、节点卡在原处没反应误判，"
            "以及调和器刚隔离节点时被重复告警的问题。"
        )
        plain_terms = stats.match_terms(plain_cr)
        self.assertEqual(plain_terms["calque"], [])
        self.assertEqual(plain_terms["jargon"], [])

        proj_dir = self.state / "projects"
        (proj_dir / "p1").mkdir(parents=True)
        (proj_dir / "p1.json").write_text(json.dumps({
            "id": "p1",
            "goal": "初始摸底需求并做全量收口",
            "lead_goal": {"text": "完成单机边车首验", "at": 1.0, "job": "lead-p1-1"},
            "lead_background": {"text": "沿用此前外置机队护栏记录", "at": 1.0, "job": "lead-p1-1"},
            "checklist": {"items": [{"title": "0 节点待命口径", "criterion": "验证通过", "gap": ""}]},
            "actions": {"items": [{"title": "外置机队护栏", "note": "已更新"}]},
            "notes": [{"text": "普通说明，没有问题"}],
        }, ensure_ascii=False), encoding="utf-8")
        # p2: initial goal identical to lead_goal.text (must deduplicate to 1); p3: only initial goal, no lead_goal.
        (proj_dir / "p2.json").write_text(json.dumps({
            "id": "p2",
            "goal": "清理页面冗余文案",
            "lead_goal": {"text": "清理页面冗余文案", "at": 1.0, "job": "lead-p2-1"},
        }, ensure_ascii=False), encoding="utf-8")
        (proj_dir / "p3.json").write_text(json.dumps({
            "id": "p3",
            "goal": "仅含初始目标的普通专项",
        }, ensure_ascii=False), encoding="utf-8")
        (proj_dir / "p1" / "decisions.jsonl").write_text(
            "\n".join([
                json.dumps({"v": 1, "op": "add", "id": "d1", "title": "是否按单机边车首验推进？", "text": "答：是"},
                           ensure_ascii=False),
                json.dumps({"v": 1, "op": "add", "id": "d2", "title": "已作废的兜底方案", "text": "答：否"},
                           ensure_ascii=False),
                json.dumps({"v": 1, "op": "set", "id": "d2", "fields": {"status": "void"}}, ensure_ascii=False),
                json.dumps({"v": 1, "op": "add", "id": "d3", "title": "已压平的收口旧决定", "text": "答：旧",
                            "status": "done"}, ensure_ascii=False),
                json.dumps({"v": 1, "op": "add", "id": "d4", "title": "先停用后恢复的普通决定", "text": "答：恢复"},
                           ensure_ascii=False),
                json.dumps({"v": 1, "op": "set", "id": "d4", "fields": {"status": "done"}}, ensure_ascii=False),
                json.dumps({"v": 1, "op": "set", "id": "d4", "fields": {"status": "active"}}, ensure_ascii=False),
                json.dumps({"v": 1, "op": "add", "id": "d5", "title": "待改写的普通决定", "text": "答：普通"},
                           ensure_ascii=False),
                json.dumps({"v": 1, "op": "set", "id": "d5",
                            "fields": {"title": "改写后的外置机队护栏决定", "text": "答：按外置机队护栏执行"}},
                           ensure_ascii=False),
            ]) + "\n",
            encoding="utf-8",
        )
        (proj_dir / "p1" / "memory.json").write_text(
            json.dumps({"schema_version": 1, "entries": [
                {"id": "m1", "deleted": 0, "kind": "constraint", "text": "节点异常要兜底落盘"},
                {"id": "m2", "deleted": 0, "kind": "constraint", "text": "已被替代的旧闭环规矩"},
                {"id": "m3", "deleted": 0, "kind": "style", "text": "只报完成"},
                {"id": "m4", "deleted": 0, "kind": "constraint", "text": "清晰直白的普通规矩"},
            ]}, ensure_ascii=False),
            encoding="utf-8",
        )
        (proj_dir / "p1" / "memory-meta.json").write_text(
            json.dumps({"schema_version": 1, "entries": {
                "m2": {"valid": "superseded"},
            }}, ensure_ascii=False),
            encoding="utf-8",
        )
        (proj_dir / "p1" / "memory-v2.json").write_text(
            json.dumps({"version": 1, "entries": {
                "m1": {"title": "异常兜底规则", "status": "active"},
                "m4": {"title": "普通标题", "status": "active"},
                "orphan": {"title": "孤立的边车首验", "status": "active"},
            }}, ensure_ascii=False),
            encoding="utf-8",
        )

        repo = self.state / "sample-repo"
        repo.mkdir()
        env = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.com"}
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        (repo / "a.txt").write_text("1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "补齐外置机队护栏与单机边车首验"], check=True, env=env)
        (repo / "a.txt").write_text("2\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "更新 sidecar 配置说明并补齐单测"], check=True, env=env)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = stats.main(["--state", str(self.state), "--projects", "--git-repo", str(repo), "--commits", "5", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["projects"]["projects"], 3)
        # p1: goal + lead_goal + lead_background (3), p2: deduplicated (1), p3: initial goal only (1) => 5
        self.assertEqual(data["projects"]["by_surface"]["goal"]["items"], 5)
        self.assertEqual(data["projects"]["by_surface"]["goal"]["calque_pct"], 40.0)
        self.assertEqual(data["projects"]["by_surface"]["goal"]["jargon_pct"], 20.0)
        self.assertEqual(data["projects"]["by_surface"]["checklist"]["jargon_pct"], 100.0)
        self.assertEqual(data["projects"]["by_surface"]["actions"]["calque_pct"], 100.0)
        # d1 (calque), d4 (plain), d5 (rewritten via op=set to calque) => 3 items, 2/3 calque
        self.assertEqual(data["projects"]["by_surface"]["decisions"]["items"], 3)
        self.assertEqual(data["projects"]["by_surface"]["decisions"]["calque_pct"], 66.7)
        self.assertEqual(data["projects"]["by_surface"]["memory"]["items"], 2)
        self.assertEqual(data["projects"]["by_surface"]["memory"]["calque_pct"], 50.0)
        self.assertEqual(data["git_commits"]["commits"], 2)
        self.assertEqual(data["git_commits"]["calque_pct"], 50.0)
        self.assertEqual(len(data["git_commits"]["samples"]), 1)

    def test_tracks_zero_hype_wide_table_opaque_codes_and_needs_polish(self):
        filler = "\n".join(f"- 第 {i} 条补充事实说明，用来撑满长分析回复字数门槛。" for i in range(1, 50))
        dense_analysis = (
            "先给结论。\n\n"
            "| 维度 | 248 | 249-A | 249-B | 方向 |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| 表现 | +2.79 pp | +1.2 pp | +0.8 pp | 高好 |\n\n"
            "本轮 0 报错、0 误杀，涉及类型 A/B/C/D、case027、case036、case051/060/013。\n\n"
            + filler
        )
        self.write_job("dense1", topic_id="cc" * 32, chat_id="oc_dm", user_text="帮我分析差异", final_text=dense_analysis)
        self.write_job("short1", topic_id="dd" * 32, chat_id="oc_dm", user_text="看下状态", final_text="已经跑完，没有报错。")

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = stats.main(["--state", str(self.state), "--days", "7", "--json"])
        self.assertEqual(code, 0)
        ov = json.loads(out.getvalue())["overall"]
        self.assertEqual(ov["zero_hype_pct"], 50.0)
        self.assertEqual(ov["wide_table_pct"], 50.0)
        self.assertEqual(ov["opaque_codes_pct"], 50.0)
        self.assertEqual(ov["needs_polish_pct"], 50.0)

        text_out = io.StringIO()
        with contextlib.redirect_stdout(text_out):
            code = stats.main(["--state", str(self.state), "--days", "7"])
        self.assertEqual(code, 0)
        rendered = text_out.getvalue()
        for label in ("零/0词=", "宽表=", "密代号=", "需精修="):
            self.assertIn(label, rendered)


if __name__ == "__main__":
    unittest.main()
