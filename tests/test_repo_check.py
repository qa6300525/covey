"""仓库出口检查 (core/repo_words.py, core/repo_check.py COVEY_REPO_CHECK, core/git_guard.py COVEY_REPO_GUARD): what a
turn wrote into a repository that is not Covey's own is read for Covey's inside words. At a turn's end what was found is
one line under the answer, rows in the log and the tail of the topic's next turn; with the guard on, a ``git commit``
holding them is not made. Only what the turn itself wrote counts, and a quote, a file of records or a generated file is
not read."""
from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.git import commit_all, init_git_repo, run_git
from covey.core import git_guard, home, repo_check, repo_words
from covey.core.diff import capture_job_diff_snapshot, finalize_job_diff, new_commits
from covey.core.state import read_json

ON = {"COVEY_REPO_CHECK": "1"}
OLD = "主" + "人"  # The old word, spelled apart: tests/test_glossary.py OwnerWordTest reads every string of the code.
REPO = Path(__file__).resolve().parents[1]


def make_job(job_id=7) -> SimpleNamespace:
    return SimpleNamespace(job_id=job_id, message_id=f"om_unit{job_id}", topic_id="t1")


def make_state(root: Path) -> Path:
    state = root / "state"
    (state / "topics" / "t1").mkdir(parents=True)
    (state / "topics" / "t1" / "topic.json").write_text(json.dumps({"topic_id": "t1", "repos": []}))
    (state / "topics" / "counter.json").write_text(json.dumps({"next": 1300}))
    (state / "memory").mkdir()
    (state / "memory" / "codes.json").write_text(json.dumps({"version": 1, "codes": {"R7K2M": "rule-1"}, "aliases": {}}))
    return state


class ScanTest(unittest.TestCase):
    """One line at a time: the kinds it holds, where they count, what quotes someone."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.scan = repo_words.Scan(make_state(Path(self.tmp.name)))
        here = mock.patch.object(repo_words.os.path, "isdir", side_effect=lambda path: path in ("/mnt/team", "/home/me"))
        here.start()
        self.addCleanup(here.stop)

    def test_the_old_word_counts_only_before_a_date_or_an_approving_word(self):
        for text in (f'"by": "{OLD} 2026-12-01 10:12 CST"', f"{OLD} 12-01 22:22 CST 批复缩容", f"待办，{OLD}点头才改",
                     f"{OLD}已拍板 B", f"{OLD}答：要不要部署→要"):
            self.assertEqual(self.scan.kinds(text), ("owner",), text)
        for text in (f"宠物{OLD}同意后再喂", f"只有机器人的{OLD}能操作", f"{OLD}原话，逐字", "用户 12-01 同意"):
            self.assertEqual(self.scan.kinds(text), (), text)

    def test_a_grant_id_and_a_bridge_note_count_in_any_file(self):
        self.assertEqual(self.scan.kinds("批准人 张三（凭证 A8，MR !504）"), ("grant",))
        self.assertEqual(self.scan.kinds("[Bridge 说明] 你在话题 T12"), ("bridge",))
        self.assertEqual(self.scan.kinds("凭证号放在审批单里"), ())

    def test_codes_topic_numbers_and_paths_count_in_documents(self):
        line = "按 R7K2M 改；见 T1227；数据在 `/mnt/team/x`，配置在 /home/me/.config/a"
        self.assertEqual(self.scan.kinds(line, doc=True), ("memory", "topic", "path"))
        self.assertEqual(self.scan.kinds(line), ())  # Code may name such things.
        self.assertEqual(self.scan.kinds("RABCD、T4、T5000 和 /home/user/project、/mnt/data/x", doc=True), ())
        self.assertEqual(self.scan.kinds("2026-12-03T1720 发布", doc=True), ())
        self.assertEqual(repo_words.Scan(None).kinds("按 R7K2M 改；见 T1227", doc=True), ())  # No state: no codes, no counter.

    def test_a_commit_message_counts_codes_and_a_topic_number_only_in_its_subject(self):
        self.assertEqual(self.scan.kinds("修复看板 (T1227)", message=True, subject=True), ("topic",))
        self.assertEqual(self.scan.kinds("和 T1227 一起上", message=True), ())
        self.assertEqual(self.scan.kinds("照 R7K2M 改", message=True), ("memory",))
        self.assertEqual(self.scan.kinds("数据在 /mnt/team/x", message=True, subject=True), ())

    def test_words_in_quotes_are_what_someone_said_nested_too(self):
        self.assertEqual(self.scan.kinds(f"原话：「{OLD} 12-01 要求先停」"), ())
        self.assertEqual(self.scan.kinds(f"他说“{OLD}同意了”"), ())
        # A quote inside a quote: the outer one still holds what follows the inner one (the 12-04 log, product.md:12).
        self.assertEqual(self.scan.kinds("- 2026-11-19「[并发话题] 「Covey 体验」专项能跑几个？现在 T538、T540 在跑」",
                                         doc=True), ())
        self.assertEqual(self.scan.kinds(f"摘录「{OLD} 12-01 同意，后面接着下一行"), ())  # Left open: to the end.
        self.assertEqual(self.scan.kinds(f"「标题」之后 {OLD} 12-01 同意"), ("owner",))

    def test_an_inline_quote_in_a_document_is_left_out(self):
        # A principles file quotes each answer after " > " (the 12-04 log: collab.md:73, base.md:22).
        line = f"- 2026-11-19「[发布网页] T558 改完了」 > {OLD}回答：前端做好就发。{OLD}已授权，数据在 /mnt/team/x"
        self.assertEqual(self.scan.kinds(line, doc=True), ())
        self.assertEqual(self.scan.kinds(f"{OLD} 12-01 同意 > 先发再看", doc=True), ("owner",))
        self.assertEqual(self.scan.kinds(f"延迟 > 1s 时 {OLD} 12-01 同意", doc=False), ("owner",))  # Code: no inline quote.

    def test_files_of_records_are_not_read(self):
        diff = "@@ -0,0 +1 @@\n+" + json.dumps({"text": f"{OLD} 12-01 同意"}, ensure_ascii=False)
        self.assertEqual(repo_words.file_hits(self.scan, "r", "taste/raw/coldstart.jsonl", diff), [])
        self.assertEqual(len(repo_words.file_hits(self.scan, "r", "deploy/models/a.json", diff)), 1)

    def test_fences_hunks_and_diffs(self):
        lines = ["正文", "```bash", "ls /mnt/team/x", "```", "又是正文", "~~~~", "```", "~~~~", "尾"]
        self.assertEqual(repo_words.fenced(lines), {2, 3, 4, 6, 7, 8})
        diff = "--- a/x\n+++ b/x\n@@ -1,3 +1,4 @@\n a\n-b\n+c\n+d\n e\n@@ -10 +11,2 @@\n x\n+y\n\\ No newline at end of file\n"
        self.assertEqual(repo_words.added_lines(diff), [(2, "c"), (3, "d"), (12, "y")])
        whole = ("diff --git a/x.md b/x.md\nindex 1..2 100644\n--- a/x.md\n+++ b/x.md\n@@ -1,0 +2,2 @@\n+a\n++++b\n"
                 "diff --git a/y b/y\ndeleted file mode 100644\n--- a/y\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
                 "diff --git a/z.png b/z.png\nBinary files a/z.png and b/z.png differ\n")
        self.assertEqual(repo_words.split_diff(whole), [("x.md", "@@ -1,0 +2,2 @@\n+a\n++++b")])

    def test_documents_and_own_repositories(self):
        self.assertTrue(repo_words.is_doc("docs/deploy.md"))
        self.assertTrue(repo_words.is_doc("README"))
        self.assertFalse(repo_words.is_doc("app/main.py"))
        self.assertTrue(repo_words.is_own("covey-internal"))
        self.assertTrue(repo_words.is_own(["T12-abcd", "covey"]))  # A worktree's checkout is Covey's.
        self.assertFalse(repo_words.is_own("llm-queue-gateway"))


class AfterTurnTest(unittest.TestCase):
    """A turn that wrote into a business repository and into Covey's own: the line, the log, the next turn's tail; what
    a sync with the main branch brought in, a generated file and a place said before are not said."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state, self.biz, self.own = make_state(root), root / "gateway", root / "covey"
        for repo in (self.biz, self.own):
            repo.mkdir()
            init_git_repo(repo)
            (repo / "README.md").write_text("# 项目\n\n说明\n")
            commit_all(repo)
        env = mock.patch.dict(os.environ, ON)
        env.start()
        self.addCleanup(env.stop)

    def turn(self, job, write):
        snapshot = capture_job_diff_snapshot(self.biz, repos=[("covey", self.own)])
        write()
        diff = finalize_job_diff(snapshot, self.state, job)
        logged = []
        found = repo_check.after_turn(self.state, job, diff, "t1", log=logged.append)
        return found, diff, logged

    def write_leaks(self):
        (self.biz / "README.md").write_text(
            "# 项目\n\n说明\n\n部署记录：" + OLD + " 12-01 10:12 同意缩容（凭证 A8）。\n\n```\n"
            + OLD + " 12-01 在代码块里\n```\n\n> " + OLD + " 12-01 引用的原话\n", encoding="utf-8")
        (self.biz / "app.py").write_text("print('ok')\n")
        commit_all(self.biz, "部署记录 (T1227)\n\n" + OLD + "拍板的方案\n\nCovey-Topic: T1227\n")
        (self.biz / "notes.md").write_text("[Bridge 说明] 抄进来的\n")  # Not committed: an added file counts too.
        (self.own / "README.md").write_text("# 项目\n\n" + OLD + " 12-01 同意（凭证 A8）\n")  # Covey's own: not read.

    def test_what_was_found_goes_under_the_answer_into_the_log_and_the_next_turn(self):
        found, diff, logged = self.turn(make_job(), self.write_leaks)
        self.assertIn("gateway 4 处：", found)
        self.assertIn("README.md:5（对使用者的旧称呼、授权凭证号）", found)
        self.assertNotIn("README.md:8", found)  # In the code block.
        self.assertNotIn("covey", found.replace("Covey 的", ""))
        self.assertTrue(found.endswith("只提示，没有拦。"))
        rows = [json.loads(row) for row in (self.state / repo_check.LOG).read_text().splitlines()]
        self.assertEqual(sorted(row["path"] for row in rows), ["README.md", "notes.md", "提交", "提交"])
        commit_rows = [row for row in rows if row["path"] == "提交"]
        self.assertEqual(sorted(tuple(row["kinds"]) for row in commit_rows), [("owner",), ("topic",)])
        self.assertTrue(all(row["topic"] == "t1" and row["job"] == "om_unit7" and row["repo"] == "gateway" for row in rows))
        self.assertEqual(len(logged), 1)
        self.assertIn("4 place(s) in gateway", logged[0])
        self.assertEqual(repo_check.kept(diff.json_path), found)  # For the answer card and a redelivery.
        tail = repo_check.tail(read_json(self.state / "topics" / "t1" / "topic.json"))
        self.assertTrue(tail.startswith("上一轮写进仓库的内容里查到 Covey 的内部说法"))
        self.assertIn("gateway 4 处", tail)
        # The next turn writes nothing found: its tail is gone, no new row.
        again, _, logged = self.turn(make_job(8), lambda: (self.biz / "app.py").write_text("print('fine')\n"))
        self.assertEqual((again, logged), ("", []))
        self.assertEqual(read_json(self.state / "topics" / "t1" / "topic.json")["repo_checks"], [])
        self.assertEqual(len((self.state / repo_check.LOG).read_text().splitlines()), 4)

    def upstream(self, text, message="别的话题的提交 (T1146)"):
        """A commit another topic made in its own checkout and pushed, not in this checkout yet (made now: as new as the
        turn); ``fetch()`` brings it in as FETCH_HEAD."""
        other = Path(self.tmp.name) / "other"
        subprocess.run(["git", "clone", "-q", str(self.biz), str(other)], check=True, capture_output=True)
        init_git_repo(other)  # Its identity: a clone has none of its own.
        (other / "docs.md").write_text(text, encoding="utf-8")
        commit_all(other, message)
        return lambda: run_git(self.biz, "fetch", "-q", str(other), "HEAD")

    def test_what_a_sync_with_the_main_branch_brought_in_is_others_work(self):
        # The 12-04 log: three topics synced llm-queue-gateway and each was told of the same old lines (22 rows).
        fetch = self.upstream(f"# 部署\n\n{OLD} 12-02 11:25 同意发版（T1146）\n")

        def write():
            fetch()
            run_git(self.biz, "merge", "-q", "--ff-only", "FETCH_HEAD")
            (self.biz / "mine.md").write_text(f"{OLD} 12-04 同意\n", encoding="utf-8")
        found, _, _ = self.turn(make_job(), write)
        self.assertIn("gateway 1 处：mine.md:1", found)
        self.assertNotIn("docs.md", found)
        self.assertNotIn("提交", found)

    def test_a_rebase_onto_the_main_branch_keeps_only_the_turns_own_commits(self):
        fetch = self.upstream(f"# 部署\n\n{OLD} 12-02 11:25 同意发版\n")

        def write():
            (self.biz / "mine.md").write_text(f"{OLD} 12-04 同意\n", encoding="utf-8")
            commit_all(self.biz, "我的提交 (T1234)")
            fetch()
            run_git(self.biz, "rebase", "-q", "FETCH_HEAD")
        found, _, _ = self.turn(make_job(), write)
        self.assertIn("gateway 2 处：mine.md:1（对使用者的旧称呼）", found)
        self.assertIn("标题（话题号）", found)
        self.assertNotIn("docs.md", found)

    def test_a_place_said_before_is_not_said_again(self):
        def write():
            (self.biz / "mine.md").write_text(f"{OLD} 12-04 同意\n", encoding="utf-8")
        first, _, _ = self.turn(make_job(), write)
        self.assertIn("mine.md:1", first)
        run_git(self.biz, "add", ".")
        run_git(self.biz, "stash", "-q")  # The same words written again later, by this topic or another.
        again, _, logged = self.turn(make_job(8), lambda: run_git(self.biz, "stash", "pop", "-q"))
        self.assertEqual((again, logged), ("", []))
        old = time.time() + repo_check.SEEN_DAYS * 86400 + 60  # Past SEEN_DAYS it is said again.
        hit = repo_words.Hit("gateway", "mine.md:1", ("owner",), f"{OLD} 12-04 同意", "mine.md", 1)
        self.assertEqual(repo_check.unseen(self.state, [hit], now=old), [hit])

    def test_a_generated_or_vendored_file_is_not_read(self):
        def write():
            (self.biz / ".gitattributes").write_text("raw/** linguist-generated\nthird_party/** linguist-vendored\n")
            for name in ("raw/dump.md", "third_party/x.md", "doc.md"):
                (self.biz / name).parent.mkdir(exist_ok=True)
                (self.biz / name).write_text(f"{OLD} 12-04 同意\n", encoding="utf-8")
        found, _, _ = self.turn(make_job(), write)
        self.assertIn("gateway 1 处：doc.md:1", found)

    def test_off_the_tail_says_nothing(self):
        self.turn(make_job(), self.write_leaks)
        data = read_json(self.state / "topics" / "t1" / "topic.json")
        with mock.patch.object(repo_check, "enabled", return_value=False):
            self.assertEqual(repo_check.tail(data), "")

    def test_without_the_reflog_a_commit_from_before_the_turn_is_no_commit_of_it(self):
        base = run_git(self.biz, "rev-parse", "HEAD").strip()
        (self.biz / "a.md").write_text("x\n")
        run_git(self.biz, "add", ".")
        subprocess.run(["git", "commit", "-m", OLD + " 12-01 批准（别人的提交）"], cwd=self.biz, check=True, capture_output=True,
                       env={**os.environ, "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z"})
        (self.biz / "b.md").write_text("y\n")
        commit_all(self.biz, "这一轮的提交")
        repo = SimpleNamespace(name="gateway", root=self.biz, base_oid=base, since=time.time() - 60, files=[])
        self.assertEqual([message for _, message in new_commits(repo)], ["这一轮的提交"])
        repo.since = 0.0
        self.assertEqual(len(new_commits(repo)), 2)


class GitGuardTest(unittest.TestCase):
    """The commit guard (core/git_guard.py) and the git shim in front of it (core/home.py GIT_SHIM_TEXT)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state, self.repo = make_state(root), root / "gateway"
        self.repo.mkdir()
        init_git_repo(self.repo)
        (self.repo / "README.md").write_text("# 项目\n")
        commit_all(self.repo)
        self.env = {"COVEY_REPO_GUARD": "1", "COVEY_STATE": str(self.state), "COVEY_HOME": str(root)}

    def guard(self, *args, env=None):
        err = io.StringIO()
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            code = git_guard.main(["--git", "git", "--", *args], environ={**self.env, **(env or {})}, stderr=err)
        finally:
            os.chdir(cwd)
        return code, err.getvalue()

    def stage(self, text, name="README.md"):
        (self.repo / name).write_text(text, encoding="utf-8")
        run_git(self.repo, "add", name)

    def test_a_commit_holding_inside_words_is_stopped_with_where_and_what_to_write(self):
        self.stage(f"# 项目\n\n部署记录：{OLD} 12-01 10:12 同意（凭证 A8）\n")
        code, err = self.guard("commit", "-m", "部署记录 (T1227)")
        self.assertEqual(code, git_guard.REFUSED)
        self.assertIn("README.md:3（对使用者的旧称呼、授权凭证号）", err)
        self.assertIn("提交说明 标题（话题号）：部署记录 (T1227)", err)
        self.assertIn("COVEY_REPO_GUARD_SKIP=1 git commit", err)

    def test_a_clean_commit_the_escape_and_the_switch_off_let_it_run(self):
        self.stage("# 项目\n\n张三 12-01 同意（MR !504）\n")
        self.assertEqual(self.guard("commit", "-m", "部署记录\n\nCovey-Topic: T1227"), (0, ""))
        self.stage(f"# 项目\n\n{OLD} 12-01 同意\n")
        self.assertEqual(self.guard("commit", "-m", "x", env={"COVEY_REPO_GUARD_SKIP": "1"})[0], 0)
        self.assertEqual(self.guard("commit", "-m", "x", env={"COVEY_REPO_GUARD": "0"})[0], 0)
        self.assertEqual(self.guard("status")[0], 0)
        self.assertEqual(self.guard("commit", "--dry-run", "-m", "x")[0], 0)

    def test_what_the_commit_takes_and_its_message(self):
        (self.repo / "README.md").write_text(f"# 项目\n\n{OLD} 12-01 同意\n", encoding="utf-8")  # Tracked, not staged.
        self.assertEqual(self.guard("commit", "-m", "x")[0], 0)  # Nothing staged holds it.
        self.assertEqual(self.guard("commit", "-am", "x")[0], git_guard.REFUSED)
        self.assertEqual(self.guard("commit", "-m", "x", "README.md")[0], git_guard.REFUSED)
        run_git(self.repo, "checkout", "--", "README.md")
        message = Path(self.tmp.name) / "msg.txt"
        message.write_text("按 R7K2M 改\n", encoding="utf-8")
        self.assertEqual(self.guard("-C", str(self.repo), "commit", "--allow-empty", "-F", str(message))[0], git_guard.REFUSED)
        self.assertEqual(git_guard.parse(["-qam", "m1", "--message=m2", "--", "a b"]),
                         {"messages": ["m1", "m2"], "file": "", "all": True, "include": False, "interactive": False,
                          "dry_run": False, "paths": ["a b"]})
        self.assertIsNone(git_guard.split(["-C", "x", "status"]))
        self.assertEqual(git_guard.split(["-C", "x", "-c", "a=b", "commit", "-m", "y"]), (["-C", "x", "-c", "a=b"], ["-m", "y"]))

    def test_covey_s_own_repository_and_a_merge_s_files_are_not_read(self):
        self.stage(f"# 项目\n\n{OLD} 12-01 同意\n")
        own = Path(self.tmp.name) / "covey"
        own.mkdir()
        init_git_repo(own)
        (own / "README.md").write_text(f"{OLD} 12-01 同意\n", encoding="utf-8")
        run_git(own, "add", ".")
        self.assertEqual(self.guard("-C", str(own), "commit", "-m", "x")[0], 0)
        (self.repo / ".git" / "MERGE_HEAD").write_text(run_git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(self.guard("commit", "-m", "Merge branch 'main'")[0], 0)
        self.assertEqual(self.guard("commit", "-m", f"合并：{OLD} 12-01 同意")[0], git_guard.REFUSED)

    def test_the_shim_runs_the_real_git_unless_the_guard_says_no(self):
        bin_dir = Path(self.tmp.name) / "bin"
        bin_dir.mkdir()
        shim = bin_dir / "git"
        shim.write_text(home.git_shim_text(REPO / "bin"), encoding="utf-8")
        self.assertEqual(subprocess.run(["/bin/sh", "-n", str(shim)], capture_output=True).returncode, 0)
        self.assertIn(home.GIT_SHIM_MARK, shim.read_text(encoding="utf-8"))
        self.stage(f"# 项目\n\n{OLD} 12-01 同意\n")
        path = f"{bin_dir}:{os.environ.get('PATH', '')}"

        def git(*args, **env):
            return subprocess.run(["/bin/sh", str(shim), *args], cwd=self.repo, capture_output=True, text=True,
                                  env={**os.environ, "PATH": path, **self.env, **env})
        stopped = git("commit", "-q", "-m", "x")
        self.assertEqual(stopped.returncode, 1, stopped.stderr)
        self.assertIn("没有提交", stopped.stderr)
        self.assertEqual(run_git(self.repo, "rev-list", "--count", "HEAD").strip(), "1")
        self.assertEqual(git("status", "--short").stdout.strip(), "M  README.md")
        self.assertEqual(git("commit", "-q", "-m", "x", COVEY_REPO_GUARD="").returncode, 0)
        self.assertEqual(run_git(self.repo, "rev-list", "--count", "HEAD").strip(), "2")

    def test_git_shim_always_injects_git_pager_cat_across_all_paths(self):
        from support import exec_tempdir

        with exec_tempdir() as root_dir:
            root = Path(root_dir)
            shim_dir, real_dir = root / "shim", root / "real"
            shim_dir.mkdir()
            real_dir.mkdir()
            shim = shim_dir / "git"
            shim.write_text(home.git_shim_text(REPO / "bin"), encoding="utf-8")
            shim.chmod(0o755)
            fake_real = real_dir / "git"
            fake_real.write_text("#!/bin/sh\nprintf 'GIT_PAGER=%s\\n' \"$GIT_PAGER\"\n", encoding="utf-8")
            fake_real.chmod(0o755)
            path = f"{shim_dir}:{real_dir}:{os.environ.get('PATH', '')}"

            covey_home = self.env["COVEY_HOME"]
            cases = (
                ("non_commit", ("status",), {"COVEY_HOME": covey_home, "COVEY_REPO_GUARD": "1", "GIT_PAGER": "less"}),
                ("no_covey_home", ("status",), {"COVEY_HOME": "", "COVEY_REPO_GUARD": "1", "GIT_PAGER": "less"}),
                ("guard_off", ("commit", "-m", "x"), {"COVEY_HOME": covey_home, "COVEY_REPO_GUARD": "0", "GIT_PAGER": "less"}),
                ("guard_skip", ("commit", "-m", "x"), {"COVEY_HOME": covey_home, "COVEY_REPO_GUARD": "1",
                                                      "COVEY_REPO_GUARD_SKIP": "1", "GIT_PAGER": "less"}),
                ("commit_pass", ("commit", "--dry-run", "-m", "ok"),
                 {"COVEY_HOME": covey_home, "COVEY_REPO_GUARD": "1", "GIT_PAGER": ""}),
            )
            for label, args, extra in cases:
                with self.subTest(case=label):
                    res = subprocess.run(["/bin/sh", str(shim), *args], cwd=self.repo, capture_output=True, text=True,
                                         env={**os.environ, "PATH": path, **extra})
                    self.assertEqual(res.returncode, 0, res.stderr)
                    self.assertEqual(res.stdout.strip(), "GIT_PAGER=cat")


class OffTest(unittest.TestCase):
    """The switch off: the delivery reads nothing, the answer card and the prompt are as before."""

    def test_delivery_answer_card_and_tail_as_before(self):
        from covey.app.turns import answer_cards, repos_turn
        from covey.app.turns.turn_delivery import TurnDelivery

        with mock.patch.object(repo_check, "enabled", return_value=False), \
                mock.patch.object(repo_check, "after_turn", side_effect=AssertionError("read with the switch off")), \
                mock.patch.object(repo_check, "kept", side_effect=AssertionError("read with the switch off")):
            delivery = TurnDelivery.__new__(TurnDelivery)
            self.assertEqual(delivery.repo_check("正文", None), "正文")
            with tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(answer_cards.notes(Path(tmp), {"diff_json_path": "/absolute/diff.json"}), [])
            data = {"repo_checks": [{"detail": "gateway 1 处：README.md:5（授权凭证号）"}]}
            self.assertEqual(repo_check.tail(data), "")
            ctx = SimpleNamespace(device="", topic_id="t1", state_dir=Path("/nonexistent"))
            with mock.patch.object(repos_turn, "_topic", return_value=("t1", data)):
                self.assertEqual(repos_turn.tail(ctx, SimpleNamespace(topic_id="t1")), "")

    def test_on_the_answer_card_shows_the_line_outside_the_fold(self):
        from covey.app.turns import answer_cards
        from covey.cards.answer_card import REPO_CHECK_ID, details

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, ON):
            path = Path(tmp) / "diff.json"
            path.write_text(json.dumps({"files": [], repo_check.DIFF_KEY: {"line": "写进仓库的内容里有 Covey 的内部说法"}}))
            notes = answer_cards.notes(Path(tmp), {"diff_json_path": str(path)})
            self.assertEqual([note["element_id"] for note in notes], [REPO_CHECK_ID])
            self.assertIn("仓库检查", json.dumps(notes, ensure_ascii=False))
            folded = details([{"element_id": "answer_change"}, {"element_id": "answer_acceptance"}, notes[0]])
            self.assertEqual(folded[0]["element_id"], REPO_CHECK_ID)


if __name__ == "__main__":
    unittest.main()
