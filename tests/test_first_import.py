"""首次导入 (core/first_import.py) and the local history index (core/history_index.py) over fake Claude Code and Codex homes
(core/agent_history.py): turns cut from both formats, Covey's own sessions left out three ways, files older than the window
left alone, secrets hidden in the index, search and its text, an unchanged file not read again, 常用路径 noted (a worktree
folded into its main checkout, a one-day directory and a fixture left out, ``added_by`` import), a second run not importing
again, undo taking back what nobody changed since, and ./install's two steps (the history command of a new service, the
import started once it is up, neither with --no-import)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.core import agent_history, first_import, history_index, home, path_memory, repomap
from covey.core import env as cenv

NOW = time.time()


def stamp(days_ago=0.0, hour=10):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOW - days_ago * 86400 + hour))


def claude_session(root, cwd, sid, turns, *, days_ago=0.0, branch="main", marker="", spread=True):
    """A Claude Code transcript under ``root``/projects with ``turns`` (request, answer) pairs, one a day back from
    ``days_ago`` (``spread``; else all on that day), its mtime set to the newest."""
    folder = Path(root) / "projects" / ("-" + cwd.strip("/").replace("/", "-"))
    folder.mkdir(parents=True, exist_ok=True)
    lines = []
    for number, (request, answer) in enumerate(turns):
        ts = stamp(days_ago + (len(turns) - 1 - number if spread else 0), hour=number)
        lines.append({"type": "user", "cwd": cwd, "gitBranch": branch, "sessionId": sid, "timestamp": ts,
                      "message": {"role": "user", "content": (marker + request) if number == 0 else request}})
        lines.append({"type": "assistant", "cwd": cwd, "timestamp": ts, "message": {
            "role": "assistant", "model": "claude-opus-5-5", "content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q", "description": "跑测试"}},
                {"type": "text", "text": answer}]}})
    path = folder / f"{sid}.jsonl"
    path.write_text("\n".join(json.dumps(line, ensure_ascii=False) for line in lines) + "\n", encoding="utf-8")
    then = NOW - days_ago * 86400
    os.utime(path, (then, then))
    return path


def codex_session(root, cwd, sid, request, answer, *, days_ago=0.0):
    day = time.gmtime(NOW - days_ago * 86400)
    folder = Path(root) / "sessions" / time.strftime("%Y/%m/%d", day)
    folder.mkdir(parents=True, exist_ok=True)
    ts = stamp(days_ago)
    lines = [{"type": "session_meta", "timestamp": ts, "payload": {"id": sid, "cwd": cwd}},
             {"type": "turn_context", "timestamp": ts, "payload": {"cwd": cwd, "model": "gpt-6-astra"}},
             {"type": "response_item", "timestamp": ts, "payload": {"type": "message", "role": "user",
                                                                     "content": [{"type": "input_text", "text": "<environment_context>x"}]}},
             {"type": "response_item", "timestamp": ts, "payload": {"type": "message", "role": "user",
                                                                     "content": [{"type": "input_text", "text": request}]}},
             {"type": "response_item", "timestamp": ts, "payload": {"type": "function_call", "name": "shell",
                                                                     "arguments": json.dumps({"command": ["make", "build"]})}},
             {"type": "response_item", "timestamp": ts, "payload": {"type": "message", "role": "assistant",
                                                                     "content": [{"type": "output_text", "text": answer}]}}]
    path = folder / f"rollout-{time.strftime('%Y-%m-%dT%H-%M-%S', day)}-{sid}.jsonl"
    path.write_text("\n".join(json.dumps(line, ensure_ascii=False) for line in lines) + "\n", encoding="utf-8")
    then = NOW - days_ago * 86400
    os.utime(path, (then, then))
    return path


def git_repo(path, guide="这是一个演示仓库，用来跑首次导入的测试。"):
    path.mkdir(parents=True, exist_ok=True)
    (path / ".git").mkdir(exist_ok=True)
    (path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (path / "README.md").write_text(f"# demo\n\n{guide}\n", encoding="utf-8")
    return path


class World(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.claude, self.codex = self.root / "home" / ".claude", self.root / "home" / ".codex"
        self.state = self.root / "data" / "harness-cli_fake"
        self.state.mkdir(parents=True)
        self.env = {"HOME": str(self.root / "home")}
        self.work = self.root / "work"
        self.app = git_repo(self.work / "app")
        self.lib = git_repo(self.work / "lib", "本仓库提供演示用的库。")
        # A worktree of app, as `git worktree add` leaves it: a .git file naming the main checkout's worktrees/.
        self.tree = self.work / "app-wt"
        self.tree.mkdir()
        (self.app / ".git" / "worktrees" / "app-wt").mkdir(parents=True)
        (self.app / ".git" / "worktrees" / "app-wt" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (self.tree / ".git").write_text(f"gitdir: {self.app}/.git/worktrees/app-wt\n", encoding="utf-8")
        self.enterContext(mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.root / "data")}))
        # The test runner's temporary files are on /dev/shm, a temporary root core/path_memory.py never notes.
        self.enterContext(mock.patch.object(path_memory, "TEMP_ROOTS", ()))

    def sessions(self):
        claude_session(self.claude, str(self.app), "11111111-1111-4111-8111-111111111111",
                       [("修一下登录页的跳转 bug", "改好了，测试通过"), ("再补一个单测 token=abcdef123456", "补好了")],
                       days_ago=1)
        claude_session(self.claude, str(self.tree), "22222222-2222-4222-8222-222222222222",
                       [("在 worktree 里试重构 router", "重构完成")], days_ago=4)
        codex_session(self.codex, str(self.lib), "33333333-3333-4333-8333-333333333333",
                      "给库加一个缓存层，key 用 sk-live-abcdefghijklmnop", "加好了", days_ago=2)  # privacy: allow 假令牌，测脱敏
        codex_session(self.codex, str(self.lib), "44444444-4444-4444-8444-444444444444", "缓存层加上过期时间", "加好了",
                      days_ago=5)
        # Covey's own: by a marker, by the data root, by the session index.
        claude_session(self.claude, str(self.app), "55555555-5555-4555-8555-555555555555",
                       [("看看仓库", "看完了")], days_ago=1, marker="当前时间：…\n本任务检查点文件：/x\n")
        claude_session(self.claude, str(self.root / "data" / "home"), "66666666-6666-4666-8666-666666666666",
                       [("主目录里跑的", "好")], days_ago=1)
        claude_session(self.claude, str(self.lib), "77777777-7777-4777-8777-777777777777", [("话题跑的", "好")], days_ago=1)
        (self.state / "session_index.jsonl").write_text(json.dumps({"session_id": "77777777-7777-4777-8777-777777777777"})
                                                        + "\n", encoding="utf-8")
        # Too old for the window.
        claude_session(self.claude, str(self.lib), "88888888-8888-4888-8888-888888888888", [("很久以前的事", "好")],
                       days_ago=120)


class AgentHistoryTest(World):
    def test_both_formats_are_cut_into_turns_and_the_window_is_kept(self):
        self.sessions()
        rows = agent_history.sources(90, environ=self.env, now=NOW)
        names = {path.name for path, *_ in rows}
        self.assertNotIn("88888888-8888-4888-8888-888888888888.jsonl", names)
        self.assertEqual([row[2] for row in rows], sorted((row[2] for row in rows), reverse=True))  # Newest first.
        claude = next(path for path, kind, *_ in rows if path.stem.startswith("1111"))
        turns = list(agent_history.turns(claude, agent_history.CLAUDE))
        self.assertEqual([t["request"] for t in turns], ["修一下登录页的跳转 bug", "再补一个单测 token=abcdef123456"])
        self.assertEqual((turns[0]["cwd"], turns[0]["branch"], turns[0]["model"]), (str(self.app), "main", "claude-opus-5-5"))
        self.assertIn("$ pytest -q", turns[0]["steps"][0])
        codex = next(path for path, kind, *_ in rows if "3333" in path.name)
        found = list(agent_history.turns(codex, agent_history.CODEX))
        self.assertEqual(len(found), 1)  # The injected environment context is no request.
        self.assertEqual((found[0]["cwd"], found[0]["final"], found[0]["model"]), (str(self.lib), "加好了", "gpt-6-astra"))
        self.assertIn("$ make build", found[0]["steps"][0])

    def test_coveys_own_sessions_are_told_apart(self):
        self.sessions()
        known = agent_history.covey_sessions(self.state)
        data = str(self.root / "data")
        verdicts = {}
        for path, kind, *_ in agent_history.sources(90, environ=self.env, now=NOW):
            found = list(agent_history.turns(path, kind))
            verdicts[path.name[:4] if kind == "claude" else path.name.rsplit("-", 5)[-5][:4]] = \
                agent_history.covey_session(found, data_root=data, known=known)
        self.assertEqual({k for k, v in verdicts.items() if v}, {"5555", "6666", "7777"})


class HistoryIndexTest(World):
    def test_built_searched_and_secrets_hidden(self):
        if not history_index.fts_available():
            self.skipTest("SQLite here has no FTS5")
        self.sessions()
        stats = history_index.build(self.state, 90, environ=self.env, now=NOW, data_root=str(self.root / "data"))
        self.assertEqual((stats["sessions"], stats["skipped_covey"], stats["turns"]), (4, 3, 5))
        text = history_index.render(history_index.search(self.state, "登录页 跳转"))
        self.assertIn("修一下登录页的跳转 bug", text)
        self.assertIn(str(self.app), text)
        everything = history_index.render(history_index.search(self.state, "单测 缓存层"))
        self.assertNotIn("abcdef123456", everything)
        self.assertNotIn("sk-live-abcdefghijklmnop", everything)  # privacy: allow 假令牌，测脱敏
        self.assertIn("[已隐藏]", everything)
        self.assertIn(history_index.EMPTY, history_index.render(history_index.search(self.state, "完全不相干的词语")))
        only = history_index.search(self.state, "缓存层", workspace="lib")
        self.assertEqual({group["ws"] for group in only["groups"]}, {"lib"})
        again = history_index.build(self.state, 90, environ=self.env, now=NOW, data_root=str(self.root / "data"))
        self.assertEqual(again["files"], 0)  # Nothing changed: no file read again.
        self.assertIn("没有找到", history_index.render(history_index.search(self.root / "elsewhere", "登录")))

    def test_the_command_answers_as_the_butler_asks_it(self):
        if not history_index.fts_available():
            self.skipTest("SQLite here has no FTS5")
        self.sessions()
        history_index.build(self.state, 90, environ=self.env, now=NOW, data_root=str(self.root / "data"))
        script = Path(__file__).resolve().parents[1] / "bin" / "covey_history.py"
        done = subprocess.run([sys.executable, "-B", str(script), "--state-dir", str(self.state), "search", "--since", "30d",
                               "--", "登录页"], capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("修一下登录页的跳转 bug", done.stdout)
        self.assertLess(len(done.stdout.encode()), history_index.OUTPUT_BYTES + 100)

    def test_sorts_and_temporary_tables_stay_in_memory(self):
        # A Bridge's TMPDIR is its state directory's tmp/; on virtio_pfs SQLite's temp files fail ("disk I/O error"), so the
        # 首次导入 card's ORDER BY scans never ran. Both kinds of connection keep them in memory (2 = MEMORY).
        path = history_index.db_path(self.state)
        write = history_index.connect(path, write=True)
        try:
            self.assertEqual(write.execute("PRAGMA temp_store").fetchone()[0], 2)
        finally:
            write.close()
        read = history_index.connect(path)
        try:
            self.assertEqual(read.execute("PRAGMA temp_store").fetchone()[0], 2)
            indexes = {row[1] for row in read.execute("PRAGMA index_list(turns)")}
            self.assertIn("turns_dead_ts", indexes)
        finally:
            read.close()

    def test_connect_uri_handles_special_chars_and_meta_counts_handle_connect_errors(self):
        import sqlite3
        special = self.root / "dir with #hash?query" / "index.sqlite"
        write = history_index.connect(special, write=True)
        write.close()
        read = history_index.connect(special)
        try:
            self.assertEqual(read.execute("SELECT count(*) FROM turns").fetchone()[0], 0)
        finally:
            read.close()
        history_index.connect(history_index.db_path(self.state), write=True).close()
        with mock.patch.object(history_index, "connect", side_effect=sqlite3.OperationalError("disk I/O error")):
            self.assertEqual(history_index.meta(self.state), {})
            self.assertEqual(history_index.counts(self.state), {})

    def test_scrub(self):
        for secret in ("password=hunter2hunter2", "Authorization: Bearer abcdefghijklmnop", "ghp_abcdefghijklmnopqrstu",
                       "AKIAABCDEFGHIJKLMNOP", "https://me:pa55word@example.com/x",  # privacy: allow 假令牌，测脱敏
                       "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----"):
            with self.subTest(secret=secret[:12]):
                hidden = history_index.scrub(f"看这里 {secret} 完")
                self.assertIn("[已隐藏]", hidden)
                self.assertTrue(hidden.startswith("看这里"))
        self.assertEqual(history_index.scrub("普通的一句话 /abs/path"), "普通的一句话 /abs/path")


class FirstImportTest(World):
    def test_run_notes_the_used_projects_once_and_undo_takes_them_back(self):
        self.sessions()
        covey = self.root / "data" / "bin" / "covey"
        record = first_import.run(self.state, 90, environ=self.env, now=NOW, home=str(self.work.parent / "nohome"),
                                  data_root=str(self.root / "data"), covey_command=str(covey))
        self.assertEqual(record["state"], first_import.DONE, record.get("error"))
        noted = {item["path"]: item for item in record["repos"]}
        # app: one day itself plus its worktree's (folded in) = two days; lib: two days. Both git checkouts.
        self.assertEqual(set(noted), {str(self.app), str(self.lib)})
        repos = {repo.path: repo for repo in repomap.read(self.state)}
        self.assertEqual({repos[p].added_by for p in noted}, {"import"})
        self.assertIn("演示", repos[str(self.lib)].note)  # 用途 from its own guide.
        if history_index.fts_available():
            self.assertTrue(history_index.ready(self.state))
            self.assertIn(str(covey), history_index.wrapper_path(self.state).read_text())
        lines = "\n".join(first_import.summary(record))
        self.assertIn("常用路径：记下 2 个", lines)
        self.assertIn("Claude Code 只保留最近 30 天", lines)  # No settings.json: Claude Code's default.
        same = first_import.run(self.state, 90, environ=self.env, now=NOW)
        self.assertEqual(same["batch"], record["batch"])  # Done once: not again unless asked.
        path_memory.edit(self.state, "lib", note="主人自己改过的用途")
        undone = first_import.undo(self.state)
        self.assertEqual(undone["removed"], ["app"])
        self.assertEqual(len(undone["kept"]), 1)  # lib changed since: it stays, said.
        self.assertEqual({repo.path for repo in repomap.read(self.state)}, {str(self.lib)})
        self.assertFalse(history_index.db_path(self.state).exists())
        self.assertEqual(first_import.latest(self.state)["state"], first_import.UNDONE)

    def test_one_day_directories_and_fixtures_are_left_out(self):
        once = git_repo(self.work / "once")
        claude_session(self.claude, str(once), "99999999-9999-4999-8999-999999999999", [("试一下", "好"), ("再试", "好")],
                       days_ago=0, spread=False)
        fixture = self.work / "runs" / "out"
        fixture.mkdir(parents=True)
        (fixture / "README.md").write_text("# out\n\n这是一次运行的输出目录。\n", encoding="utf-8")
        for day in (1, 2):
            claude_session(self.claude, str(fixture), f"aaaaaaa{day}-aaaa-4aaa-8aaa-aaaaaaaaaaaa", [("跑", "好"), ("再跑", "好")],
                           days_ago=day * 3, spread=False)
        counts = first_import.tally(first_import._parsed(self.state, 90, environ=self.env, now=NOW))
        self.assertEqual(first_import.candidates(self.state, counts), [])
        self.assertEqual(first_import.fold(str(self.tree)), (str(self.app), "git"))


class InstallerImportTest(unittest.TestCase):
    def test_a_new_service_gets_the_history_command_and_the_import_starts_once_it_is_up(self):
        from covey.service import installer
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for flags, wanted in (((), True), (("--no-import",), False)):
            with self.subTest(flags=flags):
                args = installer.parser().parse_args(["--data-home", str(root / "data"), "--workdir", str(root / "work"),
                                                      *flags])
                ins = installer.Installer(args, env={"PATH": "/usr/bin", "HOME": str(root)}, say=lambda text: None,
                                          interactive=False)
                ins.app_id, ins.fresh = "cli_fake", True
                ins.history_command()
                state = root / "data" / "harness-cli_fake"
                self.assertEqual(ins.env.get("COVEY_HISTORY_CMD") == str(history_index.wrapper_path(state)), wanted)
                with mock.patch.object(installer, "spawn_import") as spawned:
                    ins.start_import()
                self.assertEqual(spawned.called, wanted)
                if wanted:
                    argv, log, _env = spawned.call_args.args
                    self.assertEqual(argv[3:6], ["run", "--state-dir", str(state)])
                    self.assertIn(str(home.bin_dir(root / "data") / home.SHIM), argv)
                    self.assertEqual(log, first_import.folder(state) / "install-run.log")
        ins = installer.Installer(installer.parser().parse_args(["--data-home", str(root / "data")]),
                                  env={"PATH": "/usr/bin", "COVEY_HISTORY_CMD": "/abs/mine"}, say=lambda text: None,
                                  interactive=False)
        ins.app_id = "cli_fake"
        ins.history_command()
        self.assertEqual(cenv.get("COVEY_HISTORY_CMD", "", ins.env), "/abs/mine")  # One the shell set stays.

    def test_the_covey_command_has_history(self):
        self.assertIn('history) shift; exec "{python}" -B "{bin}/covey_history.py"', home.SHIM_TEXT)


if __name__ == "__main__":
    unittest.main()


def git(path, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com"}
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, env=env)


def real_repo(path):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    (path / "README.md").write_text("# demo\n\n这是一个演示仓库。\n", encoding="utf-8")
    git(path, "add", "README.md")
    git(path, "commit", "-q", "-m", "init")
    return path


class CandidatesTest(World):
    def setUp(self):
        super().setUp()
        if not history_index.fts_available():
            self.skipTest("SQLite here has no FTS5")

    def build(self):
        history_index.build(self.state, 90, environ=self.env, now=NOW, data_root=str(self.root / "data"))

    def test_the_signals_the_rules_can_see(self):
        from covey.core import import_candidates as c
        asked, clean, stopped = real_repo(self.work / "asked"), real_repo(self.work / "clean"), real_repo(self.work / "stopped")
        branchy, dirty = real_repo(self.work / "branchy"), real_repo(self.work / "dirty")
        git(branchy, "checkout", "-q", "-b", "feature")
        (branchy / "x.txt").write_text("x", encoding="utf-8")
        git(branchy, "add", "x.txt")
        git(branchy, "commit", "-q", "-m", "wip")
        (dirty / "README.md").write_text("changed", encoding="utf-8")
        for name, path, branch in (("asked", asked, "main"), ("clean", clean, "main"), ("stopped", stopped, "main"),
                                   ("branchy", branchy, "feature"), ("dirty", dirty, "main")):
            session = claude_session(self.claude, str(path), f"{name[:8]:0<8}-0000-4000-8000-000000000000",
                                     [(f"{name} 第一件事", "好"), (f"{name} 第二件事", "好")], days_ago=1, branch=branch)
            if name == "asked":
                with open(session, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"type": "user", "cwd": str(path), "message": {"role": "user", "content": "还有一处没改完吧？"}},
                                        ensure_ascii=False) + "\n")
            if name == "stopped":
                with open(session, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"type": "user", "cwd": str(path), "message": {"role": "user", "content": [
                        {"type": "text", "text": "[Request interrupted by user]"}]}}) + "\n")
        self.build()
        found = {row["repo"]: row["why"] for row in c.unfinished(self.state, now=NOW)}
        self.assertEqual(found, {"asked": [c.ASKED], "stopped": [c.STOPPED], "branchy": [c.AHEAD], "dirty": [c.DIRTY]})
        self.assertNotIn("clean", found)  # Ended on an answer, nothing left: the rules cannot say (the model's part).
        from covey.cards import first_import as card
        self.assertEqual(card.WHY[c.ASKED], "停在你的提问上")

    def test_projects_are_long_multi_turn_work_on_one_branch(self):
        from covey.core import import_candidates as c
        repo = real_repo(self.work / "pipeline")
        for n, days_ago in enumerate((2, 5, 9)):
            claude_session(self.claude, str(repo), f"aaaa000{n}-0000-4000-8000-000000000000",
                           [(f"缓存层第 {n} 步：{i}", "好") for i in range(4)], days_ago=days_ago, branch="cache-layer")
        for n in range(12):  # A script's one-shot runs: many sessions, one turn each.
            claude_session(self.claude, str(self.lib), f"bbbb{n:04d}-0000-4000-8000-000000000000", [("跑状态脚本", "好")],
                           days_ago=n % 4)
        self.build()
        found = c.projects(self.state, now=NOW)
        self.assertEqual([(row["repo"], row["branch"], row["sessions"]) for row in found], [("pipeline", "cache-layer", 3)])
        self.assertGreaterEqual(found[0]["days"], c.PROJECT_DAYS)
        self.assertTrue(found[0]["first"].startswith("缓存层第 2 步"))  # The earliest session (9 days ago) says what it is.
        self.assertEqual(c.projects(self.state, home=str(repo), now=NOW), [])  # The home itself is never a project.

    def test_standing_requirements_and_a_projects_excerpts(self):
        from covey.core import import_candidates as c
        repo = real_repo(self.work / "svc")
        claude_session(self.claude, str(repo), "cccc0001-0000-4000-8000-000000000000",
                       [("以后提交前都先跑一遍单测", "好"), ("修一下超时", "改好了，原因是连接池太小")], days_ago=1)
        claude_session(self.claude, str(repo), "cccc0002-0000-4000-8000-000000000000",
                       [("以后提交前都先跑一遍单测！", "好"), ("看看日志", "看完了")], days_ago=3)
        self.build()
        lines = c.rule_lines(self.state, now=NOW)
        self.assertEqual((lines[0]["text"][:6], lines[0]["sessions"], lines[0]["repo"]), ("以后提交前都", 2, "svc"))
        self.assertTrue(all(any(cue in line["text"] for cue in c.RULE_CUES) for line in lines))
        found = c.repo_excerpts(self.state, repo, now=NOW)
        self.assertEqual(found["commands"][0], ("pytest -q", 4))
        self.assertIn("原因是连接池太小", " ".join(found["finals"]))
        self.assertEqual(c.repo_excerpts(self.state, self.work / "nothing", now=NOW), {"commands": [], "finals": []})

    def test_the_card_says_what_was_taken_and_what_a_click_does(self):
        from covey.cards import first_import as card
        view = {"days": 90, "kept_days": 30, "sessions": {"claude": 3, "codex": 1}, "turns": 9, "repos": ["app", "lib"],
                "unfinished": [{"repo": "app", "branch": "fix", "when": "2026-11-29T10:00:00Z", "last": "再看看",
                                "why": ["asked", "dirty"]}],
                "projects": [{"repo": "lib", "branch": "cache", "days": 4, "turns": 20, "first": "加缓存"}],
                "repos_known": 2, "calls": 3, "batch": "imp-x"}
        text = json.dumps(card.card(view), ensure_ascii=False)
        for words in ("全部导入", "先不导", "撤销已导入的", "Claude Code 只保留最近 30 天", "加缓存", "再看看", "11 月 29 日",
                      "停在你的提问上、有未提交的改动", "负责人先整理现状发给你，不派活", "等你选"):
            self.assertIn(words, text)
        done = json.dumps(card.card({**view, "state": card.DONE, "outcome": "建了 1 个专项"}), ensure_ascii=False)
        self.assertNotIn(card.ALL, done)  # Once decided, no buttons.
        self.assertIn("建了 1 个专项", done)
