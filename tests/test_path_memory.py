"""常用路径进记忆 (T994): the owner's explicit words (``covey repo add|set|remove``, the butler's ``repos_edit``) done once the turn
ends with a receipt and 不对 on the answer card (app/launch/path_notes.py, core/path_memory.py), the light hint of an empty map with 记下 and
不用, the observation ledger (core/path_ledger.py) instead of a silent write to repos.json, and 整理记忆's items of 待审核 of type path
(proposals, 采纳 with the 用途 changed, 不要, 撤销) on the web page's 记忆 and the 设置 card's."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context, make_job
from support.git import commit_all, init_git_repo
from support.records import write_job, write_topic
from covey.app.turns import repos_turn
from covey.app.web import web_memory
from covey.app.butler import butler_tools
from covey.app.launch import path_notes
from covey.app.memory import memory_collect, memory_tidy
from covey.cards import answer_card as cards
from covey.cards import welcome as welcome_cards
from covey.core import butler_requests, checkpoint, memstore, path_ledger, path_memory, path_probe, repomap, topic_repos
from covey.core.jobs import find_job_record
from covey.core.run_dir import run_dir

URL = "https://covey.example.test"
CHAT, TOPIC, OTHER = "oc_dm", "abcdef1234567890", "fedcba0987654321"
DAY = 86400.0
TEMP_ROOTS = path_memory.TEMP_ROOTS


def text_of(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def make_git(root: Path, readme="") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    init_git_repo(root)
    if readme:
        (root / "README.md").write_text(readme, encoding="utf-8")
    (root / "a.txt").write_text("x\n", encoding="utf-8")
    commit_all(root)
    return root


class Base(unittest.TestCase):
    """A data root, a state directory, a home and a work directory of their own; the temporary roots the tests' directories
    are under (/dev/shm, or /tmp) not counted as temporary (core/path_memory.py TEMP_ROOTS)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data, self.state, self.home, self.work = (self.root / name for name in ("data", "state", "home", "work"))
        for folder in (self.data, self.state, self.home, self.work):
            folder.mkdir()
        patcher = mock.patch.dict(os.environ, {**{k: v for k, v in os.environ.items() if not k.startswith(("COVEY_", "LARK_BRIDGE_"))},
                                               "COVEY_DATA_HOME": str(self.data)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(path_memory, "TEMP_ROOTS", ())  # The tests' own directories may be under /tmp.
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch("covey.core.web_sync.page_url", return_value=URL)
        patcher.start()
        self.addCleanup(patcher.stop)
        topic_repos.cache.clear()
        memstore._cache.clear()
        self.logs, self.shown = [], []
        self.runtime = SimpleNamespace(log=self.logs.append, access=SimpleNamespace(owner_turn=lambda chat, sender: True))
        self.ctx = make_context(self.root, default_workdir=self.home, workdir=self.home, state_dir=self.state, topic_id=TOPIC)
        patcher = mock.patch.object(memory_collect.answer_cards, "put_memory",
                                    lambda state, profile, messenger, key, element, log, **kw: self.shown.append(element))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(memory_collect, "after_ack", lambda work: work())
        patcher.start()
        self.addCleanup(patcher.stop)

    def empty_map(self):
        repomap.write(self.state, [])

    def turn(self, message="om_1", job_id=7, *, text="", topic=TOPIC, status="done"):
        """A turn's job and record, and its run directory (core/run_dir.py) for ``covey repo``'s edits."""
        job = make_job(job_id=job_id, message_id=message, chat_id=CHAT, topic_id=topic, user_text=text)
        write_job(self.state, message, job_id=job_id, message_id=message, chat_id=CHAT, topic_id=topic, status=status,
                  user_text=text, sender_id="ou_owner")
        directory = run_dir(self.state, message)
        directory.mkdir(parents=True, exist_ok=True)
        return job, directory

    def cli(self, directory, *argv):
        """``covey repo …`` run in the turn whose run directory is ``directory``: (exit status, what it printed)."""
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        env = {"COVEY_STATE": str(self.state), "COVEY_HOME": str(self.home), "COVEY_TOPIC": TOPIC, "COVEY_TASK_DIR": str(directory)}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = repomap.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def record(self, message="om_1"):
        return find_job_record(self.state, message)

    def click(self, entry_id, kind, message="om_1", job_id=7):
        event = {"event_id": "ev1", "chat_id": CHAT, "message_id": "om_card",
                 "action_value": {"kind": kind, "topic_id": TOPIC, "job_id": str(job_id), "entry_id": entry_id}}
        if kind == cards.MEMORY_ACCEPT_KIND:
            return memory_collect.accept_click(self.runtime, object(), self.ctx, event)
        host = SimpleNamespace(messenger=object(), runtime=self.runtime)
        return memory_collect.undo(host, self.ctx, event)


class DescribeTests(Base):
    """core/path_memory.py describe: a directory's 用途 from its own guide, bounded, never a secret, '' when none says it."""

    def test_the_title_after_its_name_then_the_first_sentence_then_a_describing_line_of_the_rules(self):
        one = self.work / "one"
        one.mkdir()
        (one / "README.md").write_text("# one：推荐服务的排序层\n\n别的话。\n", encoding="utf-8")
        self.assertEqual(path_memory.describe(one), "推荐服务的排序层")
        two = self.work / "two"
        two.mkdir()
        (two / "README.md").write_text('<p align="center"><img src="x.svg"></p>\n\n[![CI](b.svg)](x)\n\n'
                                       "**一个人，带一支编程 Agent 队伍。** 你在飞书里说一句话。\n", encoding="utf-8")
        self.assertEqual(path_memory.describe(two), "一个人，带一支编程 Agent 队伍")
        three = self.work / "three"
        three.mkdir()
        (three / "AGENTS.md").write_text("# 合并约定\n\n名词以 docs/glossary.md 为准。\n\n这个仓库是数据清洗脚本。\n", encoding="utf-8")
        self.assertEqual(path_memory.describe(three), "这个仓库是数据清洗脚本", "规矩文件里只取说它是什么的一句")
        four = self.work / "four"
        four.mkdir()
        (four / "README.md").write_text("password=hunter2-demo\n", encoding="utf-8")
        self.assertEqual(path_memory.describe(four), "", "像密钥的一行不取")
        self.assertEqual(path_memory.describe(self.work / "none"), "")
        five = self.work / "five"
        five.mkdir()
        (five / "README.md").write_text("说" * 9000, encoding="utf-8")  # More than GUIDE_BYTES: only its head is read.
        self.assertLessEqual(len(path_memory.describe(five)), path_probe.NOTE_CHARS)
        self.assertEqual(path_probe.NOTE_CHARS, path_memory.NOTE_MAX, "自动取的用途和输入框一样长")

    def guide(self, text, name="README.md") -> str:
        where = self.work / f"g{len(list(self.work.iterdir()))}"
        where.mkdir()
        (where / name).write_text(text, encoding="utf-8")
        return path_memory.describe(where)

    def test_a_paragraph_wrapped_by_hand_is_read_whole_as_a_page_shows_it(self):
        """T1098: the line a README wraps a sentence at is no end of it: nothing between two CJK characters, a space elsewhere."""
        self.assertEqual(self.guide("# AutoData\n\nAutoData 在攻克 Benchmark 的过程中，把经验沉淀为可执行、可验证的\n"
                                    "Benchmark Task 和 Agent Skills。\n\n仓库依赖内部服务。\n"),
                         "AutoData 在攻克 Benchmark 的过程中，把经验沉淀为可执行、可验证的 Benchmark Task 和 Agent Skills")
        self.assertEqual(self.guide("# x\n\n这个工具把各网关的额度\n汇成一个入口。还有别的。\n"), "这个工具把各网关的额度汇成一个入口")
        self.assertEqual(self.guide("# Mariana\n\n[Mariana](https://docs.example.test/m) is\nthe **pretraining** stack for "
                                    "large models,\ne.g. vision ones. It bundles a runtime.\n"),
                         "Mariana is the pretraining stack for large models, e.g. vision ones")
        self.assertEqual(self.guide("# x\n\n> 从轨迹还原出训练数据\n> **一条数据 = `(history, snapshot)`**\n"), "从轨迹还原出训练数据",
                         "引用里另起一行的粗体是另一句，不拼进来")
        self.assertEqual(self.guide("Repo Title\n==========\n\nRepo Title is a tool\nfor ranking.\n"), "Repo Title is a tool for ranking")

    def test_a_long_sentence_ends_whole_at_a_semicolon_or_at_a_clause_marked(self):
        long_one = "EnvPilot 管理强化学习训练用的题目：" + "、".join(f"第{n}类题目的稳定身份（ID{n}）" for n in range(1, 8)) + "。别的。"
        self.assertEqual(self.guide(f"# x\n\n{long_one}\n"), long_one.split("。")[0], "120 到 200 字的一句整句保留")
        self.assertGreater(len(long_one.split("。")[0]), path_probe.WHOLE_CHARS)
        clauses = "；".join(["读、对比、发布网关配置，确认网关加载" + "甲" * 30] * 5) + "。"
        self.assertEqual(self.guide(f"# x\n\n{clauses}\n"), "；".join(clauses.split("；")[:2]), "太长的在分号处整句收住")
        endless = "，".join(["这一段没有句号也没有分号只有逗号"] * 20)
        found = self.guide(f"# x\n\n{endless}\n")
        self.assertTrue(found.endswith("这一段没有句号也没有分号只有逗号…"), found)
        self.assertLessEqual(len(found), path_probe.NOTE_CHARS)
        with mock.patch.object(path_probe, "GUIDE_BYTES", 80):  # The read stops inside the paragraph: its last line is dropped.
            cut = self.guide("# x\n\n一二三四五六七八九十，一二三四五六七八九十\n一二三四五六七八九十，一二三\n四五六七八九十。\n")
        self.assertEqual(cut, "一二三四五六七八九十，一二三四五六七八九十…")

    def test_lists_code_tables_and_comments_are_no_part_of_a_paragraph(self):
        self.assertEqual(self.guide("# x\n\n- 第一项写得很长\n  续行不是正文\n\n  列表里的段也不是\n\n真正的说明在这里。\n"), "真正的说明在这里")
        self.assertEqual(self.guide("# x\n\n```\n这是代码。\n```\n\n    缩进的代码也不算。\n\n<!--\n注释里的话。\n-->\n真正的说明。说明二。\n"), "真正的说明")
        self.assertEqual(self.guide("# x\n\n| 列 | 说明 |\n| --- | --- |\n| a | b |\n\n表格之后的话。\n"), "表格之后的话")
        self.assertEqual(self.guide("# x\n\nEnglish · [简体中文](README.zh-CN.md)\n\n[文档](#a) · [示例](#b)\n\n一个排序服务。\n"),
                         "一个排序服务", "一行语言切换、导航链接不是说明")
        self.assertEqual(self.guide("# x\n\nProject docs:\n- [Handbook](h)\n\nx is a ranker.\n"), "x is a ranker", "列表前的短标签不取")
        self.assertEqual(self.guide("# x\n\nThis package runs the replay flow without changing the entry point:\n\n1. load\n"),
                         "This package runs the replay flow without changing the entry point", "引出列表的一整句照取")
        self.assertEqual(self.guide('<div align="center">\n\n### One agent for everything you do.<br>It knows you.\n\n</div>\n'),
                         "One agent for everything you do", "写成标题的标语")

    def test_a_readme_says_what_it_is_before_its_sections_and_never_how_to_install(self):
        self.assertEqual(self.guide("# x\n\n## Development Setup\n\nTo build the image for the portal service.\n"), "")
        self.assertEqual(self.guide("# 安装依赖\n\n本项目使用 uv 管理依赖。\n"), "", "通篇讲安装的 README 不取")
        self.assertEqual(self.guide("# 测试平台\n\n测试平台管理回归用例。\n"), "测试平台管理回归用例", "只是名字像的标题照读")
        self.assertEqual(self.guide("# x\n\n## 简介\n\nx 是推荐服务的排序层。\n"), "x 是推荐服务的排序层")
        self.assertEqual(self.guide("# x\n\n## 当前状态\n\n截至今天已完成两项。\n"), "", "不是讲它是什么的一节")
        self.assertEqual(self.guide("# 开发指南\n\n本文档为 Agent 提供仓库的架构概览。\n\n## 测试\n\n本项目使用 pytest。\n\n"
                                    "这个仓库是 SWALM 的 Agent 框架。\n", name="AGENTS.md"), "",
                         "规矩文件里说文件自己的、讲测试那节里的都不取")
        self.assertEqual(self.guide("# 开发指南\n\n本文档为 Agent 提供仓库的架构概览。这个仓库是 SWALM 的 Agent 框架。\n",
                                    name="AGENTS.md"), "这个仓库是 SWALM 的 Agent 框架")


class EligibleTests(Base):
    """What may be noted or proposed: never the home or a parent of it, /tmp, the data root and the home's run roots, a
    worktree, a path of the map or under one, one the owner said 不用 to."""

    def test_each_reason(self):
        home = str(self.home)
        self.assertEqual(path_memory.eligible(str(self.work / "foo"), home=home), "")
        self.assertEqual(path_memory.eligible(home, home=home), "home")
        self.assertEqual(path_memory.eligible(str(self.root), home=home), "home")
        with mock.patch.object(path_memory, "TEMP_ROOTS", TEMP_ROOTS):
            self.assertEqual(path_memory.eligible("/tmp/draft/x", home=home), "temp")
            self.assertEqual(path_memory.eligible("/dev/shm/x/y", home=home), "temp")
        self.assertEqual(path_memory.eligible(str(self.data / "x"), home=home, skip=(str(self.data),)), "skip")
        self.assertEqual(path_memory.eligible(str(self.work / "foo"), linked=True), "worktree")
        self.assertEqual(path_memory.eligible(str(self.data / "worktrees" / "T1-abcdefgh" / "covey")), "worktree")
        self.assertEqual(path_memory.eligible(str(self.work / "foo" / "src"), listed=[str(self.work / "foo")]), "listed")
        self.assertEqual(path_memory.eligible(str(self.work / "foo"), ignored=[str(self.work / "foo")]), "ignored")
        self.assertEqual(path_memory.eligible(str(self.work / "x-data")), "excluded")


class LedgerTests(Base):
    """core/path_ledger.py: a path seen in several topics once each, bounded, the ignored ones never noted."""

    def test_topics_are_kept_once_each_and_the_counts_by_how(self):
        foo = str(self.work / "foo")
        for topic, how in ((TOPIC, "read"), (TOPIC, "write"), (OTHER, "mention")):
            path_ledger.observe(self.state, [{"path": foo, "name": "foo", "kind": "git", "how": how}], topic=topic, job="j", now=10.0)
        row = path_ledger.read(self.state)["paths"][foo]
        self.assertEqual((row["topics"], row["reads"], row["writes"], row["mentions"]), ([TOPIC, OTHER], 1, 1, 1))
        path_ledger.ignore(self.state, foo)
        self.assertNotIn(foo, path_ledger.read(self.state)["paths"])
        self.assertEqual(path_ledger.observe(self.state, [{"path": foo, "name": "foo", "how": "read"}], topic=TOPIC), 0)

    def test_old_rows_go_and_the_rows_are_bounded(self):
        now = 1000 * DAY
        path_ledger.observe(self.state, [{"path": "/w/old", "how": "read"}], topic=TOPIC, now=now - 61 * DAY)
        with mock.patch.object(path_ledger, "MAX_PATHS", 3):
            for index in range(5):
                path_ledger.observe(self.state, [{"path": f"/w/p{index}", "how": "read"}], topic=TOPIC, now=now + index)
        self.assertEqual(sorted(path_ledger.read(self.state)["paths"]), ["/w/p2", "/w/p3", "/w/p4"])


class SettleTests(Base):
    """A turn that wrote a git repository the map does not list: the ledger notes it, repos.json never takes it in (T994)."""

    def test_an_unlisted_repository_written_goes_to_the_ledger_not_the_map(self):
        listed = make_git(self.home / "core")
        draft = make_git(self.home / "draft")
        repomap.write(self.state, [repomap.Repo(name="core", path=str(listed))])
        write_topic(self.state, {"home_start": True, "topic_number": 3}, topic_id=TOPIC)
        job = make_job(job_id=7, message_id="om_1", chat_id=CHAT, topic_id=TOPIC)
        job.tool_trace = {"steps": {"0": {"title": "修改文件", "detail": f"{draft}/a.txt", "status": "done"},
                                    "1": {"title": "读取文件", "detail": f"{listed}/a.txt", "status": "done"}}, "children": {}}
        ctx = make_context(self.root, default_workdir=self.home, workdir=self.home, state_dir=self.state, topic_id=TOPIC)
        repos_turn.settle(ctx, job, None)
        self.assertEqual([repo.name for repo in repomap.read(self.state)], ["core"], "没登记的仓库不进常用路径")
        self.assertGreater(repomap.read(self.state)[0].last_used, 0, "登记的照样记最近用过")
        row = path_ledger.read(self.state)["paths"][str(draft)]
        self.assertEqual((row["topics"], row["writes"], row["last_job"]), ([TOPIC], 1, "om_1"))

    def test_note_used_takes_in_nothing_the_map_does_not_list(self):
        repomap.write(self.state, [repomap.Repo(name="a", path="/absolute/a")])
        repomap.note_used(self.state, [topic_repos.TopicRepo(name="a", path="/absolute/a"),
                                       topic_repos.TopicRepo(name="b", path="/absolute/b", mode="write")], now=5.0)
        self.assertEqual([(r.name, r.last_used) for r in repomap.read(self.state)], [("a", 5.0)])


class ExplicitTests(Base):
    """``covey repo add|set|remove`` written by the turn, done by the Bridge once it ends, with a receipt and 不对."""

    def test_add_with_a_purpose_is_done_at_the_turns_end_and_wrong_takes_it_back(self):
        foo = make_git(self.work / "foo", readme="# foo：排序服务\n")
        (foo / "src").mkdir()
        self.empty_map()
        job, directory = self.turn(text=f"记住我项目在 {foo}，做推荐服务的")
        code, said = self.cli(directory, "add", str(foo / "src"), "做推荐服务的")
        self.assertEqual(code, 0, said)
        self.assertIn("已登记", said)
        self.assertEqual(repomap.read(self.state), [], "命令本身不改常用路径")
        path_notes.collect(self.runtime, object(), job, self.ctx)
        [repo] = repomap.read(self.state)
        self.assertEqual((repo.name, repo.path, repo.note, repo.kind, repo.added_by), ("foo", str(foo), "做推荐服务的", "git", "owner"))
        [note] = self.record()["repo_notes"]
        self.assertEqual((note["kind"], note["text"]), (path_notes.DONE, "已记下常用路径：foo（做推荐服务的）"))
        line = text_of(self.shown[-1])
        self.assertIn("已记下常用路径：foo（做推荐服务的）", line)
        self.assertIn('"不对"', line)
        self.assertIn(f"{URL}/settings/workspace?path=foo", line)
        self.assertIn('"去工作空间"', line)
        self.assertNotIn("details", line)
        path_notes.collect(self.runtime, object(), job, self.ctx)  # Once a job.
        self.assertEqual(len(self.record()["repo_notes"]), 1)
        self.click(note["entry_id"], cards.MEMORY_WRONG_KIND)
        self.assertEqual(repomap.read(self.state), [])
        [after] = self.record()["repo_notes"]
        self.assertEqual(after["kind"], path_notes.UNDONE)
        self.assertNotIn('"不对"', text_of(self.shown[-1]))

    def test_without_words_the_purpose_comes_from_its_readme(self):
        foo = make_git(self.work / "foo", readme="# foo：排序服务\n")
        self.empty_map()
        job, directory = self.turn()
        code, said = self.cli(directory, "add", str(foo))
        self.assertIn("用途按它的说明写成：排序服务", said)
        path_notes.collect(self.runtime, object(), job, self.ctx)
        self.assertEqual(repomap.read(self.state)[0].note, "排序服务")

    def test_set_status_and_purpose_and_remove(self):
        foo = make_git(self.work / "foo")
        repomap.write(self.state, [repomap.Repo(name="foo", path=str(foo), note="旧")])
        job, directory = self.turn()
        self.assertEqual(self.cli(directory, "set", "foo", "只读")[0], 0)
        self.assertEqual(self.cli(directory, "set", "foo", "推荐", "服务")[0], 0)
        path_notes.collect(self.runtime, object(), job, self.ctx)
        [repo] = repomap.read(self.state)
        self.assertEqual((repo.status, repo.note), ("readonly", "推荐 服务"))
        texts = [note["text"] for note in self.record()["repo_notes"]]
        self.assertEqual(texts, ["已改常用路径：foo（只读）", "已改常用路径：foo（用途：推荐 服务）"])
        job2, directory2 = self.turn("om_2", 8)
        self.assertEqual(self.cli(directory2, "remove", "foo")[0], 0)
        path_notes.collect(self.runtime, object(), job2, self.ctx)
        self.assertEqual(repomap.read(self.state), [])
        self.assertEqual(self.record("om_2")["repo_notes"][0]["text"], "已从常用路径去掉：foo（目录没动）")

    def test_the_command_refuses_what_cannot_be_done(self):
        repomap.write(self.state, [])
        _, directory = self.turn()
        self.assertNotEqual(self.cli(directory, "add", "relative/x")[0], 0)
        code, said = self.cli(directory, "add", str(self.work / "missing"))
        self.assertIn("目录不存在", said)
        self.assertNotEqual(self.cli(directory, "set", "nope", "只读")[0], 0)
        self.assertEqual(topic_repos.edits(directory), [])
        self.assertEqual(topic_repos.requests(directory), [], "改常用路径的请求不当作 use")

    def test_a_turn_not_the_owners_changes_nothing(self):
        foo = make_git(self.work / "foo")
        self.empty_map()
        job, directory = self.turn()
        self.cli(directory, "add", str(foo))
        self.runtime.access.owner_turn = lambda chat, sender: False
        path_notes.collect(self.runtime, object(), job, self.ctx)
        self.assertEqual(repomap.read(self.state), [])
        self.assertTrue(any("not-owner" in line for line in self.logs))

    def test_a_device_not_listed_is_refused_and_never_added(self):
        self.empty_map()
        with mock.patch.dict(os.environ, {"COVEY_DEVICES": "1"}):
            with self.assertRaisesRegex(path_memory.PathError, "不在设备名单里"):
                path_memory.add(self.state, "gpu9:/data/x")
        self.assertEqual(repomap.read(self.state), [])

    def test_the_butlers_tool_does_it_at_once_with_its_receipt(self):
        foo = make_git(self.work / "foo", readme="# foo：排序服务\n")
        self.empty_map()
        write_job(self.state, "bk-1", job_id=9, chat_id=CHAT, topic_id="main", status="running")
        env = SimpleNamespace(state_dir=self.state, topics=SimpleNamespace(harnesses={}, default=""))
        call = lambda args: butler_tools.TOOLS["repos_edit"](env, butler_requests.Request("r1", "repos_edit", args, "bk-1", 1.0))
        answer = call({"action": "add", "path": str(foo)})
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["text"], "已记下常用路径：foo（排序服务）")
        self.assertEqual(call({"action": "set", "name": "foo", "status": "frozen"})["text"], "已改常用路径：foo（已冻结）")
        self.assertFalse(call({"action": "set", "name": "foo"})["ok"])
        self.assertFalse(call({"action": "remove", "name": "nope"})["ok"])
        self.assertEqual([note["kind"] for note in find_job_record(self.state, "bk-1")["repo_notes"]],
                         [path_notes.DONE, path_notes.DONE, path_notes.FAILED])
        self.assertEqual(repomap.read(self.state)[0].status, "frozen")


class HintTests(Base):
    """The light hint of an empty map: one line with 记下 and 不用 for the first project named or worked in, at most twice in all."""

    def test_a_named_project_gets_one_hint_and_take_writes_it_with_its_purpose(self):
        foo = make_git(self.work / "foo", readme="# foo：推荐服务的排序层\n")
        self.empty_map()
        job, _ = self.turn(text=f"看看 {foo}/a.txt 是怎么回事")
        path_notes.collect(self.runtime, object(), job, self.ctx)
        [note] = self.record()["repo_notes"]
        self.assertEqual((note["kind"], note["text"]), (path_notes.HINT, "发现新仓库 foo，要记进记忆里的常用路径吗？"))
        line = text_of(self.shown[-1])
        self.assertEqual((line.count('"记下"'), line.count('"不用"')), (1, 1))
        self.assertIn(cards.MEMORY_ACCEPT_KIND, line)
        self.assertEqual(path_ledger.read(self.state)["paths"][str(foo)]["mentions"], 1, "提到的也记进账本")
        self.assertEqual(self.click(note["entry_id"], cards.MEMORY_ACCEPT_KIND), "memory_accept")
        [repo] = repomap.read(self.state)
        self.assertEqual((repo.name, repo.note), ("foo", "推荐服务的排序层"))
        [after] = self.record()["repo_notes"]
        self.assertEqual((after["kind"], after["text"]), (path_notes.DONE, "已记下常用路径：foo（推荐服务的排序层）"))
        self.assertIn('"不对"', text_of(self.shown[-1]))
        self.assertEqual(self.click(note["entry_id"], cards.MEMORY_ACCEPT_KIND), "memory_accept_done")

    def test_skip_puts_the_path_on_the_ignored_list_and_the_hints_stop_at_two(self):
        paths = [make_git(self.work / name) for name in ("p1", "p2", "p3")]
        self.empty_map()
        job, _ = self.turn(text=f"在 {paths[0]} 里改")
        path_notes.collect(self.runtime, object(), job, self.ctx)
        [note] = self.record()["repo_notes"]
        self.click(note["entry_id"], cards.MEMORY_WRONG_KIND)
        self.assertEqual(self.record()["repo_notes"][0]["kind"], path_notes.IGNORED)
        self.assertIn(str(paths[0]), path_ledger.ignored(self.state))
        job, _ = self.turn("om_2", 8, text=f"还是 {paths[0]}")
        path_notes.collect(self.runtime, object(), job, self.ctx)
        self.assertEqual(self.record("om_2").get("repo_notes", []), [], "说过不用的不再提")
        for index, (message, where) in enumerate((("om_3", paths[1]), ("om_4", paths[2]))):
            job, _ = self.turn(message, 9 + index, text=f"看 {where}")
            path_notes.collect(self.runtime, object(), job, self.ctx)
        self.assertEqual([len(self.record(m).get("repo_notes", [])) for m in ("om_3", "om_4")], [1, 0], "一共最多提两次")
        self.assertNotIn("repo_collected", self.record("om_4"), "没话可说的一轮不再写任务记录")

    def test_no_hint_once_the_map_has_a_path_nor_for_the_home_tmp_or_a_worktree(self):
        foo = make_git(self.work / "foo")
        tree = self.work / "tree"
        tree.mkdir()
        (foo / ".git" / "worktrees" / "tree").mkdir(parents=True)
        (foo / ".git" / "worktrees" / "tree" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (tree / ".git").write_text(f"gitdir: {foo}/.git/worktrees/tree\n", encoding="utf-8")  # A linked worktree of foo.
        job, _ = self.turn(text=f"看 {self.home} 和 /tmp/x 和 {foo}")
        repomap.write(self.state, [repomap.Repo(name="core", path=str(self.work / "core"))])
        path_notes.collect(self.runtime, object(), job, self.ctx)
        self.assertEqual(self.record().get("repo_notes", []), [])
        self.empty_map()
        job, _ = self.turn("om_2", 8, text=f"看 {self.home} 和 /tmp/x 和 {tree}")
        path_notes.collect(self.runtime, object(), job, self.ctx)
        self.assertEqual(self.record("om_2").get("repo_notes", []), [], "主目录、/tmp、worktree 都不提")


class TidyTests(Base):
    """整理记忆's part (core/path_memory.py proposals): 待审核 items of type path, decided on the page or the 设置 card."""

    def setUp(self):
        super().setUp()
        self.now = time.time()

    def ledger(self, where, topics):
        for topic in topics:
            path_ledger.observe(self.state, [{"path": str(where), "name": where.name, "kind": "git", "how": "read"}],
                                topic=topic, job="j", now=self.now)

    def test_two_topics_propose_a_path_one_topic_does_not(self):
        foo, bar = make_git(self.work / "foo", readme="# foo：推荐服务\n"), make_git(self.work / "bar")
        self.empty_map()
        self.ledger(foo, (TOPIC, OTHER))
        self.ledger(bar, (TOPIC,))
        items = path_memory.proposals(self.state, str(self.home), now=self.now)
        self.assertEqual([(i["suggest"]["path"]["op"], i["suggest"]["path"]["path"], i["suggest"]["path"]["note"]) for i in items],
                         [("add", str(foo), "推荐服务")])
        self.assertEqual(items[0]["suggest"]["path"]["topics"], 2)
        path_ledger.observe(self.state, [{"path": str(bar), "name": "bar", "how": "write"}], topic=TOPIC, now=self.now)
        self.assertEqual(len(path_memory.proposals(self.state, str(self.home), now=self.now)), 2, "写过一次的也提")

    def test_an_empty_purpose_and_a_gone_or_idle_entry_are_proposed_and_a_devices_never(self):
        foo, idle = make_git(self.work / "foo", readme="# foo：推荐服务\n"), make_git(self.work / "idle", readme="# idle：x\n")
        repomap.write(self.state, [
            repomap.Repo(name="foo", path=str(foo)), repomap.Repo(name="gone", path=str(self.work / "gone")),
            repomap.Repo(name="idle", path=str(idle), note="有", last_used=self.now - 61 * DAY),
            repomap.Repo(name="fresh", path=str(idle), note="有", extra={"added_at": self.now - DAY}),
            repomap.Repo(name="dev", path="gpu1:/data/x", device="gpu1")])
        found = {(i["suggest"]["path"]["op"], i["suggest"]["path"]["name"], i["suggest"]["path"].get("reason", "")) for i in
                 path_memory.proposals(self.state, str(self.home), now=self.now)}
        self.assertEqual(found, {("note", "foo", ""), ("remove", "gone", "missing"), ("remove", "idle", "idle")})

    def test_the_daily_tidy_puts_them_in_review_once(self):
        foo = make_git(self.work / "foo")
        self.empty_map()
        self.ledger(foo, (TOPIC, OTHER))
        ctx = make_context(self.root, default_workdir=self.home, workdir=self.home, state_dir=self.state)
        with mock.patch.dict(os.environ, {"COVEY_MEMORY": "1"}):
            run = memory_tidy.MemoryTidy(SimpleNamespace(log=self.logs.append)).run(ctx, None, "2026-11-29", now=self.now)
            self.assertEqual(run.get("paths"), 1)
            memory_tidy.MemoryTidy(SimpleNamespace(log=self.logs.append)).run(ctx, None, "2026-11-30", now=self.now + DAY)
        [item] = memstore.review_items(self.state)
        self.assertEqual((item["type"], item["title"]), ("path", "常用路径建议：foo"))
        self.assertEqual(repomap.read(self.state), [], "只进待审核，不自己改常用路径")

    def test_the_daily_tidy_proposes_a_global_note_of_the_machines_environment_for_agents_md_once(self):
        """A5 (DESIGN 6.8): a 资料 of 全局 whose words are this machine's (a path) and grant nothing becomes an AGENTS.md 建议
        naming the entry (``from_code``); a rule, a grant with a path, a project's note are never proposed; the entry is not
        touched; 不要 keeps it out for good."""
        tool = memstore.add(self.state, kind="note", scope="global", text="评审工具装在 /opt/review/bin", said="owner", by="owner")
        memstore.add(self.state, kind="rule", scope="global", text="评审前先跑 /opt/review/bin/lint", said="owner", by="owner")
        memstore.add(self.state, kind="note", scope="global", text="改完直接部署到 /opt/covey 下的本机现网", said="owner", by="owner")
        memstore.add(self.state, kind="note", scope="global", text="回复先给结论", said="owner", by="owner")
        ctx = make_context(self.root, default_workdir=self.home, workdir=self.home, state_dir=self.state)
        with mock.patch.dict(os.environ, {"COVEY_MEMORY": "1"}):
            run = memory_tidy.MemoryTidy(SimpleNamespace(log=self.logs.append)).run(ctx, None, "2026-11-29", now=self.now)
        self.assertEqual(run.get("env"), 1)
        [item] = memstore.review_items(self.state)
        self.assertEqual((item["type"], item["text"], item["suggest"]["env"]),
                         ("env", tool.text, {"source": "tidy", "why": "写了本机路径", "from_code": tool.code}))
        self.assertEqual(memstore.find(self.state, tool.ref).status, "active")
        memstore.review_set(self.state, item["key"], "rejected")
        with mock.patch.dict(os.environ, {"COVEY_MEMORY": "1"}):
            again = memory_tidy.MemoryTidy(SimpleNamespace(log=self.logs.append)).run(ctx, None, "2026-11-30", now=self.now + DAY)
        self.assertNotIn("env", again)
        self.assertEqual(memstore.review_items(self.state), [])
        self.assertFalse(any("/opt" in line for line in self.logs))

    def put(self, items):
        return [key for key, _ in memstore.review_put_many(self.state, items)]

    def test_accept_with_the_purpose_changed_undo_and_reject(self):
        foo = make_git(self.work / "foo", readme="# foo：推荐服务\n")
        self.empty_map()
        self.ledger(foo, (TOPIC, OTHER))
        [key] = self.put(path_memory.proposals(self.state, str(self.home), now=self.now))
        center = web_memory.Center(self.state).build(now=self.now)
        [view] = center["memory:global"]["review"]
        self.assertEqual(view["path"], {"op": "add", "name": "foo", "path": str(foo), "kind": "git", "note": "推荐服务", "topics": 2})
        self.assertEqual(center["memory:index"]["counts"]["pending"], 1, "待审核角标算上路径建议")
        done = web_memory.edit_v43(self.state, {"action": "accept", "keys": [key], "text": "排序层"}, token="w-op1")
        self.assertEqual((done["message"], done["undo_token"]), ("已采纳：已记下常用路径：foo（排序层）", "w-op1"))
        self.assertEqual([(r.name, r.note) for r in repomap.read(self.state)], [("foo", "排序层")])
        back = web_memory.edit_v43(self.state, {"action": "undo", "undo_token": "w-op1"})
        self.assertIn("回到待审核", back["message"])
        self.assertEqual(repomap.read(self.state), [])
        self.assertEqual(memstore.review_items(self.state)[0]["key"], key)
        web_memory.edit_v43(self.state, {"action": "reject", "keys": [key]}, token="w-op2")
        self.assertIn(str(foo), path_ledger.ignored(self.state))
        self.assertEqual(self.put(path_memory.proposals(self.state, str(self.home), now=self.now)), [], "不要了的不再提")

    def test_accept_of_a_removal_and_of_a_purpose(self):
        foo = make_git(self.work / "foo", readme="# foo：推荐服务\n")
        repomap.write(self.state, [repomap.Repo(name="foo", path=str(foo)), repomap.Repo(name="gone", path=str(self.work / "gone"))])
        keys = self.put(path_memory.proposals(self.state, str(self.home), now=self.now))
        views = {view["path"]["op"]: view for view in web_memory.overview(self.state, now=self.now)["review"]}
        self.assertEqual(set(views), {"remove", "note"})
        for key in keys:
            web_memory.review_decide(self.state, [key], "accept", who="owner", token="t-" + key[-6:])
        self.assertEqual([(r.name, r.note) for r in repomap.read(self.state)], [("foo", "推荐服务")])

    def test_an_accept_the_map_moved_past_stays_open_and_says_why(self):
        self.empty_map()
        [key] = self.put([path_memory._item("note", "foo", "/w/foo", note="x", now=self.now)])
        with self.assertRaisesRegex(ValueError, "没有 /w/foo"):
            web_memory.edit_v43(self.state, {"action": "accept", "keys": [key], "text": "我写的用途"}, token="w-op3")
        [row] = memstore.review_items(self.state)
        self.assertEqual((row["state"], row["suggest"]["path"]["note"], row["suggest"]["path"]["edited"]), ("open", "我写的用途", True))

    def test_an_open_draft_follows_its_guide_and_the_owners_words_stay(self):
        """T1098: a 补用途 drafted half a sentence before is redrafted when 整理记忆 proposes it again; one the owner typed his own
        用途 into, or decided, is not; the run counts only the new ones."""
        foo = make_git(self.work / "foo", readme="# foo\n\nfoo 把经验沉淀为可执行、可验证的\nBenchmark Task。\n")
        bar = make_git(self.work / "bar", readme="# bar\n\nbar 是排序层。\n")
        baz = make_git(self.work / "baz", readme="# baz\n\nbaz 是召回层。\n")
        repomap.write(self.state, [repomap.Repo(name=name, path=str(where)) for name, where in (("foo", foo), ("bar", bar), ("baz", baz))])
        keys = self.put([path_memory._item("note", "foo", str(foo), note="foo 把经验沉淀为可执行、可验证的", now=self.now),
                         path_memory._item("note", "bar", str(bar), note="半句", now=self.now),
                         path_memory._item("note", "baz", str(baz), note="半句", now=self.now)])
        row = next(row for row in memstore.review_items(self.state) if row["key"] == keys[1])
        memstore.review_set(self.state, keys[1], "open", suggest={**row["suggest"], "path": {**row["suggest"]["path"], "edited": True}})
        memstore.review_set(self.state, keys[2], "rejected")
        ctx = make_context(self.root, default_workdir=self.home, workdir=self.home, state_dir=self.state)
        with mock.patch.dict(os.environ, {"COVEY_MEMORY": "1"}):
            run = memory_tidy.MemoryTidy(SimpleNamespace(log=self.logs.append)).run(ctx, None, "2026-12-01", now=self.now)
        self.assertNotIn("paths", run)
        notes = {row["suggest"]["path"]["name"]: (row["state"], row["suggest"]["path"]["note"])
                 for row in memstore.review_items(self.state, states=None)}
        self.assertEqual(notes, {"foo": ("open", "foo 把经验沉淀为可执行、可验证的 Benchmark Task"), "bar": ("open", "半句"),
                                 "baz": ("rejected", "半句")})
        self.assertIn("memory tidy paths proposed=0 redrafted=1", self.logs)
        self.assertEqual(path_memory.refresh(self.state, path_memory.proposals(self.state, str(self.home), now=self.now),
                                             [(key, False) for key in keys]), 0, "已经一样了就不再写")


class PurposeTests(Base):
    """T1098: a repository of the map without a 用途 that a topic uses is named in its turn's block with the fixed form of one
    line in the checkpoint's ``repo_purposes``; the Bridge keeps that line (only of such a repository, only of the owner's
    own turn) and 整理记忆 drafts its 补用途 from it before the README's."""

    def setUp(self):
        super().setUp()
        self.now = time.time()
        self.foo = make_git(self.work / "foo", readme="# foo\n\n## 安装\n\nuv sync\n")
        self.bar = make_git(self.work / "bar", readme="# bar\n\nbar 是召回层。\n")
        self.tree = self.data / "worktrees" / "T3-abcdef12" / "foo"
        repomap.write(self.state, [repomap.Repo(name="foo", path=str(self.foo)),
                                   repomap.Repo(name="bar", path=str(self.bar), note="召回层"),
                                   repomap.Repo(name="dev", path="gpu1:/data/x", device="gpu1")])
        write_topic(self.state, {"home_start": True, "topic_number": 3, "repos": [
            {"name": "foo", "path": str(self.foo), "mode": "write", "worktree": str(self.tree), "branch": "topic/T3-abcdef12"},
            {"name": "bar", "path": str(self.bar), "mode": "read"}]}, topic_id=TOPIC)
        self.job = SimpleNamespace(topic_id=TOPIC, job_id=7, message_id="om_1", tool_trace=None)

    def turn_with(self, purposes, *, status="done", message="om_1", job_id=7):
        job, _ = self.turn(message, job_id, text="改一下 foo", status=status)
        checkpoint = self.root / f"checkpoint-{message}.json"
        checkpoint.write_text(json.dumps({"phase": "完成", "repo_purposes": purposes}, ensure_ascii=False), encoding="utf-8")
        write_job(self.state, message, checkpoint_path=str(checkpoint))
        return job

    def test_the_block_asks_for_one_line_of_a_repository_without_a_purpose_until_one_is_written(self):
        block = repos_turn.tail(self.ctx, self.job)
        self.assertIn(f"常用路径里这些仓库还没写用途：foo（{self.foo}）。", block)
        self.assertIn(f'检查点 repo_purposes 写一句它是做什么的：[{{"path":"{self.foo}","note":"一句话，至多 60 字', block)
        self.assertNotIn("bar（", block, "写了用途的不提")
        with mock.patch.dict(os.environ, {"COVEY_MEMORY": "0"}):
            self.assertNotIn("repo_purposes", repos_turn.tail(self.ctx, self.job), "记忆关着不提")
        path_ledger.purpose(self.state, [{"path": str(self.foo), "note": "foo 是推荐服务的排序层"}], topic=TOPIC, now=self.now)
        self.assertNotIn("repo_purposes", repos_turn.tail(self.ctx, self.job), "有话题写过就不再提")

    def test_the_turns_end_keeps_only_a_used_repository_without_a_purpose(self):
        job = self.turn_with([{"path": str(self.tree), "note": "foo 是推荐服务的\n排序层。"},
                              {"path": str(self.bar), "note": "bar 是别的"}, {"path": "/elsewhere/x", "note": "乱写的"},
                              {"path": str(self.foo), "note": "第二句不收"}, {"path": "relative", "note": "不是绝对路径"}])
        path_notes.collect(self.runtime, object(), job, self.ctx)
        written = path_ledger.read(self.state)["purposes"]
        self.assertEqual({key: row["note"] for key, row in written.items()}, {str(self.foo): "foo 是推荐服务的 排序层。"},
                         "worktree 的路径记到仓库上；写了用途的、没用到的、相对路径都不收")
        self.assertEqual((written[str(self.foo)]["topic"], written[str(self.foo)]["job"]), (TOPIC, "om_1"))
        self.assertIn("repo purposes kept=1 job=#7", self.logs)

    def test_a_turn_not_the_owners_or_a_secret_keeps_nothing(self):
        job = self.turn_with([{"path": str(self.foo), "note": "foo 的 password=hunter2-demo"}])
        path_notes.collect(self.runtime, object(), job, self.ctx)
        self.assertEqual(path_ledger.read(self.state)["purposes"], {}, "像密钥的不收")
        job = self.turn_with([{"path": str(self.foo), "note": "foo 是排序层"}], status="failed", message="om_2", job_id=8)
        path_notes.collect(self.runtime, object(), job, self.ctx)
        self.assertEqual(path_ledger.read(self.state)["purposes"], {}, "没好好结束的一轮不收")

    def test_the_daily_tidy_drafts_from_the_topics_line_before_the_readme_and_redrafts_an_open_one(self):
        self.assertEqual(path_memory.proposals(self.state, str(self.home), now=self.now), [], "README 读不出用途时不提")
        [key] = [key for key, _ in memstore.review_put_many(self.state, [path_memory._item("note", "foo", str(self.foo),
                                                                                          note="半句", now=self.now)])]
        path_ledger.purpose(self.state, [{"path": str(self.foo), "note": "foo 是推荐服务的排序层"}], topic=TOPIC, now=self.now)
        [item] = path_memory.proposals(self.state, str(self.home), now=self.now)
        self.assertEqual((item["suggest"]["path"]["op"], item["suggest"]["path"]["note"]), ("note", "foo 是推荐服务的排序层"))
        ctx = make_context(self.root, default_workdir=self.home, workdir=self.home, state_dir=self.state)
        with mock.patch.dict(os.environ, {"COVEY_MEMORY": "1"}):
            memory_tidy.MemoryTidy(SimpleNamespace(log=self.logs.append)).run(ctx, None, "2026-12-01", now=self.now)
        [row] = memstore.review_items(self.state)
        self.assertEqual((row["key"], row["suggest"]["path"]["note"]), (key, "foo 是推荐服务的排序层"))
        self.assertEqual(checkpoint.checkpoint_repo_purposes({"repo_purposes": {"path": "/a/b/", "note": " x "}}),
                         [{"path": "/a/b", "note": "x"}], "单个对象也认，路径规整、正文压成一行")


class CardWordsTests(Base):
    def test_the_welcome_card_names_the_memory_pages_paths_and_devices(self):
        self.assertIn("设置的「工作空间」", welcome_cards.BARE_WORKSPACE)
        self.assertIn("把项目路径发给我", welcome_cards.BARE_WORKSPACE)
        self.assertIn("常用路径还空着时我会问一句要不要记", welcome_cards.BARE_WORKSPACE)  # Not 用过就记: only what the owner says is kept.
        self.assertNotIn("路径与设备", welcome_cards.BARE_WORKSPACE)

    def test_the_lines_without_the_page_have_no_link_and_the_grey_ones_no_buttons(self):
        with mock.patch("covey.core.web_sync.page_url", return_value=""):
            done = text_of(cards.memory_element([{"kind": path_notes.DONE, "entry_id": "path:0", "text": "已记下常用路径：foo", "name": "foo"}],
                                                TOPIC, 7))
        self.assertNotIn("去工作空间", done)
        self.assertIn('"不对"', done)
        for kind in (path_notes.FAILED, path_notes.UNDONE, path_notes.IGNORED):
            line = text_of(cards.memory_element([{"kind": kind, "entry_id": "path:0", "text": "x"}], TOPIC, 7))
            self.assertNotIn('"button"', line, kind)


if __name__ == "__main__":
    unittest.main()
