"""Tests for covey.core.reply_check: jargon/calque guards, report bare-code checks, and readability triage."""
from __future__ import annotations

import unittest

from covey.core import reply_check


def _keep_draft() -> str:
    """A draft whose opening holds six figures (a commit among them) and whose body, past the opening, twelve more."""
    opening = "结论：通过率 55.6% 提到 60.0%，错杀 4.2%，对照 14/18，回归 2/40，提交 ea0e3433，见 T2182。\n\n"
    rows = "".join(f"- 第 {i} 组通过率 {i}.5%，说明一句。\n" for i in range(10, 22))
    return opening + "补充背景与核对过程。" * 90 + "\n\n" + rows


def _keep_digest(head: str, point: str) -> str:
    filler = ("- 改动只碰分诊和校验两处，别的模块没动。\n- 网页和飞书两边先看简版，原稿一点就开。\n"
              "- 改写失败时照旧回落到原稿，不会卡住回复。\n- 老消息不受影响，只管以后的长回复。\n"
              "- 下一步：等你看完再合。")
    return f"{head}\n\n{point}\n{filler}"


class GuardsTest(unittest.TestCase):
    def test_clean_prose_exempts_code_quotes_urls_paths_and_identifiers(self):
        text = (
            "核对 `/mnt/data/app/现网_闭环.py` 和 covey/app/project/project_tools.py，"
            "以及 https://example.com/闭环/0报错 和 plain_word_swaps.foo_bar()；"
            "用户原话里写了“现网零报错 0 失败”，代码里写：\n"
            "```\n闭环 严禁 0 误杀 断连\n```\n"
            "另外单线降级、10 报错、0.0 失败、0 节点待命都不算问题。"
        )
        self.assertEqual(reply_check.bad_tone_words((text,), check_pressure=True), [])
        self.assertEqual(reply_check.plain_word_swaps(text), [])
        self.assertEqual(reply_check.tone_fix(text, check_pressure=True), "")

    def test_plain_word_swaps_catches_zero_hype_and_degrade_disconnect(self):
        text = "这一批 0 报错、0失败、0 误杀、零降级、0 断连，外加一次网络断连和现网落盘。"
        swaps = reply_check.plain_word_swaps(text)
        for expected in (
            "“0 报错”写“没有报错”",
            "“0失败”写“没有失败”",
            "“0 误杀”写“没有误杀”",
            "“零降级”写“没有降级”",
            "“0 断连”写“没有断开连接”",
            "“断连”写“连接断开”",
            "“现网”写“线上”",
            "“落盘”写“存好文件”",
        ):
            self.assertIn(expected, swaps)
        # Ensure "0 断连" alone does not duplicate a second "断连" swap.
        only_zero_disc = reply_check.plain_word_swaps("全程 0 断连。")
        self.assertEqual(only_zero_disc, ["“0 断连”写“没有断开连接”"])

    def test_handoff_fix_blocks_overlong_with_wide_table_but_allows_clean_complex_task(self):
        clean_long = "请逐一核对这三个模块的输入边界，把完整证据和分项结果写进本地运行产物报告里。" * 35
        self.assertEqual(reply_check.handoff_fix((clean_long,), prompt_text=clean_long), "")

        with_wide = clean_long + "并在回复里附一张 5-6 维对比表和矩阵表。"
        refused = reply_check.handoff_fix((with_wide,), prompt_text=with_wide)
        self.assertIn("超过 1000 字", refused)
        self.assertIn("文件路径", refused)
        self.assertIn("5-6 维对比表", refused)

        short_wide = "调研这两个方案后整理成 5-6 维对比表放进本地文件。"
        self.assertEqual(reply_check.handoff_fix((short_wide,), prompt_text=short_wide), "")

    def test_report_fix_catches_bare_codes_even_without_parens_or_with_backticks(self):
        sample = "拦住 `r13` 降级交部分包、`067` 凭据、`b1/008` 跨机误拒和 `b2/013` 意图反转。"
        fix = reply_check.report_fix(sample)
        self.assertIn("堆了太多题号或编号", fix)
        self.assertIn("明细在 T12", fix)

        slash_stack = "这批集中处理了 case051/060/013 和 b1_case050 的环境问题。"
        self.assertIn("堆了太多题号或编号", reply_check.report_fix(slash_stack))

        normal = "第一批 576 条双审都写完了，T12 在跑剩下部分，预计 18:00 前结束。"
        self.assertEqual(reply_check.report_fix(normal), "")

        # Case IDs followed by inline Chinese explanations are not treated as bare unlabelled codes.
        explained = (
            "本轮重点看了三道代表题：case027（仿真环境缺行人）、"
            "case036（装修项目管理系统）和 case049（站点配置缺失），没有报错。"
        )
        self.assertEqual(reply_check.report_fix(explained), "")

    def test_plain_word_replacements_never_self_match_and_final_acceptance_is_exempt(self):
        for bad, good in reply_check.PLAIN_WORDS.items():
            with self.subTest(bad=bad, good=good):
                self.assertEqual(reply_check.plain_word_swaps(good), [])
                self.assertEqual(reply_check.tone_fix(good), "")
                self.assertEqual(reply_check.handoff_fix((good,), prompt_text=good), "")
                self.assertEqual(reply_check.report_fix(good), "")
                self.assertEqual(reply_check.match_terms(good), {"jargon": [], "calque": [], "zero_hype": []})

        for clean in ("最终验收", "通过最终验收", "独立最终验收已经通过"):
            self.assertEqual(reply_check.plain_word_swaps(clean), [], clean)
            self.assertEqual(reply_check.tone_fix(clean), "", clean)
            self.assertEqual(reply_check.match_terms(clean)["calque"], [], clean)

        for hit in ("终验", "单机终验", "独立终验"):
            self.assertIn("“终验”写“最终验收”", reply_check.plain_word_swaps(hit), hit)
            self.assertTrue(reply_check.match_terms(hit)["calque"], hit)

        long_clean = (
            "**结论：本轮改动已通过最终验收，线上运行稳定。**\n\n"
            + "\n".join(f"- 第 {i} 项最终验收核查通过，关键指标和日志都没有异常。" for i in range(1, 45))
        )
        self.assertGreater(len(long_clean), reply_check.TRIAGE_MIN_CHARS)
        self.assertFalse(reply_check.triage_reply(long_clean).needs_polish)


class TriageTest(unittest.TestCase):
    def test_skips_short_code_diff_and_error_fallback(self):
        short = "结论：已经修好了，测试全过，口语清楚。"
        t_short = reply_check.triage_reply(short)
        self.assertFalse(t_short.needs_polish)
        self.assertEqual(t_short.skipped_reason, "short")

        code_heavy = "下面直接贴完整实现代码：\n```python\n" + ("x = 1  # ok\n" * 130) + "```\n改好了。"
        t_code = reply_check.triage_reply(code_heavy)
        self.assertFalse(t_code.needs_polish)
        self.assertEqual(t_code.skipped_reason, "code_or_diff")

        diff_heavy = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,3 +1,3 @@\n" + ("+line = 1234567890\n" * 80)
        t_diff = reply_check.triage_reply(diff_heavy)
        self.assertFalse(t_diff.needs_polish)
        self.assertEqual(t_diff.skipped_reason, "code_or_diff")

        err = "⚠️ 本次任务失败：命令执行出错。\nTraceback (most recent call last):\n" + ("  File 'a.py', line 1\n" * 70)
        t_err = reply_check.triage_reply(err)
        self.assertFalse(t_err.needs_polish)
        self.assertEqual(t_err.skipped_reason, "error_fallback")

    def test_clean_long_reply_does_not_trigger_polish(self):
        lines = ["**结论：两版代码的核心差别在缓存清理时机，修复后延迟已经恢复正常。**\n"]
        for i in range(1, 28):
            lines.append(f"- 第 {i} 项检查确认接口返回顺序一致，没有出现超时或数据错位，相关记录留在本地报告里。")
        clean_long = "\n".join(lines)
        self.assertGreater(len(clean_long), reply_check.TRIAGE_MIN_CHARS)
        triaged = reply_check.triage_reply(clean_long)
        self.assertFalse(triaged.needs_polish)
        self.assertEqual(triaged.skipped_reason, "")
        self.assertEqual(triaged.signals, ())
        self.assertEqual(triaged.reasons, ())

    def test_detects_wide_table_jargon_zero_hype_long_blocks_parens_and_opaque_codes(self):
        filler = "\n".join(f"- 第 {i} 条说明交代背景事实，方便继续核对。" for i in range(1, 45))
        messy = (
            "结论先放这里。\n\n"
            "| 维度 | 方案一 | 方案二 | 方案三 | 方案四 | 方向 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| 指标 | 这里写满超长说明文字用来模拟把大量解释硬塞进窄表格格子里让手机端完全没法读的典型问题 | A | B | C | 高好 |\n\n"
            "这一轮先把现网数据落盘并对齐口径，压测期间 0 报错且 0 误杀，没有走兜底。\n\n"
            + ("这是一段超过一百五十个字符的连续长段落用来模拟深度排障后模型一口气把所有背景和推理塞进同一段不肯换行的阅读墙。" * 4) + "\n\n"
            "- 这一行同时塞了（原因一）（原因二）（原因三）（原因四）四个括号注释。\n"
            "- 涉及类型 A/B/C/D、P0-1/P0-2、[0,3,5,4] 以及盲写/空过/连坐，具体见 case027、case036、case051/060/013 和 b1/008。\n\n"
            + filler
        )
        triaged = reply_check.triage_reply(messy)
        self.assertTrue(triaged.needs_polish)
        self.assertEqual(triaged.skipped_reason, "")
        kinds = {sig.kind for sig in triaged.signals}
        self.assertEqual(kinds, {"wide_table", "zero_hype", "jargon_calque", "long_block", "dense_parens", "opaque_codes"})
        self.assertEqual(len(triaged.reasons), len(triaged.signals))
        as_dict = triaged.to_dict()
        self.assertTrue(as_dict["needs_polish"])
        self.assertTrue(as_dict["metrics"]["wide_table"])
        self.assertTrue(as_dict["metrics"]["zero_hype"])
        self.assertTrue(as_dict["metrics"]["opaque_codes"])
        self.assertTrue(as_dict["metrics"]["needs_polish"])

    def test_wide_table_folded_in_details_does_not_trigger_wide_table_signal(self):
        body = "\n".join(f"- 第 {i} 条结论用大白话写清发生了什么和下一步怎么做，手机扫一遍就能明白。" for i in range(1, 35))
        folded = (
            "**结论：核心差异在配置读取顺序，已修复。**\n\n"
            + body
            + "\n\n<details><summary>完整 6 列明细表</summary>\n\n"
            "| A | B | C | D | E | F |\n| --- | --- | --- | --- | --- | --- |\n| 1 | 2 | 3 | 4 | 5 | 6 |\n\n</details>"
        )
        self.assertGreater(len(folded), reply_check.TRIAGE_MIN_CHARS)
        triaged = reply_check.triage_reply(folded)
        self.assertFalse(triaged.needs_polish, triaged.reasons)
        self.assertFalse(triaged.metrics.wide_table)

    def test_detects_old_address_on_long_reply_only(self):
        filler = "\n".join(f"- 第 {i} 项核查确认接口行为一致，关键结果留在本地报告里。" for i in range(1, 45))
        with_old = "**结论：权限策略已补齐。**\n\n- 同步记录补齐了主人只读权限，验证通过。\n\n" + filler
        self.assertGreater(len(with_old), reply_check.TRIAGE_MIN_CHARS)
        triaged = reply_check.triage_reply(with_old)
        self.assertTrue(triaged.needs_polish)
        self.assertIn("old_address", {sig.kind for sig in triaged.signals})

        quoted_or_noun = "**结论：文案检查已通过。**\n\n- 原文引用了“主人”并讨论了女主人角色设定。\n\n" + filler
        self.assertFalse(reply_check.triage_reply(quoted_or_noun).needs_polish)

        short_old = "已经给主人处理好了。"
        short_t = reply_check.triage_reply(short_old)
        self.assertFalse(short_t.needs_polish)
        self.assertEqual(short_t.skipped_reason, "short")

    def test_soft_wrapped_lines_and_markdown_link_urls_do_not_trigger_long_para(self):
        filler = "\n".join(f"- 第 {i} 项核查确认接口返回顺序一致，没有出现超时或异常。" for i in range(1, 35))
        clean = (
            "**建议：开发机可以升级，但先做隔离验证。**\n\n"
            "先说一个前提，下面按三点展开说明：\n"
            "- 第一点核对接口返回结构与旧版本一致，没有破坏字段兼容。\n"
            "- 第二点核对任务取消后进程正常退出，没有残留后台命令。\n"
            "- 第三点核对搜索忽略规则在隔离仓库里正常生效。\n\n"
            "1. 确有恶意扩展通报，但指向的是外部扩展市场的旧版本。  \n"
            "   官方通报没有提供命令行工具被植入后门的证据。  \n"
            "   研究文章也已经更正，官方渠道不在受影响范围内。\n\n"
            "   补充说明第一行，长度控制在七十字以内，方便手机快速扫读。  \n"
            "   补充说明第二行，同样用软换行拆成短句，避免出现整面文字墙。\n\n"
            "[完整评估报告已保存本地](/mnt/data/workspace/runs/20261103-1112-review-f6311b53/outputs/very-long-assessment-report-name.md)，"
            "最终验收已通过。\n\n"
            + filler
        )
        self.assertGreater(len(clean), reply_check.TRIAGE_MIN_CHARS)
        triaged = reply_check.triage_reply(clean)
        self.assertFalse(triaged.needs_polish, triaged.reasons)
        self.assertFalse(triaged.metrics.long_para)

        real_wall = clean + "\n\n" + ("这是一段没有任何换行且真正超过一百五十个可见汉字的连续长段落用来确认真实的文字墙依然会被分诊准确拦下。" * 4)
        wall_t = reply_check.triage_reply(real_wall)
        self.assertTrue(wall_t.needs_polish)
        self.assertIn("long_block", {sig.kind for sig in wall_t.signals})

    def test_long_block_excludes_inline_code_and_paths_in_items_and_paragraphs(self):
        code_items = "\n".join(
            f"- 第 {i} 处改在 `covey/backends/demo/module_{i}/handler_impl.py` 的 `handle_stream_event_payload_{i}()`，行为保持一致。"
            for i in range(1, 12)
        )
        bare_path_para = (
            "本地完整排查记录保存在 /absolute/workspace/runs/20261210-demo-12345678/r1/detailed_verification_audit_report.md "
            "和 covey/app/turns/turn_delivery_pipeline_helper.py，主流程没有报错，结果清晰可读。"
        )
        filler = "\n".join(f"- 补充说明第 {i} 条：验证步骤按顺序跑完，状态一致。" for i in range(1, 30))
        reply = f"**结论：核心问题已经查清并修复，没有引入新回归。**\n\n{bare_path_para}\n\n{code_items}\n\n{filler}"
        self.assertGreater(len(reply), 1800)
        triaged = reply_check.triage_reply(reply)
        self.assertFalse(triaged.needs_polish, triaged.reasons)
        self.assertEqual(triaged.signals, ())
        self.assertFalse(triaged.metrics.long_item)
        self.assertFalse(triaged.metrics.long_para)

    def test_solo_long_items_under_1800_skips_polish_while_real_issues_and_walls_still_trigger(self):
        long_items = "\n".join(
            f"- 第 {i} 条真实排查说明写清了现场现象、代码定位依据与具体处理步骤，为了把整个前因后果交代明白，这一条正文在去掉代码片段和路径之后依然超过一百一十五个可见中文字符，但整体结构依然清楚易读，没有夹带黑话、宽表或未解释的编号。"
            for i in range(1, 5)
        )
        short_filler = "\n".join(f"- 第 {i} 条补充确认：各项检查结果一致，没有异常。" for i in range(1, 30))
        mid_solo = f"**结论：原因已经定位清楚，按下面四条直接处理即可。**\n\n{long_items}\n\n{short_filler}"
        self.assertGreater(len(mid_solo), reply_check.TRIAGE_MIN_CHARS)
        self.assertLessEqual(len(mid_solo), 1800)
        t_mid = reply_check.triage_reply(mid_solo)
        self.assertFalse(t_mid.needs_polish, t_mid.reasons)
        self.assertEqual(t_mid.signals, ())

        # Same length with any real issue must still trigger both the real issue and long_block.
        real_cases = (
            ("zero_hype", "- 压测期间 0 报错，过程平稳。"),
            ("jargon_calque", "- 先把线上数据落盘并对齐口径。"),
            ("old_address", "- 已把说明同步给主人确认。"),
            ("dense_parens", "- 这一条塞了（说明一）（说明二）（说明三）（说明四）四组括号。"),
            ("opaque_codes", "- 涉及类型 A/B/C/D、P0-1/P0-2 和 [0,1,2,3] 以及 case027、case036、case051/060/013。"),
            (
                "wide_table",
                "| 维度 | 方案一 | 方案二 | 方案三 | 方案四 |\n| --- | --- | --- | --- | --- |\n| 指标 | 1 | 2 | 3 | 4 |",
            ),
        )
        for kind, snippet in real_cases:
            with self.subTest(kind=kind):
                with_issue = f"{mid_solo}\n{snippet}"
                self.assertLessEqual(len(with_issue), 1800)
                t_issue = reply_check.triage_reply(with_issue)
                self.assertTrue(t_issue.needs_polish)
                kinds = {sig.kind for sig in t_issue.signals}
                self.assertIn(kind, kinds)
                self.assertIn("long_block", kinds)

        # Past the solo long-item threshold (> 1,800 chars), solo long_block still triggers.
        over_cap = mid_solo + "\n" + "\n".join(f"- 扩展说明第 {i} 条：继续补充背景与排查细节。" for i in range(1, 25))
        self.assertGreater(len(over_cap), 1800)
        t_over = reply_check.triage_reply(over_cap)
        self.assertTrue(t_over.needs_polish)
        self.assertEqual([sig.kind for sig in t_over.signals], ["long_block"])

        # Under 1,800 chars, a genuine continuous prose wall (> 150 visible chars) still triggers.
        para_wall = (
            "**结论：先看下面这段连续长段落。**\n\n"
            + ("这是一段没有任何换行且不含代码路径的连续中文长段落用来验证超过一百五十字的真实文字墙在阈值以内依然会被拦住。" * 4)
            + "\n\n"
            + "\n".join(f"- 第 {i} 条短列表说明检查通过，没有异常。" for i in range(1, 56))
        )
        self.assertGreater(len(para_wall), reply_check.TRIAGE_MIN_CHARS)
        self.assertLessEqual(len(para_wall), 1800)
        t_wall = reply_check.triage_reply(para_wall)
        self.assertTrue(t_wall.needs_polish)
        self.assertEqual([sig.kind for sig in t_wall.signals], ["long_block"])


class FactPreservationTest(unittest.TestCase):
    def test_accepts_faithful_polish_with_format_equivalents(self):
        orig = (
            "核心结论：本轮共测了 11,524 条样本，通过率从 55.6% 提到 60.0%，净涨 +4.4 pp，\n"
            "其中关键批为 14/18，对应提交 ea0e343339854772c430ba1b6db8cfb64577b89d，"
            "涉及 MR 248/249 与 case027、case051/060。\n\n"
            "| 指标 | 数值(%) |\n| --- | --- |\n| 拦截率 | 72.5 |\n"
        )
        cand = (
            "**结论：这一轮一共跑了 11524 条样本，通过率从 55.6% 升到 60%，涨了 4.4 个百分点。**\n\n"
            "- 核心对照批里通过 14/18（77.8%），拦截率 72.5%，对应提交 `ea0e343`。\n"
            "- 涉及 MR 248 和 MR 249，代表样例有 case027（仿真缺行人）、case051 和 case060。\n"
        )
        res = reply_check.check_fact_preservation(orig, cand)
        self.assertTrue(res.ok, res.detail)
        self.assertGreaterEqual(res.preservation_rate, 0.99)

        # Case chains with spaces around slashes must expand all IDs and not be misread as ratios.
        spaced_orig = (
            "先处理 `case036 / 040 / 049 / 058` 这四道题，其中低档通过率高出 12.5%（3/8），提交 `ea0e3433` 已合入。"
            + "补齐背景说明与核对过程，方便后续人工抽检与复查。" * 10
        )
        spaced_cand = (
            "**结论：先修 `case036`、`case040`、`case049` 和 `case058` 这四题，低档高出 12.5%（3/8），提交 `ea0e3433` 已合入。**\n\n"
            + "- 每道题的详细定位过程已经留在原稿附件里，方便随时回查。" * 4
        )
        self.assertTrue(reply_check.check_fact_preservation(spaced_orig, spaced_cand).ok)

        # Full-pass N/N counts phrased naturally in prose (e.g. "1,040 条全部通过") count as preserved.
        pass_orig = (
            "本轮校验通过 1040/1040、前端 45/45、接口 20/20，提交 `ea0e3433` 已合入主干。"
            + "补齐逐项验证说明与脚本执行明细，方便后续复核。" * 10
        )
        pass_cand = (
            "**结论：核心 1,040 条、前端 45 条和接口 20 条测试已经全部通过，提交 `ea0e3433` 已合入主干。**\n\n"
            + "- 完整验证明细见下方附件，本文只保留核心数字与结论。" * 4
        )
        self.assertTrue(reply_check.check_fact_preservation(pass_orig, pass_cand).ok)

    def test_rejects_mutated_percentage_ratio_commit_and_id(self):
        orig = (
            "本轮核心指标：通过率 55.6%，对照 14/18，提交 ea0e3433，代表题 case027。\n"
            + ("这里是补充细节说明，交代具体排查背景和验证结果。" * 6)
        )
        base_ok = (
            "**结论：通过率 55.6%，对照 14/18，对应提交 ea0e3433，代表题 case027。**\n"
            + ("这是精简后的日常大白话说明，保留核心结论与证据。" * 4)
        )
        self.assertTrue(reply_check.check_fact_preservation(orig, base_ok).ok)

        bad_pct = base_ok.replace("55.6%", "58.6%")
        r_pct = reply_check.check_fact_preservation(orig, bad_pct)
        self.assertFalse(r_pct.ok)
        self.assertEqual(r_pct.reason, "mutated_numbers")

        bad_ratio = base_ok.replace("14/18", "15/18")
        r_ratio = reply_check.check_fact_preservation(orig, bad_ratio)
        self.assertFalse(r_ratio.ok)
        self.assertEqual(r_ratio.reason, "mutated_ratios")

        bad_commit = base_ok.replace("ea0e3433", "ea0e3439")
        r_commit = reply_check.check_fact_preservation(orig, bad_commit)
        self.assertFalse(r_commit.ok)
        self.assertEqual(r_commit.reason, "mutated_commits")

        bad_id = base_ok.replace("case027", "case099")
        r_id = reply_check.check_fact_preservation(orig, bad_id)
        self.assertFalse(r_id.ok)
        self.assertEqual(r_id.reason, "mutated_ids")

    def test_rejects_large_number_loss_and_missing_rich_blocks(self):
        orig = (
            "结论：通过率 55.6%，拦坏题 60.0%，错杀 4.2%，对照 14/18，提交 ea0e3433。\n"
            "```figure\n{\"title\": \"demo\"}\n```\n"
            + ("补充技术细账和背景说明。" * 8)
        )
        lost_nums = (
            "**结论：整体表现变好了很多，已经修复完毕，细节请看完整原稿附件。**\n"
            "```figure\n{\"title\": \"demo\"}\n```\n"
            + ("这是一段完全没有留住关键实测数据的空泛改写说明。" * 4)
        )
        r_loss = reply_check.check_fact_preservation(orig, lost_nums)
        self.assertFalse(r_loss.ok)
        self.assertEqual(r_loss.reason, "critical_loss")

        lost_fig = (
            "**结论：通过率 55.6%，拦坏题 60.0%，错杀 4.2%，对照 14/18，提交 ea0e3433。**\n"
            + ("这是一段丢掉了图解代码块的改写说明。" * 5)
        )
        r_fig = reply_check.check_fact_preservation(orig, lost_fig)
        self.assertFalse(r_fig.ok)
        self.assertEqual(r_fig.reason, "rich_block_lost")

    def test_a_digest_is_held_to_one_screen_by_the_drafts_length(self):
        """The polished reply is a one-screen digest: it may grow only to its tier's target with a model's loose count over
        it (PLAIN_SLACK), never past PLAIN_MAX_ZI, nor past PLAIN_MAX_RATIO of a long draft. A digest that only tidied the
        draft up, as before, is turned down."""
        head = "**结论：线上核验通过，版本通过率 93.3%。**\n\n"
        line = "- 本条交代实测数字与核验依据，方便手机快速查看。\n"
        for lines, target in ((60, 400), (120, 550), (260, 700)):
            draft = head + line * lines
            with self.subTest(lines=lines):
                self.assertEqual(reply_check.plain_budget(draft), target)
                cap = min(reply_check.PLAIN_MAX_ZI, round(target * reply_check.PLAIN_SLACK))
                fits = head + "- 一句话的要点。\n" * ((cap - 30) // 9)
                self.assertLessEqual(reply_check.plain_zi(fits), cap)
                self.assertTrue(reply_check.check_fact_preservation(draft, fits).ok)
                over = fits + "- 一句话的要点。\n" * 10
                self.assertGreater(reply_check.plain_zi(over), cap)
                found = reply_check.check_fact_preservation(draft, over)
                self.assertEqual(found.reason, "too_long")
                self.assertIn(f"超过上限 {cap} 字（目标 {target} 字以内）", found.detail)
        self.assertLessEqual(round(reply_check.PLAIN_TOP * reply_check.PLAIN_SLACK), reply_check.PLAIN_MAX_ZI + 10)

        # The old allowance let a 1,800-character draft come back as long as it went in: now that is turned down.
        draft = head + line * 68
        self.assertTrue(1750 <= len(draft) <= 1900)
        self.assertEqual(reply_check.check_fact_preservation(draft, draft).reason, "too_long")

        # A long draft of mostly half-width words (paths, ids, English) is short to read: the digest stays well under it.
        ascii_draft = "**结论：通过率 93.3%。**\n\n" + "- run step ok, see build log for the numbers here.\n" * 30
        self.assertGreater(len(ascii_draft), reply_check.TRIAGE_MIN_CHARS)
        cap = round(reply_check.plain_zi(ascii_draft) * reply_check.PLAIN_MAX_RATIO)
        self.assertLess(cap, round(400 * reply_check.PLAIN_SLACK))
        self.assertEqual(reply_check.check_fact_preservation(ascii_draft, head + "- 要点一句。\n" * (cap // 6)).reason,
                         "too_long")

    def test_what_a_reader_reads_is_counted_not_figures_images_or_link_targets(self):
        words = "**结论：改好了。**\n\n- 看 [网页](https://example.invalid/a/b/c/d/e/f)。"
        drawn = (words + "\n\n```figure\n{\"title\": \"一张很长的图解数据\", \"rows\": [1, 2, 3, 4, 5, 6, 7, 8]}\n```\n"
                 "\n![图](/abs/chart.png)\n\n```ui\n{\"kind\": \"table\"}\n```")
        self.assertEqual(reply_check.plain_zi(drawn), reply_check.plain_zi(words))
        self.assertEqual(reply_check.plain_zi("中文12"), 3)

    def test_a_digest_keeps_what_decides_and_leaves_details_and_code_behind(self):
        opening = "结论：通过率 55.6% 提到 60.0%，错杀 4.2%，对照 14/18，回归 2/40，提交 ea0e3433。\n\n"
        folded = ("<details><summary>明细</summary>\n\n| 题 | 通过率 |\n| --- | --- |\n"
                  + "".join(f"| 第 {i} 题 | {i}.5% |\n" for i in range(10, 40)) + "\n</details>\n\n"
                  "```\ncommit 1f2e3d4c5b\n```\n")
        draft = opening + folded + "补充背景与核对过程。" * 80
        points = ("- 改动只碰分诊和校验两处，别的模块没动。\n- 网页和飞书两边先看简版，原稿一点就开。\n"
                  "- 改写失败时照旧回落到原稿，不会卡住回复。\n- 老消息不受影响，只管以后的长回复。\n- 下一步：等你看完再合。")
        ok = "**结论：通过率从 55.6% 提到 60.0%，错杀 4.2%。**\n\n- 提交 `ea0e3433`。\n" + points
        found = reply_check.check_fact_preservation(draft, ok)
        self.assertTrue(found.ok, found.detail)  # The 30 figures in <details> and the commit in code are not counted.
        self.assertEqual(found.total_anchors, 6)

        no_commit = ok.replace("- 提交 `ea0e3433`。\n", "- 对照批通过 14/18，回归 2/40。\n")
        self.assertEqual(reply_check.check_fact_preservation(draft, no_commit).reason, "commits_loss")

        two_of_opening = "**结论：这一轮通过率提到了 60.0%。**\n\n- 提交 `ea0e3433` 里改的就是这件事。\n" + points
        found = reply_check.check_fact_preservation(draft, two_of_opening)
        self.assertEqual(found.reason, "lead_loss")
        self.assertIn("至少要 3 个", found.detail)

        # What it says must still be in the draft, <details> and code included.
        self.assertTrue(reply_check.check_fact_preservation(draft, ok + "\n- 第 12 题 12.5%，提交 1f2e3d4c5b。").ok)
        self.assertEqual(reply_check.check_fact_preservation(draft, ok.replace("4.2%", "4.8%")).reason, "mutated_numbers")

    def test_digest_keep_is_the_rule_the_check_holds_a_digest_to(self):
        """The request names what digest_keep asks for and the check counts the same: a digest keeping exactly that
        passes, one figure short of it does not."""
        draft = _keep_draft()
        keep = reply_check.digest_keep(draft)
        self.assertEqual(keep.lead, ("55.6%", "60%", "4.2%", "14/18", "2/40", "ea0e3433"))
        self.assertEqual((len(keep.critical), keep.need, keep.lead_need), (18, 4, 3))
        self.assertEqual((keep.commits, keep.ids), (("ea0e3433",), ("T2182",)))

        exact = _keep_digest("**结论：T2182（标签栏）通过率 55.6% 提到 60.0%，提交 `ea0e3433`。**", "- 第 10 组 10.5%。")
        self.assertTrue(reply_check.check_fact_preservation(draft, exact).ok)
        short = reply_check.check_fact_preservation(draft, exact.replace("- 第 10 组 10.5%。", "- 第 10 组也涨了。"))
        self.assertEqual(short.reason, "critical_loss")
        self.assertIn(f"保留 3/18，至少要 {keep.need} 个", short.detail)
        self.assertIn("等 15 个", short.detail)  # The missing list is cut at five and says how many there are.

        nothing = reply_check.digest_keep("**结论：这一轮核验没有问题。**\n\n" + "- 背景说明一句话，交代为什么要改。\n" * 80)
        self.assertEqual(nothing, reply_check.DigestKeep())

    def test_every_loss_is_reported_at_once_so_a_retry_does_not_mend_one_and_drop_another(self):
        draft = _keep_draft()
        no_ids = _keep_digest("**结论：通过率 55.6% 提到 60.0%，错杀 4.2%。**", "- 第 10 组 10.5%。")
        found = reply_check.check_fact_preservation(draft, no_ids)
        self.assertEqual(found.reason, "commits_loss")
        self.assertIn("提交短号全部丢失", found.detail)
        self.assertIn("原稿关键题号/标识全部丢失", found.detail)
        self.assertEqual(found.missing, ("ea0e3433", "T2182"))

        bare = _keep_digest("**结论：通过率提到了 60.0%，但还没部署。**", "- 第 10 组到第 21 组也都涨了，说明改动有效。")
        found = reply_check.check_fact_preservation(draft.replace("见 T2182。", "见 T2182，还没部署。"),
                                                    bare.replace("但还没部署", "已部署"))
        self.assertEqual(found.reason, "critical_loss")
        for told in ("核心实测数字/提交号丢失过多", "提交短号全部丢失", "开头结论核心数字丢失过多", "题号/标识全部丢失", "改反了意思"):
            self.assertIn(told, found.detail)
        self.assertEqual(found.detail.count("；"), 4)

    def test_parallel_version_numbers_and_ratios_said_in_words(self):
        # Parallel 3+ digit version numbers (e.g. 314/316) rewritten as "314 和 316" count as preserved.
        ver_orig = (
            "官方通报没有提供 CLI 314/316 被植入后门的证据，建议开发机先验证 317。\n"
            + ("这是补充说明与验证步骤，交代各版本差异和隔离检查范围。" * 6)
        )
        ver_cand = (
            "**结论：官方通报没有提供 CLI 314 和 316 被植入后门的证据，建议开发机先验证 317。**\n"
            + ("- 按隔离仓库验证搜索与权限规则，确认没有异常。" * 4)
        )
        self.assertTrue(reply_check.check_fact_preservation(ver_orig, ver_cand).ok)

        ver_dropped = ver_cand.replace("314 和 316", "314")
        res_ver_drop = reply_check.check_fact_preservation(ver_orig, ver_dropped)
        self.assertFalse(res_ver_drop.ok)
        self.assertEqual(res_ver_drop.reason, "critical_loss")

        # Real 2-digit ratio like 14/18 must not pass if turned into prose "14 和 18".
        ratio_orig = "核心对照批通过 14/18。\n" + ("补充核查背景说明与范围。" * 8)
        ratio_broken = "**结论：核心对照批涉及 14 和 18。**\n" + ("- 补充说明留在原稿里。" * 5)
        res_ratio = reply_check.check_fact_preservation(ratio_orig, ratio_broken)
        self.assertFalse(res_ratio.ok)
        self.assertEqual(res_ratio.reason, "critical_loss")


if __name__ == "__main__":
    unittest.main()
