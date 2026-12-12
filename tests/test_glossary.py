"""名词表防回潮 (docs/glossary.md): the words the owner retired do not come back in what he reads or what the model reads.

Four kinds of text are checked against the retired words (``RETIRED``):

(a) every string of every sample in the card golden (tests/golden/cards.json.xz): the words the cards show;
(b) the rules the butler and a project's lead are given, in full, and the wake-up note, and the notes a topic gets when
    work is handed to it;
(c) every tool description the butler and the lead see, with every optional tool listed;
(d) every string literal in covey/ outside docstrings (replies, notices, prompts, card words), so that a reply written
    inline is covered too. ``ALLOWED`` lists the few literals that have to keep an old word, each with the reason.

Comments and docstrings are not checked: the code keeps its English names until the second batch of the rename.

``PublicDocsTest`` reads what a new user reads (README, CONTRIBUTING and docs/ outside docs/history/) for what only the
owner's own work left there: topic numbers of real topics (examples use one or two digits, T12) and dates of how a rule
came about (git log keeps those). Internal names are scripts/privacy_check.py's, with the deployment's word list.
"""
from __future__ import annotations

import ast
import json
import lzma
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from covey.app.butler import butler_handoff, butler_projects, butler_tracks
from covey.app.project import project_lead, project_loop
from covey.app import prompts
from covey.core import butler_tool_specs, glossary_words, look, track_ledger

REPO = Path(__file__).resolve().parent.parent
GOLDEN = REPO / "tests" / "golden" / "cards.json"
PACKED = GOLDEN.with_name("cards.json.xz")

# What is not said any more (docs/glossary.md 名词 · 不再用). ``线程`` covers every sense: the butler, a project's topic and
# the Bridge's own threads, which the docs call 后台线程 and the interface never mentions. ``一路`` and ``多路`` are not words
# of a path (同一路径, 多路径).
# 长期约定, 当前决定, 待核对参考 (the memory's older parts), 记忆中心 and 仓库地图 went with the memory's and the repo map's new words.
# Read from the glossary itself (core/glossary_words.py, G1): a word it retires is caught the day it is added there.
RETIRED = glossary_words.retired_words()

# The status words docs/glossary.md 状态词 retired (要换掉的说法, core/look.py RETIRED), each as a word of its own: not inside a
# longer one (完成标准, 发送失败, 打断). They are checked where a state is said and the module is clean of them: the global
# cards (T647 P0-1, B8: the 看板, 手上的事, the 专项卡, the status card and the 派发卡), then the conversation's cards and what
# the butler and a turn read of a turn (B8's second batch: the task card, its 执行过程 and status line, the question and
# recovery cards, the answer card, 换配置 and its handoff), their golden samples and the code
# that draws them. Left out: an error a command or a check gave (git diff 失败, 创建 worktree 失败, Antigravity（agy models）失败, 启动检查失败),
# core/look.py's own RETIRED table, and modules a parallel change owns now (the web page's, the installer's).
STATUS_WORDS = sorted({re.sub(r"[^一-鿿]", "", word) for words in look.RETIRED.values() for word in words} - {""},
                      key=len, reverse=True)
STATUS_RETIRED = re.compile(r"(?<![一-鿿])(" + "|".join(STATUS_WORDS) + r")(?![一-鿿])")
# G2: every module of covey/ is checked (a new one too), every golden sample; what keeps such a word is listed with why.
# A dict's keys (an older record's words, read) and a re pattern's text (words matched, never shown) are not what anyone reads.
COMMAND_ERROR = "an error a command or a check gave, as it gave it (docs/glossary.md 状态词)"
STATUS_EXEMPT = (  # (path, a piece of the literal, why)
    ("covey/core/look.py", "", "RETIRED: the table of the words the surfaces no longer say, itself"),
    ("covey/app/harnesses.py", "失败", COMMAND_ERROR),
    ("covey/app/web/web_panels.py", "失败", COMMAND_ERROR),
    ("covey/backends/agy/bridge.py", "失败", COMMAND_ERROR),
    ("covey/backends/claude/upstream.py", "失败", COMMAND_ERROR),
    ("covey/core/diff.py", "失败", COMMAND_ERROR),
    ("covey/core/repomap.py", "失败", COMMAND_ERROR),
    ("covey/core/workspaces.py", "失败", COMMAND_ERROR),
    ("covey/service/installer.py", "完成", "the installer's own lines in the terminal (完成。去飞书私聊…), not a state of a topic"),
)

# (path, the literal as it is written, why it keeps the old word)
ALLOWED = (
    ("covey/app/project/project_facts.py", "由快事升级（你说了",
     "origin_words: a project record written before 2026-11-16 holds the old origin line; it is shown as the new one"),
    ("covey/app/project/project_facts.py", r"由快事升级（来回第 (\d+) 轮）",
     "origin_words: the same, for the round-count form of the old origin line"),
    ("covey/core/look.py", "约好回来看",
     "RETIRED: the table of words the surfaces no longer say; the web page's test reads it from look.json"),
    ("covey/core/look.py", "该回来看了",
     "RETIRED: the same"),
    ("covey/core/track_route.py", "新开一路",
     "ALONE_WORDS: words the owner may type to say a message is its own (matched, never shown); old spellings still count"),
    # docs/glossary.md 设备: 执行设备 is said only where its old entry says it is gone.
    ("covey/app/butler/butler_tools.py", "执行设备入口已下线", "the note that the old entry is gone (glossary 设备)"),
    ("covey/app/launch/harness_switch.py", "执行设备入口已下线", "the same"),
    ("covey/app/project/project_lead.py", "执行设备入口已下线", "the same"),
    ("covey/app/web/web_switch.py", "执行设备入口已下线", "the same"),
    ("covey/core/devices.py", "执行设备入口已下线", "the same"),
    ("covey/core/device_access.py", "删掉定时任务", "the system's crontab, not the owner's 周期任务"),
    ("covey/core/glossary_words.py", "", "how each retired word is matched: the table of the words itself"),
)
# Golden samples whose fixture is the owner's own words (a question he typed), not Covey's: (sample, words, why).
GOLDEN_ALLOWED = (
    ("task.answer_card_asked", "私聊区", "the owner's own question in the fixture"),
    ("task.question_copy_asked", "私聊区", "the same"),
)

# Switches that list every optional tool and rule.
ALL_ON = {"COVEY_BUTLER_RULES": "1", "COVEY_KNOWLEDGE": "1", "COVEY_HISTORY_CMD": "/absolute/history", "COVEY_PROJECTS": "1",
          "COVEY_PROJECT_TIDY": "suggest"}
OLD_NAMES = ("LARK_BRIDGE_MAIN_BUTLER", "LARK_BRIDGE_KNOWLEDGE", "LARK_BRIDGE_HISTORY_CMD", "LARK_BRIDGE_PROJECTS")


def strings(value):
    """Every string inside ``value`` (dict values, list items, nested), keys left out."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from strings(item)


def tool_texts(tools):
    """Every description in the tools: the tool's own and each argument's, name and all."""
    for tool in tools:
        yield tool["name"]
        yield from strings(tool.get("description", ""))
        yield from strings(tool.get("input_schema", {}))


def shown_literals(path: Path):
    """``literals`` but a dict's keys and the pattern of a re call (re.compile, re.search …): not what anyone reads."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    hidden = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            hidden.update(id(key) for key in node.keys if key is not None)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
              and node.func.value.id == "re" and node.args):
            hidden.update(id(part) for part in ast.walk(node.args[0]))
    for line, text, node in literals(path, nodes=True, tree=tree):
        if id(node) not in hidden:
            yield line, text


def literals(path: Path, nodes=False, tree=None):
    """(line, text) of the string literals of a module outside docstrings (``nodes``: and the node, of ``tree`` when given)."""
    tree = tree or ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docstrings.add(id(first.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            yield (node.lineno, node.value, node) if nodes else (node.lineno, node.value)


# What a public doc does not say, outside fenced code blocks and inline code: (name, pattern, what to write instead).
NOT_IN_DOCS = (
    ("topic number", re.compile(r"\bT\d{3,}\b"), "an example number of one or two digits (T12), or no number"),
    ("date", re.compile(r"\b20\d\d-[01]\d-[0-3]\d\b"), "the rule as it is now; how it came about is in git log"),
    ("short date", re.compile(r"(?<![\w./:#-])(?:0?[1-9]|1[0-2])-[0-3]\d(?![\w:./%-])"),
     "the rule as it is now (a range of numbers: write 10 到 20)"),
)
FENCE = re.compile(r"^\s*(```|~~~)")
INLINE_CODE = re.compile(r"`[^`\n]*`")


def public_docs():
    """The Markdown a new user reads: the READMEs, CONTRIBUTING and docs/ (docs/history/ is the record, not read)."""
    docs = [REPO / name for name in ("README.md", "README.en.md", "CONTRIBUTING.md")]
    return [path for path in docs if path.exists()] + sorted((REPO / "docs").glob("*.md"))


def prose(text):
    """(line, text) of a Markdown file outside fenced code blocks, with inline code taken out."""
    fenced = False
    for number, line in enumerate(text.splitlines(), 1):
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            yield number, INLINE_CODE.sub("", line)


class PublicDocsTest(unittest.TestCase):
    def test_the_patterns_match_what_they_are_for(self):
        def names(text):
            return [name for name, pattern, _ in NOT_IN_DOCS if pattern.search(text)]
        self.assertEqual(names("（T574，用户 2026-11-20）"), ["topic number", "date"])
        self.assertEqual(names("用户 11-19：文字太密"), ["short date"])
        for clean in ("放到 T42「标题」里做", "数据约定 v17", "12:31 的问题", "第 3 轮", "#1084", "cli_a1-20", "3/5 步",
                      "Python 3.9", "1.0.12", "75%-90%"):
            self.assertEqual(names(clean), [], clean)
        self.assertEqual(list(prose("a T574\n```\n[2026-10-26T19:31] log\n```\nb `T574` c")), [(1, "a T574"), (5, "b  c")])

    def test_no_public_doc_carries_topic_numbers_or_dates_of_how_it_came_about(self):
        found = []
        for path in public_docs():
            for number, line in prose(path.read_text(encoding="utf-8")):
                for name, pattern, instead in NOT_IN_DOCS:
                    for match in pattern.finditer(line):
                        found.append(f"{path.relative_to(REPO)}:{number}: {name} {match.group()!r} "
                                     f"in {line[max(0, match.start() - 20):match.end() + 20]!r}; write {instead}")
        self.assertGreater(len(public_docs()), 10)
        self.assertFalse(found, "\n".join(found))


class RetiredWordsTest(unittest.TestCase):
    def assertClean(self, texts, where):
        found = []
        for text in texts:
            match = RETIRED.search(text)
            if match:
                found.append(f"{match.group()!r} in {text[max(0, match.start() - 20):match.end() + 20]!r}")
        self.assertEqual(found, [], f"{where}: words docs/glossary.md retired")

    def environment(self, **values):
        patcher = mock.patch.dict(os.environ, {**dict.fromkeys(OLD_NAMES, ""), **values})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_words_themselves_are_matched(self):
        for word in ("主线程", "线程", "话题区", "长活", "快事", "还有 3 路在做", "并行的一路", "多路并行", "切到 Personal Agent 模式",
                     "由快事升级（你说了长活）", "派发活卡片", "长期约定", "当前决定", "待核对参考", "网页记忆中心", "仓库地图"):
            self.assertIsNotNone(RETIRED.search(word), word)
        for word in ("管家", "话题", "专项的话题", "后台", "同一路径", "还有 3 件事在做", "由管家转成专项", "规矩", "决定", "负责人记的",
                     "网页的「记忆」页", "常用路径"):
            self.assertIsNone(RETIRED.search(word), word)

    # (a)
    def test_no_card_of_the_golden_shows_a_retired_word(self):
        text = GOLDEN.read_text(encoding="utf-8") if GOLDEN.exists() else lzma.decompress(PACKED.read_bytes()).decode("utf-8")
        samples = json.loads(text)
        self.assertGreater(len(samples), 100)
        for name, card in samples.items():
            kept = [words for sample, words, _ in GOLDEN_ALLOWED if sample == name]
            self.assertClean([text for text in strings(card) if not any(words in text for words in kept)],
                             f"golden sample {name}")

    def test_the_words_are_read_from_the_glossary(self):
        """G1: the retired words are the glossary's 不再用 column, each qualified one decided in CONTEXT."""
        entries = glossary_words.parse(glossary_words.default_path().read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(entries), 45)
        self.assertLessEqual({"线程", "定时任务", "小模型判断", "执行设备", "长期约定"}, {entry.word for entry in entries})
        self.assertEqual(glossary_words.undecided(entries), [], "a retired word with a qualifier: say in CONTEXT how it is matched")
        self.assertFalse(set(glossary_words.CONTEXT) - {entry.word for entry in entries}, "CONTEXT names a word the glossary dropped")
        for word in ("定时任务", "小模型判断", "执行设备", "在 cron 里跑", "私聊区的卡", "并行的一路", "由快事升级成专项"):
            self.assertIsNotNone(RETIRED.search(word), word)
        for word in ("私聊里发一句", "升级到新版本", "主人答", "同一路径", "crontab 里", "main thread lock", "迁移数据"):
            self.assertIsNone(RETIRED.search(word), word)

    # (b)
    def test_the_butlers_rules_in_full_use_no_retired_word(self):
        for butler in ("", "1"):
            for extra in ({}, {"COVEY_KNOWLEDGE": "1", "COVEY_HISTORY_CMD": "/absolute/history"}):
                self.environment(**{"COVEY_BUTLER_RULES": butler, "COVEY_KNOWLEDGE": "", "COVEY_HISTORY_CMD": "", **extra})
                rules = prompts.butler_rules()
                self.assertTrue(rules.startswith("[管家规则]"), rules[:20])
                self.assertClean([rules, prompts.butler_message("快照", "消息")], f"butler rules (butler={butler!r}, {sorted(extra)})")
        self.assertClean([*prompts.AREA_OPENING, *prompts.SHARED_RULES, *prompts.BUTLER_RULES, prompts.AREA_RULE], "rule constants")
        self.assertClean(prompts.knowledge_rules(), "knowledge rules")

    def test_the_leads_rules_and_the_wake_up_note_use_no_retired_word(self):
        self.assertClean([project_lead.lead_rules(), *project_lead.IDENTITY, *project_lead.TOOL_RULES], "lead rules")
        for detail in project_lead.STYLE_CHOICES[project_lead.DETAIL]:
            for report in project_lead.STYLE_CHOICES[project_lead.REPORT]:
                self.assertClean([project_lead.lead_rules({"detail": detail, "report": report})], f"lead rules {detail} {report}")
        self.assertClean([project_loop.WAKE_TEXT, *project_lead.REPORT_WORDS.values()], "wake-up note")
        self.assertClean([butler_projects.lead_prompt("迁移账单", "把预算改成两倍", butler_handoff.Asked(said=(("加预算", 0),)))], "lead prompt")

    def test_what_a_topic_and_a_parallel_turn_are_told_use_no_retired_word(self):
        owner = butler_handoff.Asked(said=(("看看昨晚的失败", 1793790000.0),))
        lead = butler_handoff.Asked(lead="迁移账单")
        notes = []
        for kind in (butler_handoff.START, butler_handoff.NEXT, butler_handoff.STEER, butler_handoff.FORK):
            for who in (owner, lead):
                notes.append(butler_handoff.note(kind, label="T12", title="查日志", owner=who, source="T3"))
                notes.append(butler_handoff.thread_head(kind, who))
        notes.append(butler_handoff.handoff_prompt(butler_handoff.START, label="T12", title="查日志", task="看看昨晚的失败",
                                                 owner=owner))
        notes += [butler_tracks.FORK_NOTE, track_ledger.HEADER]
        self.assertClean(notes, "notes handed on")

    # (c)
    def test_every_tool_description_the_butler_and_the_lead_see_uses_no_retired_word(self):
        for extra in ({}, ALL_ON):
            listed = butler_tool_specs.listed(dict(extra))
            self.assertClean(tool_texts(listed), f"butler tools {sorted(extra)}")
        everything = (*butler_tool_specs.TOOLS, *butler_tool_specs.HISTORY_TOOLS,
                      *butler_tool_specs.PROJECT_TOOLS, *butler_tool_specs.TRIAGE_TOOLS, *butler_tool_specs.BUTLER_PROJECT_TOOLS)
        self.assertClean(tool_texts(everything), "all tools")
        self.assertClean(tool_texts(butler_tool_specs.lead_tools()), "lead tools")
        self.assertClean(tool_texts(butler_tool_specs.listed({butler_tool_specs.LEAD_ENV: "p1"})), "lead tools listed")
        self.assertClean(strings([butler_tool_specs.START_PROJECT, butler_tool_specs.SEND_PROJECT]), "project arguments")

    def test_the_butler_reads_the_boards_status_words(self):
        """#48: the words the butler reads are the words it says back. Its snapshot, topics_list and topic_read said
        等你回答 / 有结果未看 / 进行中 and 完成 / 失败 / 中断 while the cards say 等你 / 有结果没看 / 在做 and 做完 / 停住了
        (docs/ui.md 3, core/look.py STATES), so it told the owner "T12 失败了" of a card that said 停住了."""
        from covey.core import look, turn_words
        from covey.app.butler import butler_tools
        self.assertEqual([turn_words.GROUP_NAMES[key] for key in ("waiting", "result", "running")],
                         [look.word("waiting"), look.group_word("result"), look.word("running")])
        self.assertEqual(turn_words.RESULTS, {"done": look.word("done"), "failed": look.word("stopped"),
                                              "interrupted": look.word("stopped"), "cancelled": look.word("cancelled")})
        self.assertEqual(butler_tools.STEP_STATES["done"], look.word("done"))
        retired = ("等你回答", "需要你回答", "有结果未看", "做完没看", "进行中", "已完成", "执行失败", "已中断")
        self.environment(**ALL_ON)
        everything = (*butler_tool_specs.TOOLS, *butler_tool_specs.HISTORY_TOOLS,
                      *butler_tool_specs.PROJECT_TOOLS, *butler_tool_specs.TRIAGE_TOOLS, *butler_tool_specs.BUTLER_PROJECT_TOOLS)
        texts = [*tool_texts(everything), prompts.butler_rules(), project_lead.lead_rules(),
                 *turn_words.GROUP_NAMES.values(), *turn_words.RESULTS.values()]
        found = [(word, text[:40]) for text in texts for word in retired if word in text]
        self.assertEqual(found, [])

    def test_the_tools_say_when_the_butler_passes_project(self):
        """The two arguments say it in plain words: several topics over days, or the owner's own 开个专项 / 转成专项; else not."""
        for argument in (butler_tool_specs.START_PROJECT, butler_tool_specs.SEND_PROJECT):
            text = argument["description"]
            for phrase in ("几个话题", "开个专项", "转成专项", "拿不准"):
                self.assertIn(phrase, text)

    # (d)
    def test_no_string_in_the_code_shows_a_retired_word_except_the_listed_ones(self):
        found, used = [], set()
        for path in sorted((REPO / "covey").rglob("*.py")):
            relative = path.relative_to(REPO).as_posix()
            for line, text in literals(path):
                match = RETIRED.search(text)
                if not match:
                    continue
                allowed = [entry for entry in ALLOWED if entry[0] == relative and entry[1] in text]
                if allowed:
                    used.update(entry[:2] for entry in allowed)
                else:
                    found.append(f"{relative}:{line}: {match.group()!r} in {text[:60]!r}")
        self.assertEqual(found, [], "string literals with words docs/glossary.md retired (docstrings and comments are not checked)")
        self.assertEqual({entry[:2] for entry in ALLOWED}, used, "an ALLOWED entry no longer matches anything: remove it")

    def test_the_global_cards_say_no_retired_status_word(self):
        """B8 (T647): the 看板, 手上的事, the 专项卡, the status card and the 派发卡, then the conversation's cards (the task
        card and its 执行过程, the question, recovery and answer cards, 换配置's handoff) say a state in
        core/look.py STATES' words (停住了, 已停止, 做完, 等你, 在做 ...), in what they show (the golden samples) and in the code
        that draws them and what the butler reads of a turn."""
        for word in ("失败", "已完成", "执行失败", "等你回答：推哪几个？", "进行中", "已中断。", "⚠️ 失败 · 后端退出"):
            self.assertIsNotNone(STATUS_RETIRED.search(word), word)
        for word in ("完成标准", "发送失败", "停住了", "已停止", "做完", "等你", "要你定：推哪几个？", "被停止了", "重启打断"):
            self.assertIsNone(STATUS_RETIRED.search(word), word)
        text = GOLDEN.read_text(encoding="utf-8") if GOLDEN.exists() else lzma.decompress(PACKED.read_bytes()).decode("utf-8")
        samples = json.loads(text)
        self.assertGreater(len(samples), 400)
        found = [f"{name}: {match.group()!r} in {text[max(0, match.start() - 20):match.end() + 20]!r}"
                 for name, card in samples.items() for text in strings(card) for match in STATUS_RETIRED.finditer(text)]
        self.assertEqual(found, [], "golden samples of the global cards with a status word docs/glossary.md retired")
        found, used = [], set()
        for path in sorted((REPO / "covey").rglob("*.py")):
            relative = path.relative_to(REPO).as_posix()
            for line, text in shown_literals(path):
                for match in STATUS_RETIRED.finditer(text):
                    kept = [entry for entry in STATUS_EXEMPT if entry[0] == relative and entry[1] in text]
                    if kept:
                        used.update(entry[:2] for entry in kept)
                    else:
                        found.append(f"{relative}:{line}: {match.group()!r} in {text[:60]!r}")
        self.assertEqual(found, [], "string literals with a status word docs/glossary.md retired: say it as core/look.py "
                                    "STATES does, or list it in STATUS_EXEMPT with why")
        self.assertEqual({entry[:2] for entry in STATUS_EXEMPT}, used, "a STATUS_EXEMPT entry no longer matches anything: remove it")

    def test_the_glossary_is_in_the_repo_and_the_agents_file_points_to_it(self):
        self.assertTrue((REPO / "docs" / "glossary.md").is_file())
        self.assertIn("docs/glossary.md", (REPO / "AGENTS.md").read_text(encoding="utf-8")[:400])
        self.assertIn("docs/glossary.md", (REPO / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()


class OwnerWordTest(unittest.TestCase):
    """The user of the bot is 用户 in what a model reads and 你 in what he reads (docs/glossary.md 机器人的使用者): 主人 put
    the models in a servant's voice and went on into the repositories they wrote. What still says it reads old records or
    is a card's words chosen on a sample (docs/ui.md 第 12 节)."""

    # Each with why it stays: the head of a decision written before (read and left out), a stop's reason the page knows
    # by these words, two notes of answers given before (read as they were), the patterns that read either word in what
    # was written before the rename (a correction's note, app/web/web_said.py FIX; an item's gap, core/project_checklist.py
    # OWNER_GAP), the group cards' words (to change on a sample), the pattern 仓库出口检查 finds the old word by in what a
    # turn wrote into a repository (core/repo_check.py).
    KEPT = ("主人答", "主人定的", "主人停止", "替主人答的", "管家按主人的话代答", "(?:用户|主人)",
            "主人在网页上停了这个话题", "主人在网页工作台说", "(?<![物女男])主人",
            '"主人"')  # core/glossary_words.py CONTEXT: how the retired word itself is matched (by this test).

    def test_no_string_of_the_code_calls_the_user_the_owner(self):
        import io
        import tokenize
        root = Path(__file__).resolve().parent.parent
        found = []
        for path in sorted([*root.glob("covey/**/*.py"), *root.glob("bin/*.py"), *root.glob("scripts/*.py")]):
            source = path.read_text(encoding="utf-8")
            if "主人" not in source:
                continue
            docs = set()
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
                    first = node.body[0]
                    if isinstance(first, ast.Expr) and isinstance(getattr(first, "value", None), ast.Constant):
                        docs.update(range(first.lineno, first.end_lineno + 1))
            kinds = (tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", tokenize.STRING))
            for token in tokenize.generate_tokens(io.StringIO(source).readline):
                if token.type in kinds and token.start[0] not in docs and "主人" in token.string:
                    words = token.string
                    for kept in self.KEPT:
                        words = words.replace(kept, "")
                    if "主人" in words:
                        found.append(f"{path.relative_to(root)}:{token.start[0]}: {token.string[:80]}")
        self.assertFalse(found, "用户（给模型看的）或你（给人看的），不写主人：\n" + "\n".join(found))


class RuleWritingTest(unittest.TestCase):
    """How the rules ask a reply, a report and a handoff to read (docs/architecture.md 什么时候问, docs/projects.md 派活说明和汇报
    笔记): by what each is for, not as a layout to fill in, and in words the rules do not keep jargon of their own in (a model
    says back what its rules say: 口径 in 7 places of them, in 13 % of the replies)."""

    # The rules' own words that replies took up. A word the owner may say himself, quoted (“收口”), is what to look for.
    ECHOED = re.compile(r"收口|闭环|口径|终态|回读|摸底|墙钟|收官|零缺漏|拆线|咬合|攒批|状态包|主任务回复|问题控件|落盘|兜底|闪断|阻断|快闸"
                        r"|边车|幽灵背离|幽灵缺口|机队护栏|新鲜隔离|首验|(?<!最)终验(?!收)")
    OLD_LAYOUT = ("短小节", "一眼能扫完", "每项一行", "排成一眼")

    def texts(self):
        from covey.core import checkpoint, home, topic_first
        for switch in ("0", "1"):
            for extra in ({}, {"COVEY_PROJECT_TRIAGE": "1", "COVEY_COLLAB": "1"}):
                with mock.patch.dict(os.environ, {topic_first.SWITCH: switch, "COVEY_PROJECTS": "1", **extra}):
                    yield f"lead rules {switch} {sorted(extra)}", project_lead.lead_rules(noted=True)
                    yield f"butler rules {switch} {sorted(extra)}", prompts.butler_rules()
        yield "constraints", prompts.constraints("Claude Code")
        yield "butler constraints", prompts.constraints("Claude Code", butler=True)
        yield "lead constraints", prompts.constraints("Claude Code", lead=True)
        yield "proxy constraints", prompts.proxy_constraints("Claude Code")
        yield "reminders", prompts.RESUME_REMINDERS
        yield "butler reminders", prompts.resume_reminders(butler=True)
        yield "lead reminders", prompts.resume_reminders(lead=True)
        yield "home rules", home.RULES
        yield "home tasks readme", home.TASKS_TEXT
        for key, lines in home.RULE_LINES.items():
            for where, text in lines.items():
                yield f"home RULE_LINES[{key}][{where}]", text
        yield "checkpoint", checkpoint.checkpoint_rules()
        yield "checkpoint topic first", checkpoint.checkpoint_rules(topic_first=True)
        from covey.app.panels import revisits
        yield "revisit check rule", revisits.REVISIT_RULE + revisits.CHECK_RULE + revisits.SCHEDULE_HINT
        yield "wake-up", project_loop.WAKE_TEXT
        yield "owner start", project_loop.OWNER_START_TEXT
        yield "handoff", butler_handoff.lead_note(butler_handoff.START, "T12", "迁移账单", "话题")
        for tools in (
            (*butler_tool_specs.TOOLS, *butler_tool_specs.PROJECT_TOOLS, *butler_tool_specs.TRIAGE_TOOLS,
             *butler_tool_specs.BUTLER_PROJECT_TOOLS),
            butler_tool_specs.lead_tools(),
            butler_tool_specs.listed({"COVEY_PROJECTS": "1", "COVEY_TOPIC_FIRST": "1", "COVEY_PROJECT_TIDY": "suggest",
                                      "COVEY_HISTORY_CMD": "/abs/history", "COVEY_BUTLER_RULES": "1"}),
            butler_tool_specs.listed({"COVEY_PROJECT_LEAD": "1", "COVEY_PROJECTS": "1", "COVEY_TOPIC_FIRST": "1",
                                      "COVEY_COLLAB": "1", "COVEY_PROJECT_TRIAGE": "1", "COVEY_PROJECT_AUTOWAKE": "0"}),
        ):
            yield from (("tool", text) for text in tool_texts(tools))

    def test_the_rules_keep_none_of_the_words_replies_echo(self):
        found = [f"{where}: …{text[max(0, m.start() - 20):m.end() + 10]}…" for where, text in self.texts()
                 for m in self.ECHOED.finditer(text) if text[max(0, m.start() - 1):m.start()] != "“"]
        self.assertFalse(found, "\n".join(found))

    def test_core_rule_sources_avoid_echoed_jargon_and_internal_terms(self):
        from covey.core import home
        extra = re.compile(self.ECHOED.pattern + r"|现网|主检出")
        sources = [
            ("home.RULES", home.RULES),
            ("home.TASKS_TEXT", home.TASKS_TEXT),
            *((f"home.RULE_LINES[{k}][{w}]", v) for k, d in home.RULE_LINES.items() for w, v in d.items()),
            ("prompts.constraints", prompts.constraints("Claude Code")),
            ("prompts.butler_constraints", prompts.constraints("Claude Code", butler=True)),
            ("prompts.lead_constraints", prompts.constraints("Claude Code", lead=True)),
            ("prompts.butler_rules", prompts.butler_rules()),
            ("prompts.resume_topic", prompts.resume_reminders()),
            ("prompts.resume_butler", prompts.resume_reminders(butler=True)),
            ("prompts.resume_lead", prompts.resume_reminders(lead=True)),
            ("project_lead.lead_rules", project_lead.lead_rules(noted=True)),
            ("project_loop.WAKE_TEXT", project_loop.WAKE_TEXT),
            ("project_loop.OWNER_START_TEXT", project_loop.OWNER_START_TEXT),
            *(("butler_tool_specs", text) for env in (
                {"COVEY_PROJECTS": "1", "COVEY_TOPIC_FIRST": "1", "COVEY_PROJECT_TIDY": "suggest", "COVEY_BUTLER_RULES": "1"},
                {"COVEY_PROJECT_LEAD": "1", "COVEY_PROJECTS": "1", "COVEY_TOPIC_FIRST": "1", "COVEY_COLLAB": "1",
                 "COVEY_PROJECT_TRIAGE": "1"},
            ) for text in tool_texts(butler_tool_specs.listed(env))),
        ]
        # Internal status-prefix match against native_questions.py (never shown to the model).
        literal_exempt = {("covey/app/project/triage.py", "原生问题控件已重新投递")}
        for rel in (
            "covey/app/project/project_lead.py",
            "covey/app/project/project_loop.py",
            "covey/app/turns/repos_turn.py",
            "covey/app/turns/reply_polish.py",
            "covey/app/project/triage.py",
            "covey/core/project_checklist.py",
            "covey/core/project_actions.py",
            "covey/app/butler/butler_memory.py",
        ):
            for lineno, text in shown_literals(REPO / rel):
                if (rel, text) in literal_exempt:
                    continue
                sources.append((f"{rel}:{lineno}", text))
        found = [f"{where}: …{text[max(0, m.start() - 20):m.end() + 10]}…" for where, text in sources
                 for m in extra.finditer(text) if text[max(0, m.start() - 1):m.start()] != "“"]
        self.assertFalse(found, "\n".join(found))

    def test_resume_reminders_include_style_rule_and_tailor_by_role(self):
        with mock.patch.object(prompts.extensions, "setting", return_value=""):
            self.assertEqual(prompts.resume_reminders(), prompts.RESUME_REMINDERS)
        topic = prompts.resume_reminders()
        butler = prompts.resume_reminders(butler=True)
        lead = prompts.resume_reminders(lead=True)
        self.assertEqual(topic.splitlines()[:len(prompts.RESUME_HEAD)], list(prompts.RESUME_HEAD))
        for text in (topic, butler, lead):
            self.assertEqual(text.count(prompts.STYLE_RULE), 1)
            self.assertEqual(text.count(prompts.LANGUAGE_RULE), 1)
        for topic_only in ("接着这个话题做", "报告留在本地", "写进仓库的提交", "要确认之前，先把方案和决策背景写全",
                           prompts.SEARCH_RULE):
            self.assertIn(topic_only, topic)
            self.assertNotIn(topic_only, butler)
            self.assertNotIn(topic_only, lead)
        self.assertIn("<details>", topic)
        self.assertIn("<details>", lead)
        self.assertNotIn("<details>", butler)
        self.assertIn("叫醒轮回复不发给用户", lead)
        self.assertNotIn("叫醒轮回复不发给用户", butler)
        self.assertNotIn("叫醒轮回复不发给用户", topic)

    def test_a_reply_reads_by_what_it_is_for_not_by_a_layout(self):
        rules = prompts.constraints("Claude Code")
        for where, text in (("constraints", rules), ("reminders", prompts.RESUME_REMINDERS),
                            ("lead", project_lead.lead_rules())):
            for words in self.OLD_LAYOUT:
                self.assertNotIn(words, text, where)
        notes = "".join(tool_texts(butler_tool_specs.lead_tools()))  # A report note's own words (project_note).
        for words in self.OLD_LAYOUT:
            self.assertNotIn(words, notes)
        self.assertIn("两三条短列表", notes)
        for line in prompts.WRITING_RULES:
            self.assertIn(line, rules)
        # Four principles (the owner's choice: one default for everyone, the figures a reply oversteps counted by code,
        # core/reply_check.py, not stacked in words): conclusion first, laid out for a phone, details kept out, everyday words.
        self.assertEqual(len(prompts.WRITING_RULES), 4)
        joined = "".join(prompts.WRITING_RULES)
        for words in ("第一句写结论", "单独一行", "短列表", "加粗", "`<details>`", "本地报告", "跟谁比", "单位统一",
                      "7 到 8 位短号", "本机绝对路径", "MR/PR", "sidecar", "不逐词硬译", "不自造简称", "翻回平常话",
                      "半句白话解释"):
            self.assertIn(words, joined)
        for figure in ("六七十字", "1 到 2 句", "超过 4 列", "五六行"):  # Counted by code, not said.
            self.assertNotIn(figure, joined)
        self.assertLess(len(joined), 600)
        self.assertIn("本话题产物报告", butler_handoff.PLAIN_DELIVERY_ANCHOR)
        # The words to avoid are named by the report check (project_tools.report_fix), never in the rules a model copies.
        for words in ("现网", "裂脑", "零报错", "快闸", "三臂", "闪断", "阻断", "落盘", "兜底",
                      "边车", "幽灵背离", "机队护栏", "新鲜隔离", "首验", "终验"):
            self.assertNotIn(words, joined)
            self.assertNotIn(words, project_lead.REPORT_RULE)
        for words in ("单独一行", "两三条短列表", "明细在 T12"):
            self.assertIn(words, project_lead.REPORT_RULE)
        for bad in ("已核对", "零缺漏", "需要说明的是", "仅供参考", "已按规则执行"):
            self.assertNotIn(bad, joined)
        self.assertIn("第一句写结论", prompts.RESUME_REMINDERS)
        self.assertIn("同事之间的日常说法", prompts.RESUME_REMINDERS)
        self.assertIn("<details>", prompts.RESUME_REMINDERS)
        self.assertIn("<details>", prompts.RICH_RULE)
        self.assertIn("只在长交付或方案对比时用", prompts.RICH_RULE)
        self.assertNotIn(prompts.RICH_RULE, prompts.constraints("Claude Code", lead=True))
        self.assertIn("`<details>`", prompts.constraints("Claude Code", lead=True))  # Its details fold, in the principles.

    def test_the_read_only_lead_and_the_butler_carry_no_rule_of_a_topics_own(self):
        """A lead only reads and keeps no checkpoint, the butler answers in seconds and hands work out: neither writes a
        local report, commits, searches a tree or stops a command, and a lead asks with project_ask, not in its thread. Their
        constraints said all of it, and some of it against their own rules (core/checkpoint.py LEAD_RULE)."""
        topic = prompts.constraints("Claude Code")
        for words in ("artifacts", "提交说明", "kill -TERM", "timeout --kill-after", "要追问就在这里问", "报告和 diff 留在本地"):
            self.assertIn(words, topic)
        for role in ({"lead": True}, {"butler": True}):
            text = prompts.constraints("Claude Code", **role)
            for words in ("artifacts", "提交说明", "MR/PR", "代码注释", "kill -TERM", "timeout --kill-after", "134/137",
                          "要追问就在这里问", "报告和 diff 留在本地", "本地报告"):
                self.assertNotIn(words, text, (role, words))
            reminders = prompts.resume_reminders(**role)
            self.assertNotIn(prompts.SEARCH_RULE, reminders, role)
            self.assertNotIn("进程组", reminders, role)
        self.assertIn(prompts.SEARCH_RULE, prompts.resume_reminders())

    def test_the_polish_and_the_rules_say_the_same_of_details_and_list_no_banned_words(self):
        """The polish prompt said never to put details into <details> while the rules said to fold them there, and it
        listed some 30 words to avoid, which a model says back (a rule's own words: T1261)."""
        from covey.app.turns import reply_polish
        text = reply_polish.POLISH_SYSTEM
        # A digest leaves <details> in the full draft beside it, as the rules leave details out of the reply's body.
        self.assertIn("<details> 折叠块也不带", text)
        self.assertNotIn("绝不要把", text)
        for word in ("落地", "补捞", "封盘", "全绿", "闭环", "口径", "收口", "兜底", "现网", "裂脑", "拍板", "主人"):
            self.assertNotIn(word, text)

    def test_a_wake_up_turn_writes_a_few_lines_of_what_it_did(self):
        for text in (project_loop.WAKE_TEXT, project_lead.lead_rules()):
            self.assertIn("只写几行调度记录", text)
            self.assertIn("调了什么、在等什么", text)
        self.assertIn("不写给人看的汇报", project_loop.WAKE_TEXT)
        self.assertIn("project_note 标 report", project_loop.WAKE_TEXT)

    def test_a_handoff_says_four_things_plainly(self):
        from covey.core import topic_first
        for switch in ("0", "1"):
            with mock.patch.dict(os.environ, {topic_first.SWITCH: switch}):
                rules = project_lead.lead_rules()
            for part in (prompts.HANDOFF_FOUR, prompts.HANDOFF_PLAIN, prompts.HANDOFF_EXAMPLE):
                self.assertIn(part, rules, switch)
        for words in ("要做成什么", "已知什么", "边界", "怎么算做完"):
            self.assertIn(words, prompts.HANDOFF_FOUR)
        for words in ("施压", "“方案定为 B”", "只取事实和数字", "翻回平常话"):
            self.assertIn(words, prompts.HANDOFF_PLAIN)
        with mock.patch.dict(os.environ, {"COVEY_COLLAB": "1"}):
            self.assertIn("不拼硬译简称", project_lead.lead_rules())
        for words in ("严禁", "务必", "立即", "拍板", "红线", "**"):
            self.assertNotIn(words, prompts.HANDOFF_PLAIN)
            self.assertNotIn(words, prompts.HANDOFF_EXAMPLE)
        self.assertIn(prompts.HANDOFF_PLAIN, prompts.SHARED_RULES[2])  # The butler's handoffs too.
        self.assertIn("第一句写结论或要他定的事", project_lead.REPORT_RULE)
        self.assertIn(project_lead.REPORT_RULE, project_lead.lead_rules())

    def test_prompts_stay_readable_without_mega_paragraphs(self):
        from covey.app.memory import memory_learn
        from covey.app.project import project_sorter
        from covey.core import checkpoint

        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TRIAGE": "1", "COVEY_COLLAB": "1"}):
            checked = {
                "constraints": prompts.constraints("Claude Code"),
                "butler_rules": prompts.butler_rules(),
                "lead_rules": project_lead.lead_rules(noted=True),
                "checkpoint": checkpoint.checkpoint_rules(topic_first=True),
                "project_sorter": project_sorter.JUDGE_SYSTEM,
                "memory_learn": memory_learn.SYSTEM,
            }
        for name, text in checked.items():
            for lineno, line in enumerate(text.splitlines(), 1):
                self.assertLessEqual(len(line), 500, f"{name}:{lineno} line too long ({len(line)} chars): {line[:60]!r}")
                parens = line.count("（") + line.count("(")
                self.assertLessEqual(parens, 8, f"{name}:{lineno} too many parens ({parens}): {line[:60]!r}")
