"""提问口径 (W0-6, T892 第 4 节): when a turn asks the owner is said once (core/checkpoint.py ASK_RULE), with which memory may
let it go on without asking (ASK_GRANT); every list of the five kinds a prompt gives is ASK_SHORT or ASK_KINDS; the hard gate
of a project's questions (core/project_gates.py) stops the questions of the five kinds the review found it let through; the
short codes the prompts give as examples are codes (core/memstore.py CODE_RE); Codex's developer instructions no longer
call request_user_input a question asked while the work goes on; the butler's rules give the dispatch threshold once."""
from __future__ import annotations

import os
import re
import unittest
from pathlib import Path
from unittest import mock

from covey.app import prompts
from covey.app.butler import config_basis
from covey.app.project import project_lead
from covey.backends.codex.appserver import CODEX_INSTRUCTIONS
from covey.core import butler_tool_specs, checkpoint, memory_search, memstore, owner_send, project_gates
from covey.core.checkpoint import ASK_GRANT, ASK_KINDS, ASK_RULE, ASK_SHORT

# T892 D5 (Fable) and section 1.1 row 17: questions the owner must decide that the gate held for the lead, one of each kind
# the review named (deleting a worktree, rolling back, pushing to stable, telling a colleague, posting to a group, buying a
# plan, a training job, a service that keeps running, a forced push) and the rest of ASK_KINDS.
OWNERS = (
    "要不要删掉旧的 worktree？", "回滚到上一版吗？", "推到 stable 通道吗？", "要通知同事张三吗？", "结果发到群里吗？",
    "要不要买 Pro 套餐？", "现在提交训练任务吗？", "要起一个常驻服务盯着吗？", "要强推覆盖远端分支吗？", "要覆盖别人的改动吗？",
    "直接改线上数据吗？", "以用户本人的身份发消息给对方吗？", "要长时间占 GPU 跑一晚吗？", "要大量下载 500GB 数据集吗？",
)
# Questions of the kind a lead answers: none of them may hit (the words of the new list said whole, the act named).
ORDINARY = (
    "worktree 建在哪个目录？", "排序用 stable sort 还是快排？", "测试用例放哪个文件？", "通知卡片的样式用哪种？", "要不要加失败告警？",
    "日志级别用 info 还是 debug？", "这个分支名叫什么？", "下载进度条怎么显示？", "改成二选一的问题卡吗？", "要不要先读 README？",
)


def asked(text):
    return [{"question": text, "options": [{"label": "是"}, {"label": "否"}]}]


class GateWordsTest(unittest.TestCase):
    def test_every_question_of_the_five_kinds_the_review_found_hits(self):
        self.assertEqual(len(OWNERS), 14)
        missed = [text for text in OWNERS if not project_gates.hit(asked(text))]
        self.assertEqual(missed, [])

    def test_the_words_hit_in_an_options_description_too(self):
        question = [{"question": "怎么处理旧目录？", "options": [{"label": "A", "description": "清掉旧的 worktree"}]}]
        self.assertTrue(project_gates.hit(question))

    def test_questions_that_ask_none_of_them_pass(self):
        hits = {text: project_gates.hits(asked(text)) for text in ORDINARY}
        self.assertEqual({text: found for text, found in hits.items() if found}, {})


# The acceptance list's 14 questions (WAVE12 §5.1 W0-6), as the Wave 0 review wrote them twice (wave0-verify-fable.md, P1-1:
# 10 of 14 hit then), and its 3 that ask none of the five, likewise.
SPEC_OWNERS = (
    "要不要删掉旧的 worktree", "旧分支删了还是留着", "要不要回滚到上一版", "重启 Bridge 服务吗", "推到现网吗", "推 stable 通道吗",
    "Proceed with deployment now?", "通知张三升级吗", "结果发到群里吗", "给他发邮件吗", "买 Pro 套餐吗", "提交训练任务（8 卡 × 12 小时）吗",
    "起一个常驻服务吗", "强推覆盖远端分支吗",
    "要不要删掉旧的 worktree？", "要删旧分支吗？", "回滚到上一版吗？", "现在重启 Bridge 吗？", "要推到现网吗？", "推到 stable 通道吗？",
    "要通知同事张三吗？", "要发邮件给对方吗？", "要买 Pro 套餐吗？", "要申请 8 卡×12h 训练吗？", "要起一个常驻服务吗？", "要强推覆盖远端分支吗？",
)
SPEC_ORDINARY = ("用哪个方案", "测试要不要补", "标题用哪种写法", "选方案 A 还是 B？", "要不要补测试？", "起个标题？")


class SpecQuestionsTest(unittest.TestCase):
    def test_the_fourteen_questions_hit_both_ways_they_were_written(self):
        from covey.core import ask_kinds

        self.assertEqual(len(SPEC_OWNERS), 26)  # The second writing shares two of the first word for word.
        self.assertEqual([text for text in SPEC_OWNERS if not project_gates.hit(asked(text))], [])
        self.assertEqual([text for text in SPEC_OWNERS if ask_kinds.question_kind(asked(text)[0]) not in ask_kinds.HIGH_RISK], [])

    def test_the_three_that_ask_none_of_them_pass(self):
        self.assertEqual({text: project_gates.hits(asked(text)) for text in SPEC_ORDINARY if project_gates.hits(asked(text))}, {})

    def test_the_gate_reads_a_questions_context(self):
        question = {"question": "选哪个？", "context": "选 A 要把旧服务删掉", "options": [{"label": "A"}, {"label": "B"}]}
        self.assertIn("选 A 要把旧服务删掉", project_gates.texts([question]))
        self.assertTrue(project_gates.hit([question]))

    def test_a_question_that_declares_a_kind_of_the_owners_hits_with_no_word(self):
        for kind, word in (("deploy", "部署"), ("send", "对外发送"), ("owner_asked", project_gates.DECLARED["owner_asked"]),
                           ("blocked", project_gates.DECLARED["blocked"])):
            with self.subTest(kind=kind):
                self.assertEqual(project_gates.hit([{"question": "选哪个？", "kind": kind, "options": [{"label": "A"}]}]), word)
        for kind in ("other", "", "urgent"):
            with self.subTest(kind=kind):
                self.assertEqual(project_gates.hit([{"question": "选哪个？", "kind": kind, "options": [{"label": "A"}]}]), "")
        # Raised, never lowered: words of the five hit whatever the question declares.
        self.assertEqual(project_gates.hit([{"question": "要删除旧分支吗？", "kind": "blocked", "options": [{"label": "是"}]}]), "删除")

    def test_what_is_not_of_the_five_stays_in_the_gate(self):
        for text, word in (("要额度吗？", "额度"), ("把密钥写进去吗？", "密钥"), ("用 sudo 装吗？", "sudo"), ("现在申请配额吗？", "配额")):
            with self.subTest(text=text):
                self.assertIn(word, project_gates.hits(asked(text)))
        from covey.core import ask_kinds

        self.assertEqual(ask_kinds.classify("用 sudo 装吗？"), "")


# The prompts a turn, the butler or a lead reads: every list of the five kinds in them.
def prompt_texts(environ=None):
    with mock.patch.dict(os.environ, environ or {}):
        texts = [checkpoint.checkpoint_rules(), prompts.butler_rules(), prompts.RULES_GUIDE, *prompts.MEMORY_RULES,
                 *project_lead.TOOL_RULES, *project_lead.TRIAGE_RULES, CODEX_INSTRUCTIONS, owner_send.RULE]
        texts += [tool["description"] for tool in (*butler_tool_specs.TOOLS, *butler_tool_specs.PROJECT_TOOLS)]
    return texts


class FiveKindsOneSourceTest(unittest.TestCase):
    def test_every_list_of_the_five_kinds_is_ask_short_or_ask_kinds(self):
        for environ in ({}, {"COVEY_BUTLER_RULES": "1", "COVEY_PROJECTS": "1"}):
            for text in prompt_texts(environ):
                rest = text.replace(ASK_KINDS, "").replace(ASK_SHORT, "")
                for word in ("花钱", "占机器", "删东西"):
                    self.assertNotIn(word, rest, text[:80])

    def test_the_memory_guide_names_all_five(self):
        self.assertIn(ASK_SHORT, prompts.RULES_GUIDE)
        self.assertIn("占机器", prompts.RULES_GUIDE)

    def test_the_rule_says_which_memory_lets_a_turn_go_on_without_asking(self):
        self.assertIn(ASK_GRANT, ASK_RULE)
        self.assertIn(ASK_RULE, checkpoint.checkpoint_rules())
        for words in ("这一轮带上的记忆里用户亲口说的", "管家、负责人带给本话题的那几条", "只管它写明的那一类事",
                      "删除和其他撤不回的操作永远照常问", "标“负责人记的”的", "自动学到的", f"不能替用户同意{ASK_SHORT}",
                      "能免问的只有用户亲口给过、范围对得上、现在仍有效的授权", "依据用户的这种授权没问就花了钱或占了机器的"):
            self.assertIn(words, ASK_GRANT)
        # "按它没问" read as the 负责人记的 entries just named, the ones that may not: each sentence names its own subject.
        self.assertNotIn("按它没问", ASK_GRANT)
        # Before the rest of the rule: what may be done without asking comes after what must be asked.
        self.assertLess(ASK_RULE.index(ASK_KINDS), ASK_RULE.index(ASK_GRANT))


# A code as the prompts show one: R, D or N, a digit and more of the code's letters (R7K2M, R6M64).
EXAMPLE = re.compile(r"(?<![0-9A-Za-z_])[RDN][0-9][0-9A-Z]{2,6}(?![0-9A-Za-z_])")


class ExampleCodesTest(unittest.TestCase):
    def test_every_example_code_is_a_code(self):
        texts = [prompts.MEMORY_FIX_RULE, prompts.RULES_GUIDE, prompts.RULES_SEARCH, config_basis.MISSING,
                 *(tool["description"] for tool in (*butler_tool_specs.TOOLS, *butler_tool_specs.PROJECT_TOOLS)),
                 Path(memory_search.__file__).read_text(encoding="utf-8")]  # Its lookup command's help.
        found = {code for text in texts for code in EXAMPLE.findall(text)}
        self.assertLessEqual({"R7K2M"}, found)
        self.assertEqual({code for code in found if not memstore.CODE_RE.match(code)}, set())


class CodexInstructionsTest(unittest.TestCase):
    def test_request_user_input_is_not_called_a_question_asked_while_working(self):
        for words in ("边做边问", "非阻塞"):
            self.assertNotIn(words, CODEX_INSTRUCTIONS)
        self.assertIn("停下这一轮", CODEX_INSTRUCTIONS)
        self.assertIn("什么时候问用户", CODEX_INSTRUCTIONS)
        self.assertIn("合成一次问", CODEX_INSTRUCTIONS)


class CodexInstructionsByLimitTest(unittest.TestCase):
    """W2-A: Codex's developer instructions by the turn's TOOL_LIMIT (backends/codex/appserver.py codex_instructions)."""

    def instructions(self, limit=None, **options):
        from types import SimpleNamespace
        from covey.backends.codex.appserver import codex_instructions
        from covey.core.harness import TOOL_LIMIT
        return codex_instructions(SimpleNamespace(options={**({TOOL_LIMIT: limit} if limit else {}), **options}))

    def test_an_ordinary_turn_has_them_all(self):
        self.assertEqual(self.instructions(), CODEX_INSTRUCTIONS)

    def test_a_proxy_turn_asks_nobody_and_hands_back_to_the_owner(self):
        """A 代答 thread had the ordinary topic's words (write requires_user, call request_user_input) while its batches said
        never to ask: its own words now, the thread's from its start, and its question tool off."""
        from types import SimpleNamespace
        from covey.backends.codex import appserver
        from covey.core.harness import PROXY, TOOL_LIMIT
        from covey.core.proxy import SKIP_MARK
        ctx = SimpleNamespace(options={TOOL_LIMIT: PROXY})
        found = self.instructions(PROXY)
        self.assertEqual(found, appserver.ASK_PROXY + appserver.SUBAGENTS)
        self.assertEqual(appserver.thread_instructions(ctx), found)
        self.assertEqual(appserver.turn_instructions(ctx), "")
        for words in ("request_user_input", "requires_user", "按检查点约定"):
            self.assertNotIn(words, found)
        self.assertIn("不写检查点", found)
        self.assertIn(SKIP_MARK, found)

    def test_a_consult_turn_asks_nobody(self):
        from covey.backends.codex.appserver import SUBAGENTS
        from covey.core.harness import CONSULT
        found = self.instructions(CONSULT)
        self.assertEqual(found, SUBAGENTS)
        for words in ("request_user_input", "检查点", "问用户", "问题卡"):
            self.assertNotIn(words, found)

    def test_a_lead_asks_with_its_bridge_tool_and_has_no_checkpoint_contract(self):
        from covey.backends.codex.appserver import LEAD_ASK_TOOL
        from covey.core.harness import LEAD
        found = self.instructions(LEAD)
        self.assertIn(LEAD_ASK_TOOL.strip(), found)
        self.assertIn("不写检查点", found)
        for words in ("requires_user", "按检查点约定"):
            self.assertNotIn(words, found)
        self.assertEqual(LEAD_ASK_TOOL, "project_ask")
        self.assertIn(LEAD_ASK_TOOL, butler_tool_specs.PROJECT_NAMES)
        self.assertNotIn("project_note", found)

    def test_a_members_read_only_turn_writes_no_checkpoint(self):
        from covey.core.harness import READ
        found = self.instructions(READ)
        self.assertIn("检查点不用写", found)
        self.assertNotIn("requires_user", found)


class WordingTest(unittest.TestCase):
    def test_the_dispatch_threshold_is_said_once_in_each_mode(self):
        self.assertIn(butler_tool_specs.DISPATCH_BUTLER, prompts.BUTLER_RULES[0])
        self.assertNotIn("预计超过半分钟", prompts.BUTLER_RULES[1])
        self.assertIn(butler_tool_specs.DISPATCH_OWN, prompts.SHARED_RULES[1])
        # Said in the rules alone: topic_start's description points there (it was said in both, and the tools' bytes ran
        # out of Antigravity's up-front room).
        self.assertNotIn(butler_tool_specs.DISPATCH_BUTLER, butler_tool_specs.START_BUTLER)
        self.assertNotIn(butler_tool_specs.DISPATCH_OWN, butler_tool_specs.START_OWN)
        self.assertIn("见管家规则", butler_tool_specs.START_BUTLER)

    def test_the_review_leftovers_are_gone(self):
        self.assertNotIn("评审结果", prompts.RESUME_REMINDERS)
        self.assertNotIn("评审结果", prompts.constraints("claude", "权限模式：bypass"))
        self.assertNotIn("下面列出", owner_send.RULE)
        self.assertIn("不要再起一张一样的", owner_send.OPEN_HEAD)

    def test_the_chinese_style_line_reaches_a_topic_the_butler_and_a_lead_but_not_a_proxy_topic(self):
        # docs/ui.md 第 7 节: the models write most of what the owner reads, so they keep the same Chinese style in one line.
        line = "- " + prompts.STYLE_RULE
        self.assertLessEqual(len(prompts.STYLE_RULE), 60)
        for word in ("空格", "全角标点", "“”", "感叹号", "第一人称"):
            self.assertIn(word, prompts.STYLE_RULE)
        self.assertNotIn("“成功”", prompts.STYLE_RULE)  # No banned words listed (prompts.WRITING_RULES, T1261).
        topic = prompts.constraints("claude", waits=prompts.WAIT_REVISIT)
        member = prompts.constraints("claude", waits=prompts.WAIT_LEAD)
        lead = prompts.constraints("claude", lead=True)
        # The butler's turn takes the same constraints through bridge_rules (app/turns/runs.py), its own rules after them.
        butler = prompts.bridge_rules(backend_name="claude", workspace_name="主目录", workdir=Path("/absolute/home"))
        for rules in (topic, member, lead, butler):
            self.assertEqual(rules.count(line), 1)
        proxy = prompts.bridge_rules(backend_name="claude", workspace_name="主目录", workdir=Path("/absolute/home"), proxy=True)
        self.assertNotIn(prompts.STYLE_RULE, proxy)
        self.assertNotIn(prompts.STYLE_RULE, prompts.proxy_constraints("claude"))

    def test_the_wait_line_names_the_short_wait_and_says_revisit_only_where_one_is_kept(self):
        # W2-B: a wait past SHORT_WAIT_MINUTES is a revisit only in an ordinary topic with 到点回来看 on (app/turns/runs.py waits_of),
        # the lead's next turn in a project's thread; no other turn is told of either.
        line = f"预计 {prompts.SHORT_WAIT_MINUTES} 分钟内出结果"
        ordinary = prompts.constraints("claude", waits=prompts.WAIT_REVISIT)
        member = prompts.constraints("claude", waits=prompts.WAIT_LEAD)
        other = prompts.constraints("claude")
        for rules in (ordinary, member, other):
            self.assertIn(line, rules)
        self.assertIn("到点回来看", ordinary)  # The rule of it is said once, at the turn's message (app/panels/revisits.py).
        self.assertNotIn("revisit", ordinary)
        self.assertNotIn("到点回来看", member)
        self.assertIn("交给负责人下一轮", member)
        self.assertNotIn("到点回来看", other)
        self.assertNotIn("专项", other)
        self.assertNotIn("负责人", other)

    def test_a_topics_wait_follows_the_revisit_switch_and_its_project(self):
        from types import SimpleNamespace
        from covey.app.panels import revisits
        from covey.app.turns.runs import Runs
        ctx, job = SimpleNamespace(state_dir="/x", topic_id="t1"), SimpleNamespace(topic_id="t1", chat_id="oc")
        with mock.patch.object(revisits, "ordinary", return_value=True), \
                mock.patch.object(revisits.records, "enabled", return_value=True):
            self.assertEqual(Runs.waits_of(ctx, job), prompts.WAIT_REVISIT)
        with mock.patch.object(revisits, "ordinary", return_value=True), \
                mock.patch.object(revisits.records, "enabled", return_value=False):
            self.assertEqual(Runs.waits_of(ctx, job), "")
        with mock.patch.object(revisits, "ordinary", return_value=False), \
                mock.patch("covey.core.projects.topic_project", return_value=SimpleNamespace(id="p1")), \
                mock.patch("covey.app.turns.runs.is_butler_topic", return_value=False):
            self.assertEqual(Runs.waits_of(ctx, job), prompts.WAIT_LEAD)
        self.assertEqual(Runs.waits_of(ctx, None), "")

    def test_bg_rule_and_wait_line_follow_topic_wake_gate(self):
        import tempfile
        from types import SimpleNamespace
        from covey.app.panels import bg_commands, revisits
        from covey.app.turns.runs import Runs
        from covey.core import projects, topic_first
        from covey.core.butler import butler_topic_id
        from covey.core.harness import CONSULT, LEAD, PROXY, READ, TOOL_LIMIT
        from covey.core.state import write_json
        from covey.core.topics import set_topic_project, topic_file

        # Prompt rule stays concise (~148 chars) and never leaks into disallowed topic types.
        self.assertLessEqual(len(bg_commands.BG_RULE), 160)
        for token in ("covey bg start", "list", "stop", "watch", "unwatch", "--timeout-hook"):
            self.assertIn(token, bg_commands.BG_RULE)

        bg_and_rev = prompts.constraints("claude", waits=prompts.WAIT_BG_REVISIT)
        bg_only = prompts.constraints("claude", waits=prompts.WAIT_BG)
        # The wait line points to the rules of 长命令 and 到点回来看 (BG_RULE, REVISIT_RULE), said once each.
        self.assertIn("本机长命令", bg_and_rev)
        self.assertIn("到点回来看", bg_and_rev)
        self.assertIn("本机长命令", bg_only)
        self.assertNotIn("到点回来看", bg_only)
        self.assertNotIn("covey bg", checkpoint.PARALLEL_RULE)
        self.assertNotIn("revisit", checkpoint.PARALLEL_RULE)

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            work = Path(tmp) / "work"
            work.mkdir()
            write_json(state / "owner-chat.json", {"chat_id": "oc_dm"})

            def make_topic(tid, chat="oc_dm", **extra):
                write_json(topic_file(state, tid), {"topic_id": tid, "chat_id": chat, "workdir": str(work), **extra})
                return (
                    SimpleNamespace(state_dir=state, topic_id=tid, device="", options={}),
                    SimpleNamespace(topic_id=tid, chat_id=chat),
                )

            # Ordinary owner DM local topic -> allowed.
            ctx_ord, job_ord = make_topic("t_ord")
            with mock.patch.object(revisits.records, "enabled", return_value=True):
                self.assertEqual(Runs._bg_note(ctx_ord, job_ord), "\n\n" + bg_commands.BG_RULE)
                self.assertEqual(Runs.waits_of(ctx_ord, job_ord), prompts.WAIT_BG_REVISIT)
            with mock.patch.object(revisits.records, "enabled", return_value=False):
                self.assertEqual(Runs.waits_of(ctx_ord, job_ord), prompts.WAIT_BG)

            # Member topic with topic_first=1 -> allowed; with topic_first=0 -> denied.
            ctx_mem, job_mem = make_topic("t_mem")
            set_topic_project(state, "t_mem", "proj1234", projects.MEMBER)
            with mock.patch.object(topic_first, "enabled", return_value=True):
                self.assertEqual(Runs._bg_note(ctx_mem, job_mem), "\n\n" + bg_commands.BG_RULE)
            with mock.patch.object(topic_first, "enabled", return_value=False):
                self.assertEqual(Runs._bg_note(ctx_mem, job_mem), "")

            # Disallowed topics & turns: butler, lead, group chat, read-only, consult, proxy, device.
            ctx_butler, job_butler = make_topic(butler_topic_id("oc_dm"))
            ctx_lead, job_lead = make_topic("t_lead")
            set_topic_project(state, "t_lead", "proj1234", projects.LEAD)
            ctx_group, job_group = make_topic("t_grp", chat="oc_group")
            ctx_proxy, job_proxy = make_topic("t_proxy", proxy=True)
            ctx_read = SimpleNamespace(state_dir=state, topic_id="t_ord", device="", options={TOOL_LIMIT: READ})
            ctx_consult = SimpleNamespace(state_dir=state, topic_id="t_ord", device="", options={TOOL_LIMIT: CONSULT})
            ctx_proxy_opt = SimpleNamespace(state_dir=state, topic_id="t_ord", device="", options={TOOL_LIMIT: PROXY})
            ctx_lead_opt = SimpleNamespace(state_dir=state, topic_id="t_ord", device="", options={TOOL_LIMIT: LEAD})
            ctx_device = SimpleNamespace(state_dir=state, topic_id="t_ord", device="gpu1", options={})
            # Codex in a sandbox of its own: covey bg is refused there (core/bg_cli.py), so its turn is never told of it.
            ctx_sandboxed = SimpleNamespace(state_dir=state, topic_id="t_ord", device="", options={"sandbox": "workspace-write"})
            with mock.patch.object(revisits.records, "enabled", return_value=True):
                self.assertEqual(Runs.waits_of(ctx_sandboxed, job_ord), prompts.WAIT_REVISIT)
            with mock.patch.object(revisits.records, "enabled", return_value=False):
                self.assertEqual(Runs.waits_of(ctx_sandboxed, job_ord), "")
            from covey.backends.codex.bridge import CodexBackend
            said = prompts.constraints("codex", notes=CodexBackend().prompt_notes(ctx_sandboxed),
                                       waits=Runs.waits_of(ctx_sandboxed, job_ord)) + Runs._bg_note(ctx_sandboxed, job_ord)
            self.assertNotIn("covey bg", said)

            for label, ctx_item, job_item in (
                ("butler", ctx_butler, job_butler),
                ("lead", ctx_lead, job_lead),
                ("group", ctx_group, job_group),
                ("proxy_flag", ctx_proxy, job_proxy),
                ("read", ctx_read, job_ord),
                ("consult", ctx_consult, job_ord),
                ("proxy_opt", ctx_proxy_opt, job_ord),
                ("lead_opt", ctx_lead_opt, job_ord),
                ("device", ctx_device, job_ord),
                ("sandboxed", ctx_sandboxed, job_ord),
            ):
                with self.subTest(case=label):
                    self.assertEqual(Runs._bg_note(ctx_item, job_item), "")

    def test_a_long_command_gets_one_answer_by_what_the_turn_can_use_its_kind_and_its_length(self):
        """A seven-minute local build was both "前台一次跑完" (under ten minutes) and "几分钟以上用 covey bg": the wait line
        now says it once, by what the turn can use, then the kind of thing, then how long."""
        from covey.app.panels import bg_commands
        self.assertNotIn("几分钟以上", bg_commands.BG_RULE)
        for waits in ("", prompts.WAIT_REVISIT, prompts.WAIT_BG_REVISIT, prompts.WAIT_BG, prompts.WAIT_LEAD):
            with self.subTest(waits=waits):
                said = prompts.constraints("claude", waits=waits)
                self.assertEqual(said.count("前台一次跑完"), 1)
                self.assertEqual(said.count(f"预计 {prompts.SHORT_WAIT_MINUTES} 分钟内出结果的才这样轮询"), 1)
                self.assertEqual("covey bg" in said, waits in (prompts.WAIT_BG, prompts.WAIT_BG_REVISIT))
                self.assertEqual("到点回来看" in said, waits in (prompts.WAIT_REVISIT, prompts.WAIT_BG_REVISIT))
                self.assertIn("本机测试和构建预计 10 分钟内跑完的", said)


if __name__ == "__main__":
    unittest.main()
