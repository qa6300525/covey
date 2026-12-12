"""The home (core/home.py), the repo map and the ``covey repo`` command (core/repomap.py), the repositories a topic uses
(core/topic_repos.py, app/turns/repos_turn.py), the turn's home block and environment (app/turns/home_turn.py), a diff across
repositories (core/diff.py) and a Codex turn's writable roots (backends/codex/appserver.py)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context
from support.git import commit_all, init_git_repo, run_git
from covey.app.turns import home_turn, repos_turn, runner
from covey.backends.codex import appserver
from covey.core import home, repomap, topic_repos
from covey.core.diff import NO_BASE, capture_job_diff_snapshot, finalize_job_diff, missing_in_repos
from covey.core.task_processes import TASK_DIR_ENV
from covey.core.trace import ToolTrace

TOPIC = "abcdef1234567890"
# The digests HomeRulesTest freezes: each turn's home block (the prompt cache prefix) and AGENTS.md's standard part.
TURN_RULES_DIGEST = "d30584a640751052"
STANDARD_PART_DIGEST = "cf4ebcaf70e2fa70"  # T1255: v6, replace echoed jargon in code_boundary.


def make_repo(root: Path, rules="# 规范\n只在 worktree 里改。\n") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    init_git_repo(root)
    (root / "AGENTS.md").write_text(rules, encoding="utf-8")
    (root / "app.py").write_text("print('old')\n", encoding="utf-8")
    commit_all(root)
    run_git(root, "branch", "-M", "main")
    return root


def trace_of(*steps) -> dict:
    return {"steps": {str(i): {"title": title, "detail": detail, "status": "done"} for i, (title, detail) in enumerate(steps)},
            "children": {}}


class Sandbox(unittest.TestCase):
    """A data root, a state directory and a home of their own; COVEY_* of this process cleared."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data, self.state, self.home = self.root / "data", self.root / "state", self.root / "home"
        for folder in (self.data, self.state, self.home):
            folder.mkdir()
        patcher = mock.patch.dict(os.environ, {**{k: v for k, v in os.environ.items()
                                                  if not k.startswith(("COVEY_", "LARK_BRIDGE_"))},
                                               "COVEY_DATA_HOME": str(self.data)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        topic_repos.cache.clear()

    def topic(self, **fields) -> Path:
        folder = self.state / "topics" / TOPIC
        folder.mkdir(parents=True, exist_ok=True)
        data = {"topic_id": TOPIC, "chat_id": "oc_dm", "topic_number": 7, "workspace_name": "ws", "workdir": str(self.home),
                **fields}
        (folder / "topic.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return folder / "topic.json"

    def ctx(self, **overrides):
        fields = dict(default_workdir=self.home, workdir=self.home, state_dir=self.state,
                      history_path=self.state / "topics" / TOPIC / "history.jsonl", topic_id=TOPIC)
        return make_context(self.root, **{**fields, **overrides})

    def topic_data(self) -> dict:
        return json.loads((self.state / "topics" / TOPIC / "topic.json").read_text(encoding="utf-8"))


class HomeTest(Sandbox):
    def test_a_new_home_gets_its_few_files_and_a_taken_over_one_none(self):
        fresh = self.root / "fresh"
        made = home.seed_home(fresh)
        self.assertLessEqual({"AGENTS.md", "CLAUDE.md", ".ignore", home.SEED_MARK, ".skills/", "tasks/runs/",
                              ".claude/skills", ".agents/skills"}, set(made))
        self.assertEqual((fresh / "AGENTS.md").read_text(), (fresh / "CLAUDE.md").read_text())
        self.assertLessEqual(len((fresh / "AGENTS.md").read_text().splitlines()), 45)
        self.assertIn(home.TASKS_README, made)
        self.assertEqual(os.readlink(fresh / ".claude" / "skills"), "../.skills")
        self.assertTrue(home.seeded(fresh))
        self.assertEqual(home.seed_home(fresh), [])  # Again: everything is there.
        (self.home / "notes.txt").write_text("mine")
        self.assertEqual(home.seed_home(self.home), [])  # Taken over: nothing written into it.
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), ["notes.txt"])

    def test_the_standard_rules_cover_the_homes_care_and_name_nothing_of_one_deployment(self):
        """T984: AGENTS.md (≤45 lines) and tasks/README.md say where scripts, run data and shared tools go, keep off /tmp
        and secrets, bound every search, send project code to its repository and devices through ``covey device``, and
        where a lesson is written back; Covey's part between the marks, the user's after it."""
        text = home.AGENTS_TEXT
        for part in ("tasks/sessions/", "本话题产物目录（每轮规则里写着）", "tasks/shared/", "/tmp", "密钥", "凭据", "timeout", "进程组",
                     "covey repo use <名字> --write", "covey repo use <名字>", "covey device", "只读", "记忆",
                     "仓库的 `AGENTS.md`", ".skills/", "常用路径", "本机环境", "主目录的 AGENTS.md", "sidecar", "生造压缩词"):
            self.assertIn(part, text)
        # R5 (A5): the outputs are where the turn's rules say (home.json's template), never a fixed directory of the home.
        for fixed in ("tasks/runs/", "<日期>-T<话题号>-<短名>"):
            self.assertNotIn(fixed, home.RULES)
            self.assertNotIn(fixed, home.TASKS_TEXT)
        self.assertTrue(text.startswith(home.RULES_BEGIN))
        self.assertLess(text.index(home.RULES_END), text.index("## 自己的约定"))
        for part in ("sessions/", "runs/", "shared/", "README.md"):
            self.assertIn(part, home.TASKS_TEXT)
        for words in (text, home.TASKS_TEXT):
            self.assertNotRegex(words, r"/mnt/|/home/|/Users/|/data/|@\w+\.com")

    def test_sync_rules_brings_the_standard_part_up_to_date_and_keeps_the_rest(self):
        own = "\n## 自己的约定\n\n- 回复先给结论\n"
        older = "# 我的主目录\n" + home.RULES_BEGIN + " 旧说明 -->\n旧的一条\n" + home.RULES_END + "\n" + own
        synced = home.sync_rules(older)
        self.assertEqual(synced, "# 我的主目录\n" + home.RULES + own)
        self.assertIsNone(home.sync_rules(synced))  # Already this release's: nothing to write.
        self.assertEqual(home.sync_rules(home.OLD_AGENTS_TEXTS[0]), home.AGENTS_TEXT)  # The old five rules, untouched.
        for kept in (home.OLD_AGENTS_TEXTS[0] + "6. 我加的\n", "# 我自己写的规矩\n",
                     home.RULES_END + "\n" + home.RULES_BEGIN + " -->\n", home.RULES + home.RULES):
            self.assertIsNone(home.sync_rules(kept))  # By hand without the marks, or the marks broken.

    def test_refresh_updates_a_home_covey_made_and_writes_nothing_into_one_taken_over(self):
        fresh = self.root / "fresh"
        home.seed_home(fresh)
        (fresh / "AGENTS.md").write_text(home.OLD_AGENTS_TEXTS[0])
        mine = home.AGENTS_TEXT.replace("原样保留。\n", "原样保留。\n\n- 只在 worktree 里改\n")
        (fresh / "CLAUDE.md").write_text(mine.replace("这是 Covey 的主目录", "旧的标准段"))
        (fresh / home.TASKS_README).unlink()
        self.assertEqual(sorted(home.refresh(fresh)), ["AGENTS.md", "CLAUDE.md", home.TASKS_README])
        self.assertEqual((fresh / "AGENTS.md").read_text(), home.AGENTS_TEXT)
        self.assertEqual((fresh / "CLAUDE.md").read_text(), mine)
        self.assertEqual(home.refresh(fresh), [])  # Idempotent.
        (fresh / "AGENTS.md").write_text("# 全是我自己写的\n")
        self.assertEqual(home.refresh(fresh), [])
        self.assertEqual((fresh / "AGENTS.md").read_text(), "# 全是我自己写的\n")
        taken = self.home
        (taken / "AGENTS.md").write_text(home.OLD_AGENTS_TEXTS[0])  # Even the old text: not Covey's home.
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in taken.iterdir()}
        self.assertEqual(home.refresh(taken), [])
        self.assertEqual({p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in taken.iterdir()}, before)
        self.assertEqual(home.refresh(self.root / "missing"), [])
        self.assertFalse((self.root / "missing").exists())

    def test_home_json_is_written_only_for_a_home_covey_made(self):
        self.assertIn("taken-over", home.migrate_v1(self.state, self.home))
        self.assertFalse(home.configured(self.state))
        fresh = self.root / "fresh"
        home.seed_home(fresh)
        self.assertIn("defaults", home.migrate_v1(self.state, fresh))
        self.assertEqual(home.read(self.state), home.HomeConfig())
        self.assertIn("already", home.migrate_v1(self.state, fresh))

    def test_the_environment_names_the_home_topic_and_state_with_covey_first_on_path(self):
        ctx = self.ctx()
        with mock.patch.dict(os.environ, {"PATH": f"/usr/bin{os.pathsep}{self.data / 'bin'}"}):
            found = home.env(ctx)
        self.assertEqual((found["COVEY_HOME"], found["COVEY_TOPIC"], found["COVEY_STATE"]),
                         (str(self.home), TOPIC, str(self.state)))
        self.assertEqual(found["PATH"].split(os.pathsep), [str(self.data / "bin"), "/usr/bin"])
        self.assertEqual(found["GIT_PAGER"], "cat")
        self.assertEqual(home.env(self.ctx(device="gpu1")), {})  # A device's process gets the device's names only.

    def test_child_process_env_injects_git_pager_cat_locally(self):
        from covey.core import process_env

        with mock.patch.dict(os.environ, {"GIT_PAGER": "less"}):
            local_env = process_env.child_process_env(self.home)
        self.assertEqual(local_env["GIT_PAGER"], "cat")

    def test_the_outputs_directory_renders_the_templates(self):
        config = home.HomeConfig(runs_template="{home}/misc/runs/{date}-{slug}-{topic8}/{run}", run_scope="turn")
        started = time.mktime((2026, 11, 27, 3, 0, 0, 0, 0, -1))
        self.assertEqual(home.topic_dir(config, "/h", number=7, topic_id=TOPIC, title="Fix the Diff 基线", started=started),
                         "/h/misc/runs/20261127-fix-the-diff-abcdef12")
        run = home.run_dir_for(config, "/h", number=7, topic_id=TOPIC, title="中文", started=started, task_key="om_x1y2",
                               now=started)
        self.assertEqual(run, "/h/misc/runs/20261127-topic-abcdef12/20261127-0300-omx1")
        self.assertEqual(home.run_dir_for(home.HomeConfig(), "/h", number=7, topic_id=TOPIC, started=started, now=started),
                         "/h/tasks/runs/20261127-T7-topic/20261127")
        cache = home.cache_env(self.root / "run")
        self.assertEqual(cache["TMPDIR"], str(self.root / "run" / "tmp"))
        self.assertTrue((self.root / "run" / "cache").is_dir())

    def test_the_run_and_session_roots_come_from_the_templates_and_never_are_the_home(self):
        """T923 §7: a repository under the home's runs or sessions root is a topic's draft or fixture (core/topic_repos.py
        skip_roots): a seed home's ``tasks/runs`` and ``tasks/sessions``, a taken-over one's by its home.json; a template
        that puts runs in the home itself gives no root."""
        self.assertEqual(home.task_roots(home.HomeConfig(), self.home),
                         (str(self.home / "tasks" / "runs"), str(self.home / "tasks" / "sessions")))
        mine = home.HomeConfig(runs_template="{home}/misc-tasks/runs/{date}-{slug}-{topic8}/{run}",
                               sessions_template="{home}/misc-tasks/sessions/{date}-{slug}-{topic8}")
        self.assertEqual(home.task_roots(mine, self.home),
                         (str(self.home / "misc-tasks" / "runs"), str(self.home / "misc-tasks" / "sessions")))
        flat = home.HomeConfig(runs_template="{home}/{date}-T{no}/{run}", sessions_template="{home}/s/T{no}")
        self.assertEqual(home.task_roots(flat, self.home), (str(self.home / "s"),))
        self.assertEqual(topic_repos.skip_roots(self.state, self.home),
                         (str(self.data), str(self.home / "tasks" / "runs"), str(self.home / "tasks" / "sessions")))

    def test_the_shim_is_written_and_written_again_when_its_release_is_gone(self):
        old, new = self.root / "rel1" / "bin", self.root / "rel2" / "bin"
        for folder in (old, new):
            folder.mkdir(parents=True)
            (folder / "covey_repo.py").write_text("")
        shim = home.ensure_shim(tool_bin=old)
        self.assertEqual(shim, self.data / "bin" / "covey")
        self.assertIn(f'"{old}/covey_repo.py"', shim.read_text())
        self.assertTrue(shim.stat().st_mode & 0o100)  # Executable (os.access says no on a noexec test directory).
        home.ensure_shim(tool_bin=new)
        self.assertIn(str(old), shim.read_text())  # Its release is there: kept.
        (old / "covey_repo.py").unlink()
        home.ensure_shim(tool_bin=new)
        self.assertIn(f'"{new}/covey_repo.py"', shim.read_text())
        home.ensure_shim(tool_bin=old.parent / "x", force=True)  # A deploy points it at its release.
        self.assertIn("/rel1/x/covey_repo.py", shim.read_text())

    def test_shim_exports_default_data_home_and_respects_override(self):
        import subprocess
        import sys
        from support import exec_tempdir

        with exec_tempdir() as tmp:
            base = Path(tmp).resolve()
            data_root = base / "my covey-data"
            release_bin = data_root / "releases" / "rel1" / "bin"
            release_bin.mkdir(parents=True)
            (release_bin / "covey_repo.py").write_text("", encoding="utf-8")
            (release_bin / "covey_plugins.py").write_text(
                "import os; print(os.environ.get('COVEY_DATA_HOME', ''))\n",
                encoding="utf-8",
            )
            shim = home.ensure_shim(data_root, tool_bin=release_bin, force=True)
            self.assertIsNotNone(shim)
            self.assertIn("export COVEY_DATA_HOME=", shim.read_text(encoding="utf-8"))

            # Without COVEY_DATA_HOME (typical SSH shell), bin/covey exports its owning data root.
            clean_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            done = subprocess.run([str(shim), "plugins"], env=clean_env, capture_output=True, text=True, check=True)
            self.assertEqual(done.stdout.strip(), str(data_root))

            # Explicit COVEY_DATA_HOME or legacy LARK_BRIDGE_DATA_HOME is respected and not overwritten.
            explicit = str(base / "explicit-data")
            done_override = subprocess.run(
                [str(shim), "plugins"],
                env={**clean_env, "COVEY_DATA_HOME": explicit},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(done_override.stdout.strip(), explicit)

            done_legacy = subprocess.run(
                [str(shim), "plugins"],
                env={**clean_env, "LARK_BRIDGE_DATA_HOME": explicit},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(done_legacy.stdout.strip(), "")

            # A legacy shim without COVEY_DATA_HOME export gets healed even when force=False.
            shim.write_text(
                f'#!/bin/sh\ncase "$1" in\n  repo) shift; exec "{sys.executable}" -B "{release_bin}/covey_repo.py" "$@" ;;\nesac\n',
                encoding="utf-8",
            )
            home.ensure_shim(data_root, tool_bin=release_bin, force=False)
            self.assertIn("export COVEY_DATA_HOME=", shim.read_text(encoding="utf-8"))


class RepoMapTest(Sandbox):
    def test_the_map_is_made_once_from_the_workspaces_and_the_repositories_under_the_home(self):
        core = make_repo(self.home / "core")
        make_repo(self.home / "old")
        make_repo(self.home / "lib")
        make_repo(self.home / "x-data")  # Excluded (*-data/).
        run_git(core, "worktree", "add", str(self.home / "core-wt"), "-b", "w")  # A worktree: not listed.
        (self.home / "plain").mkdir()
        (self.state / "workspace-config.json").write_text(json.dumps({"default": "core", "workspaces": {
            "core": str(core), "old": str(self.home / "old"), "plain": str(self.home / "plain"), "gpu": "gpu1:/srv/x"}}))
        (self.state / "main-thread.json").write_text(json.dumps({"workspace_notes": {"core": "核心", "old": "旧仓库（已冻结）"}},
                                                                ensure_ascii=False))
        self.assertIn("3 repositories (worktree)", repomap.migrate_v1(self.state, self.home))
        repos = {repo.name: repo for repo in repomap.read(self.state)}
        self.assertEqual(sorted(repos), ["core", "lib", "old"])
        self.assertEqual((repos["core"].note, repos["core"].status, repos["core"].added_by), ("核心", "active", "migrate"))
        self.assertEqual(repos["old"].status, "frozen")
        self.assertEqual((repos["lib"].added_by, repos["lib"].write_mode), ("discover", "worktree"))
        rendered = (self.state / "repos.md").read_text()  # A taken-over home: the map beside the state, not in the home.
        self.assertIn("| core |", rendered)
        self.assertFalse((self.home / "repos.md").exists())
        self.assertIn("already", repomap.migrate_v1(self.state, self.home))

    def test_a_home_covey_made_writes_in_place_and_has_its_map_in_it(self):
        fresh = self.root / "fresh"
        home.seed_home(fresh)
        make_repo(fresh / "app")
        repomap.migrate_v1(self.state, fresh)
        (repo,) = repomap.read(self.state)
        self.assertEqual(repo.write_mode, "inplace")
        self.assertIn("| app |", (fresh / "repos.md").read_text())

    def test_the_rules_head_is_cut_at_a_line_within_its_bytes(self):
        repo = self.root / "r"
        repo.mkdir()
        (repo / "CLAUDE.md").write_text("第一行\n" + "长" * 2000 + "\n尾巴\n", encoding="utf-8")
        name, text, cut = repomap.rules_head(repo, ("AGENTS.md",), limit=4096)
        self.assertEqual((name, cut), ("CLAUDE.md", True))
        self.assertLessEqual(len(text.encode()), 4096)
        self.assertTrue(text.endswith("\n"))
        self.assertEqual(repomap.rules_head(self.root / "none"), ("", "", False))

    def test_a_used_repository_keeps_its_last_use_and_one_not_listed_is_never_taken_in(self):
        """A listed one read or written gets its last use; one the map does not list is not taken in, written or not (T994: a
        topic's draft or fixture goes to the observation ledger, core/path_ledger.py, and into the map only when the owner says)."""
        repomap.write(self.state, [repomap.Repo(name="a", path="/absolute/a")])
        used = [topic_repos.TopicRepo(name="a", path="/absolute/a"),
                topic_repos.TopicRepo(name="a", path="/absolute/other/a", mode="write"),
                topic_repos.TopicRepo(name="seen", path="/absolute/seen")]
        repomap.note_used(self.state, used, now=100.0)
        repos = repomap.read(self.state)
        self.assertEqual([(r.name, r.path, r.added_by, r.last_used) for r in repos], [("a", "/absolute/a", "owner", 100.0)])

    def test_empty_git_dir_home_and_data_root_are_skipped_by_discover_and_migrate(self):
        valid = make_repo(self.home / "valid")
        (self.home / "empty-git" / ".git").mkdir(parents=True)  # Empty .git directory without HEAD.
        (self.home / "dir-head" / ".git" / "HEAD").mkdir(parents=True)  # HEAD is a directory, not a file.
        # Even if the home itself or the data root has a valid .git/HEAD, neither may enter repos.json.
        init_git_repo(self.home)
        init_git_repo(self.data)
        home_link = self.root / "home-alias"
        home_link.symlink_to(self.home)
        data_link = self.home / "bridge-data-link"
        data_link.symlink_to(self.data)
        tree = self.home / "valid-wt"
        run_git(valid, "worktree", "add", str(tree), "-b", "wt-skip")
        self.assertEqual([r.name for r in repomap.discover(self.home)], ["valid"])
        (self.state / "workspace-config.json").write_text(json.dumps({
            "default": "home",
            "workspaces": {
                "home": str(self.home),
                "home_alias": str(home_link),
                "data_root": str(self.data),
                "data_link": str(data_link),
                "empty_git": str(self.home / "empty-git"),
                "dir_head": str(self.home / "dir-head"),
                "wt": str(tree),
                "valid": str(valid),
            },
        }))
        migrated = repomap.migrate_from_workspaces(self.state, self.home)
        self.assertEqual([r.name for r in migrated], ["valid"])
        repomap.migrate_v1(self.state, self.home)
        self.assertEqual([r.name for r in repomap.read(self.state)], ["valid"])


class MapWriterTest(Sandbox):
    """core/repomap.py ``update`` is the map's one writer (T870): what a newer release wrote kept, a file that cannot be read
    never written over, and a missing one made from ``start`` only when asked."""

    def test_update_keeps_the_files_other_keys_and_the_entries_read_passes_over(self):
        (self.state / "repos.json").write_text(json.dumps({"version": 1, "exclude": ["node_modules/"], "future": {"k": 1}, "repos": [
            {"name": "a", "path": "/absolute/a", "later": True}, {"name": "gpu", "path": "gpu1:~/x"},
            {"name": "", "path": "/absolute/nameless"}]}))
        repomap.update(self.state, lambda repos: [*repos, repomap.Repo(name="b", path="/absolute/b")])
        raw = json.loads((self.state / "repos.json").read_text())
        self.assertEqual((raw["exclude"], raw["future"]), (["node_modules/"], {"k": 1}))
        self.assertEqual([item["name"] for item in raw["repos"]], ["a", "b", "gpu", ""])
        self.assertEqual(raw["repos"][2:], [{"name": "gpu", "path": "gpu1:~/x"}, {"name": "", "path": "/absolute/nameless"}])
        self.assertTrue(raw["repos"][0]["later"])

    def test_a_file_that_cannot_be_read_raises_and_stays(self):
        for text, why in (("{oops", "read"), ("[1]", "format")):
            (self.state / "repos.json").write_text(text)
            with self.assertRaises(repomap.Unreadable) as raised:
                repomap.update(self.state, lambda repos: [repomap.Repo(name="b", path="/absolute/b")])
            self.assertEqual((str(raised.exception), (self.state / "repos.json").read_text()), (why, text))
            repomap.note_used(self.state, [topic_repos.TopicRepo(name="b", path="/absolute/b")])  # A turn's settle: no error.
            self.assertEqual((self.state / "repos.json").read_text(), text)

    def test_a_status_or_write_mode_a_newer_release_wrote_is_written_back_as_it_was(self):
        (self.state / "repos.json").write_text(json.dumps({"version": 1, "repos": [
            {"name": "a", "path": "/absolute/a", "status": "archived", "write_mode": "sparse"}]}))
        (repo,) = repomap.read(self.state)
        self.assertEqual((repo.status, repo.write_mode), ("active", "worktree"))  # Read as the defaults here.
        repomap.note_used(self.state, [topic_repos.TopicRepo(name="a", path="/absolute/a")], now=5.0)
        (item,) = json.loads((self.state / "repos.json").read_text())["repos"]
        self.assertEqual((item["status"], item["write_mode"], item["last_used"]), ("archived", "sparse", 5.0))
        repomap.update(self.state, lambda repos: [repomap.replace(repos[0], status="frozen")])
        (item,) = json.loads((self.state / "repos.json").read_text())["repos"]
        self.assertEqual((item["status"], item["write_mode"]), ("frozen", "sparse"))

    def test_a_missing_file_is_made_from_start_only(self):
        repomap.update(self.state, lambda repos: repos)
        self.assertFalse((self.state / "repos.json").exists())
        repomap.update(self.state, lambda repos: repos, start=lambda: [repomap.Repo(name="a", path="/absolute/a")])
        self.assertEqual([repo.name for repo in repomap.read(self.state)], ["a"])


class MigrateStepsTest(Sandbox):
    """W1's migrations in core/migrate.py (T870): home_v1 and repos_v1 run at the Bridge's start (it passes the home), once;
    maintenance --apply, without the home, leaves them pending; a step that raised runs again; an older release's marks and
    files are left as they were."""

    def migrate(self, **kwargs):
        from covey.core import migrate
        return migrate.migrate(self.state, **kwargs)

    def test_the_bridges_start_writes_home_json_and_the_map_once(self):
        from covey.core import migrate
        seeded = self.root / "seeded"
        home.seed_home(seeded)
        make_repo(seeded / "app")
        self.assertFalse({"home_v1", "repos_v1"} & set(self.migrate()))  # Maintenance --apply: no home, the home's steps wait.
        self.assertFalse(home.configured(self.state) or (self.state / "repos.json").exists())
        self.assertFalse({"home_v1", "repos_v1"} & set(migrate.pending(self.state)))  # Not maintenance's to list.
        summary = self.migrate(workdir=str(seeded))
        self.assertEqual((summary["home_v1"], summary["repos_v1"]), ({"written": 1, "failed": 0}, {"written": 1, "failed": 0}))
        self.assertTrue(home.configured(self.state))
        self.assertEqual([(repo.name, repo.write_mode) for repo in repomap.read(self.state)], [("app", "inplace")])
        self.assertIn("| app |", (seeded / "repos.md").read_text())
        marks = json.loads((self.state / migrate.MIGRATIONS).read_text())
        self.assertTrue(marks["home_v1"]["done"] and marks["repos_v1"]["done"])
        before = (self.state / "repos.json").read_text()
        self.assertEqual(self.migrate(workdir=str(seeded)), {})  # Once: one read of migrations.json from then on.
        self.assertEqual((self.state / "repos.json").read_text(), before)

    def test_a_taken_over_home_gets_no_home_json_and_a_map_already_there_is_kept(self):
        make_repo(self.home / "core")
        repomap.write(self.state, [repomap.Repo(name="mine", path="/absolute/mine", note="用户写的")])
        before = (self.state / "repos.json").read_text()
        summary = self.migrate(workdir=str(self.home))
        self.assertEqual((summary["home_v1"]["written"], summary["repos_v1"]["written"]), (0, 0))
        self.assertFalse(home.configured(self.state))  # Its own AGENTS.md says where outputs go.
        self.assertEqual((self.state / "repos.json").read_text(), before)  # A map an earlier run (or the owner) made stays.
        self.assertIn("| mine |", (self.state / "repos.md").read_text())

    def test_home_repos_and_memory_steps_together_once_and_not_again_after_an_older_release_wrote(self):
        """T870 Wave 2B: home_v1, repos_v1 and M1's memory_v2 in one start; the next start runs none; an older release's
        principle written after a rollback is not taken (memory_v2 imports the global files once, since 0.2.0), and the
        home's two stay done and untouched."""
        from covey.core import memstore
        seeded = self.root / "seeded"
        home.seed_home(seeded)
        make_repo(seeded / "app")
        from covey.core import principles
        principles.save(self.state, "owner", "回复先给结论", now=1.0)  # As every release writes principles.json.
        first = self.migrate(workdir=str(seeded))
        self.assertTrue({"home_v1", "repos_v1", "memory_v2"} <= set(first), first)
        self.assertEqual([e.text for e in memstore.entries(self.state, scope="global")], ["回复先给结论"])
        files = {name: (self.state / name).read_text() for name in ("home.json", "repos.json")}
        self.assertEqual(self.migrate(workdir=str(seeded)), {})
        principles.save(self.state, "owner", "不在主目录根递归搜索", now=2.0)  # An older release's, after a rollback.
        self.assertEqual(self.migrate(workdir=str(seeded)), {})
        self.assertEqual([e.text for e in memstore.entries(self.state, scope="global")], ["回复先给结论"])
        self.assertEqual({name: (self.state / name).read_text() for name in files}, files)

    def test_a_step_that_raised_runs_again_and_an_older_releases_marks_stay(self):
        from covey.core import migrate
        (self.state / migrate.MIGRATIONS).write_text(json.dumps({"older-step": {"done": True, "at": 1}}))
        with mock.patch.object(repomap, "migrate_v1", side_effect=OSError("disk")):
            summary = self.migrate(workdir=str(self.home))
        self.assertEqual(summary["repos_v1"], {"written": 0, "failed": 1})
        self.assertNotIn("repos_v1", migrate.done(self.state))
        self.assertEqual(self.migrate(workdir=str(self.home))["repos_v1"]["failed"], 0)
        marks = json.loads((self.state / migrate.MIGRATIONS).read_text())
        self.assertEqual(marks["older-step"], {"done": True, "at": 1})  # A mark this release does not know is kept as it was.
        self.assertTrue(marks["repos_v1"]["done"])

class CommandTest(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.home / "core")
        repomap.write(self.state, [repomap.Repo(name="core", path=str(self.repo), note="核心")])
        self.topic()
        self.task = self.state / "runs" / "om_1"
        self.task.mkdir(parents=True)
        os.environ.update(COVEY_STATE=str(self.state), COVEY_HOME=str(self.home), COVEY_TOPIC=TOPIC,
                          **{TASK_DIR_ENV: str(self.task)})

    def run_main(self, *argv) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = repomap.main(list(argv))
        return code, out.getvalue()

    def test_use_prints_the_rules_and_writes_only_the_tasks_request(self):
        code, out = self.run_main("use", "core")
        self.assertEqual(code, 0)
        self.assertIn("只在 worktree 里改", out)
        (request,) = topic_repos.requests(self.task)
        self.assertEqual((request["name"], request["mode"], request["rules_file"]), ("core", "read", "AGENTS.md"))
        self.assertNotIn("repos", self.topic_data())  # The topic is the Bridge's to write, when the turn ends.

    def test_use_write_makes_the_topics_worktree_once_from_the_main_branch(self):
        code, out = self.run_main("--json", "use", "core", "--write")
        self.assertEqual(code, 0, out)
        made = json.loads(out)
        expect = self.data / "worktrees" / "T7-abcdef12" / "core"
        self.assertEqual((made["worktree"], made["branch"], made["created"]), (str(expect), "topic/T7-abcdef12", True))
        self.assertEqual(made["base_oid"], run_git(self.repo, "rev-parse", "main").strip())
        self.assertEqual((expect / "app.py").read_text(), "print('old')\n")
        self.assertIn("只在 worktree 里改", made["rules"]["text"])
        code, again = self.run_main("use", "core", "--write", "--json")
        self.assertEqual((code, json.loads(again)["created"], json.loads(again)["worktree"]), (0, False, str(expect)))
        self.assertEqual([r["mode"] for r in topic_repos.requests(self.task)], ["write", "write"])

    def test_a_frozen_or_readonly_repository_is_never_written(self):
        repomap.write(self.state, [repomap.Repo(name="core", path=str(self.repo), status="frozen")])
        code, out = self.run_main("use", "core", "--write")
        self.assertEqual(code, 3)
        self.assertIn("已冻结", out)
        self.assertFalse((self.data / "worktrees").exists())
        self.assertEqual(topic_repos.requests(self.task), [])
        self.assertEqual(self.run_main("use", "core")[0], 0)  # Reading it is fine.

    def test_an_inplace_repository_is_written_where_it_is(self):
        repomap.write(self.state, [repomap.Repo(name="core", path=str(self.repo), write_mode="inplace")])
        code, out = self.run_main("--json", "use", "core", "--write")
        made = json.loads(out)
        self.assertEqual((code, made["worktree"], made["branch"]), (0, str(self.repo), ""))
        self.assertFalse((self.data / "worktrees").exists())

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root writes through a read-only directory")
    def test_a_worktree_add_that_fails_takes_back_the_branch_it_made(self):
        folder = self.data / "worktrees" / "T7-abcdef12"
        folder.mkdir(parents=True)
        (folder / ".core.lock").write_text("")
        folder.chmod(0o555)  # git makes the branch, then cannot make the worktree's directory.
        self.addCleanup(folder.chmod, 0o755)
        code, out = self.run_main("--json", "use", "core", "--write")
        self.assertEqual(code, 0, out)
        made = json.loads(out)
        self.assertEqual(made["worktree"], "")
        self.assertIn("下一轮", made["note"])
        self.assertEqual(run_git(self.repo, "branch", "--list", "topic/*").strip(), "")
        self.assertTrue(topic_repos.requests(self.task)[0]["pending"])

    def test_an_unknown_name_says_what_the_map_has(self):
        code, out = self.run_main("use", "nope")
        self.assertEqual(code, 2)
        self.assertIn("core", out)

    def test_status_list_and_a_prune_plan_that_runs_nothing(self):
        self.run_main("use", "core", "--write")
        tree = self.data / "worktrees" / "T7-abcdef12" / "core"
        (tree / "new.py").write_text("x\n")
        code, out = self.run_main("status", "--json")
        (row,) = json.loads(out)
        self.assertEqual((code, row["mode"], row["worktree"], row["changes"]), (0, "write", str(tree), 1))
        code, out = self.run_main("list")
        self.assertIn("core\t仓库\t可用", out)
        (tree / "new.py").unlink()
        old = time.time() - 3 * 86400
        for path in (tree, tree / ".git"):
            os.utime(path, (old, old))
        code, out = self.run_main("prune-plan", "--json")
        (row,) = json.loads(out)
        self.assertTrue(row["prunable"], row)
        self.assertEqual(row["commands"][0], f"git -C {self.repo} worktree remove {tree}")
        self.assertTrue(tree.is_dir())  # Only listed.
        legacy = self.root / "legacy"
        legacy.mkdir()
        run_git(self.repo, "worktree", "add", str(legacy / "core-old"), "-b", "old")
        (legacy / "core-old" / "dirty.txt").write_text("x")
        rows = json.loads(self.run_main("prune-plan", "--legacy", str(legacy), "--json")[1])
        (left,) = [r for r in rows if r["legacy"]]
        self.assertEqual((left["prunable"], left["changes"]), (False, 1))


class PathsTest(Sandbox):
    """F1 (T930 5.1): 常用路径 is the map widened: a plain directory (``kind`` dir) and a device's path ``<别名>:/abs``, both
    written in place, a release before them reading the file without losing either."""

    def raw(self) -> dict:
        return json.loads((self.state / "repos.json").read_text())

    def test_kinds_and_device_entries_are_read_each_written_in_place(self):
        (self.state / "repos.json").write_text(json.dumps({"version": 1, "repos": [
            {"name": "core", "path": "/absolute/core"},
            {"name": "misc", "path": "/absolute/misc", "kind": "dir", "write_mode": "worktree"},
            {"name": "mac", "path": "macmini:/Users/me//proj/", "write_mode": "worktree", "device": "other"},
            {"name": "future", "path": "/absolute/f", "kind": "remote-git"}]}))
        found = {repo.name: repo for repo in repomap.read(self.state)}
        self.assertEqual((found["core"].kind, found["core"].device, found["core"].write_mode), ("git", "", "worktree"))
        self.assertEqual((found["misc"].kind, found["misc"].write_mode), ("dir", "inplace"))
        self.assertEqual((found["mac"].path, found["mac"].device, found["mac"].write_mode), ("macmini:/Users/me/proj", "macmini", "inplace"))
        self.assertEqual((found["future"].kind, found["future"].extra), ("git", {"kind": "remote-git"}))
        repomap.update(self.state, lambda repos: [repomap.replace(repo, note="n") for repo in repos])
        written = {item["name"]: item for item in self.raw()["repos"]}
        self.assertEqual(written["future"]["kind"], "remote-git")  # A newer release's kind written back as it was.
        self.assertEqual((written["misc"]["kind"], written["misc"]["write_mode"]), ("dir", "inplace"))
        self.assertEqual(repomap.device_path("macmini:~/x"), ("", ""))  # Only an absolute path on a device is an entry's.

    def test_a_release_before_device_entries_passes_them_over_and_writes_them_back_as_they_were(self):
        """The rollback (T930 5.1): the release before F1 read an entry only with a path starting with /, and wrote what it passed over
        back untouched (``_passed_over``). Its rule is kept here as it was; the new entries are written so that it holds."""
        def before_f1(item):  # core/repomap.py _repos / _passed_over of 33c0907c, the release F1 rolls back to.
            return isinstance(item, dict) and bool(str(item.get("name") or "").strip()) and str(item.get("path") or "").startswith("/")

        repomap.write(self.state, [repomap.Repo(name="core", path="/absolute/core"),
                                   repomap.Repo(name="misc", path="/absolute/misc", kind="dir", write_mode="inplace"),
                                   repomap.Repo(name="mac", path="macmini:/srv/proj", device="macmini", write_mode="inplace")])
        written = self.raw()["repos"]
        device = next(item for item in written if item["name"] == "mac")
        self.assertFalse(before_f1(device))  # Passed over by the old reader ...
        self.assertTrue(before_f1(next(item for item in written if item["name"] == "misc")))  # ... a 目录 read, written in place:
        self.assertEqual(next(item for item in written if item["name"] == "misc")["write_mode"], "inplace")  # never a worktree.
        with mock.patch.object(repomap, "_readable", before_f1):
            self.assertEqual([repo.name for repo in repomap.read(self.state)], ["core", "misc"])
            repomap.update(self.state, lambda repos: [repomap.replace(repo, note="old release") for repo in repos])
        self.assertIn(device, self.raw()["repos"])  # ... and written back exactly as it was.
        self.assertEqual([repo.name for repo in repomap.read(self.state)], ["core", "misc", "mac"])

    def test_repos_md_has_the_device_and_kind_columns_and_the_device_table(self):
        devices_file = self.data / "devices.json"
        devices_file.write_text(json.dumps({"schema": 1, "devices": {
            "macmini": {"title": "Mac mini", "ssh": {"host": "mac"}, "access": "write", "note": "构建 iOS"},
            "pi": {"title": "树莓派", "access": "read"}}}))
        repomap.write(self.state, [repomap.Repo(name="core", path="/absolute/core"),
                                   repomap.Repo(name="misc", path="/absolute/misc", kind="dir", write_mode="inplace", rules=("README.md",)),
                                   repomap.Repo(name="mac", path="macmini:/srv/proj", device="macmini", write_mode="inplace")])
        text = repomap.render_md(repomap.read(self.state), home="/absolute/home")
        self.assertIn("# 常用路径", text)
        self.assertIn("| 名字 | 路径 | 设备 | 类型 | 用途 | 状态 | 怎么改 | 规范 |", text)
        self.assertIn("| misc | `/absolute/misc` | 本机 | 目录 | — | 可用 | 原地改 | README.md |", text)
        self.assertIn("| mac | `/srv/proj` | macmini | 仓库 | — | 可用 | 在设备上 | AGENTS.md |", text)
        self.assertNotIn("常用设备", text)  # Devices off: no table.
        with mock.patch.dict(os.environ, {"COVEY_DEVICES": "1"}):
            rendered = repomap.render(self.state, self.home).read_text()
        self.assertIn("## 常用设备", rendered)
        self.assertIn("| macmini | Mac mini | 构建 iOS | 可写 |", rendered)
        self.assertIn("| pi | 树莓派 | — | 只能看状况，不能执行 |", rendered)


class PathsCommandTest(CommandTest):
    """``covey repo use`` of a 目录 (no worktree; ``--write`` is in place, so a Codex turn's writable roots take it) and of a device's
    path (nothing here: the rules head through the device's ``get``, ``--write`` only recorded, with its device)."""

    def setUp(self):
        super().setUp()
        self.misc = self.home / "misc"
        self.misc.mkdir()
        (self.misc / "README.md").write_text("# 杂活\n脚本放 sessions/。\n", encoding="utf-8")
        repomap.write(self.state, [repomap.Repo(name="core", path=str(self.repo), note="核心"),
                                   repomap.Repo(name="misc", path=str(self.misc), kind="dir", write_mode="inplace", rules=("README.md",)),
                                   repomap.Repo(name="mac", path="macmini:/srv/proj", device="macmini", write_mode="inplace"),
                                   repomap.Repo(name="ro", path="testbox:/srv/ro", device="testbox", write_mode="inplace")])
        (self.data / "devices.json").write_text(json.dumps({"schema": 1, "devices": {
            "macmini": {"title": "Mac mini", "ssh": {"host": "mac"}, "access": "write"},
            "testbox": {"ssh": {"host": "tb"}, "access": "read"}}}))

    def test_a_directory_is_used_in_place_with_its_readme_as_rules(self):
        code, out = self.run_main("--json", "use", "misc", "--write")
        self.assertEqual(code, 0, out)
        made = json.loads(out)
        self.assertEqual((made["worktree"], made["branch"], made["kind"], made["base_oid"]), (str(self.misc), "", "dir", ""))
        self.assertIn("脚本放 sessions/", made["rules"]["text"])
        self.assertFalse((self.data / "worktrees").exists())
        (request,) = topic_repos.requests(self.task)
        self.assertEqual((request["mode"], request["worktree"]), ("write", str(self.misc)))
        code, out = self.run_main("use", "misc")
        self.assertIn("目录 misc（读）", out)
        self.assertIn(f"\n目录：{self.misc}\n", out)
        self.assertIn("这个目录原地改", self.run_main("use", "misc", "--write")[1])

    def test_a_devices_path_is_only_recorded_and_its_rules_head_read_on_the_device(self):
        with mock.patch.dict(os.environ, {"COVEY_DEVICES": "0"}):
            code, out = self.run_main("use", "mac")
        self.assertEqual(code, 0, out)
        self.assertIn("设备上的路径：/srv/proj", out)
        self.assertIn("多设备没开", out)  # Devices off: no head, said so.
        with mock.patch.dict(os.environ, {"COVEY_DEVICES": "1"}), \
                mock.patch.object(repomap.device_list, "read_head", return_value=("AGENTS.md", "# 远端规范\n", False, "")) as head:
            code, out = self.run_main("--json", "use", "mac", "--write")
        self.assertEqual(code, 0, out)
        made = json.loads(out)
        self.assertEqual((made["device"], made["worktree"], made["rules"]["text"]), ("macmini", "", "# 远端规范\n"))
        self.assertEqual(head.call_args.args[1:3], ("macmini", "/srv/proj"))
        requests = topic_repos.requests(self.task)
        self.assertEqual([(r["name"], r["mode"], r["device"], r["path"]) for r in requests],
                         [("mac", "read", "macmini", "macmini:/srv/proj"), ("mac", "write", "macmini", "macmini:/srv/proj")])
        self.assertFalse((self.data / "worktrees").exists())
        code, out = self.run_main("status")
        self.assertIn("- mac（写）设备 macmini:/srv/proj；设备上的改动这里查不了", out)

    def test_a_read_only_devices_path_is_not_written(self):
        with mock.patch.dict(os.environ, {"COVEY_DEVICES": "1"}):
            code, out = self.run_main("use", "ro", "--write")
        self.assertEqual(code, 3)
        self.assertIn("设备 testbox 是只读的", out)
        self.assertEqual(topic_repos.requests(self.task), [])

    def test_the_bridge_folds_a_devices_request_into_the_topic_with_its_device_and_nothing_reads_it_as_a_path_here(self):
        self.run_main("use", "mac", "--write")
        job = SimpleNamespace(topic_id=TOPIC, job_id=3, message_id="om_1", tool_trace=None)
        repos_turn.settle(self.ctx(), job, self.task)
        entries = self.topic_data()["repos"]
        self.assertIn({"name": "mac", "path": "macmini:/srv/proj", "device": "macmini", "mode": "write", "source": "cli",
                       "first_at": topic_repos.requests(self.task)[0]["at"]}, entries)
        self.assertEqual([repo.name for repo in topic_repos.of_topic(self.topic_data())], [])  # No local path anywhere.
        self.assertEqual(topic_repos.writable_roots(self.topic_data()), [])
        self.assertGreater(next(r for r in repomap.read(self.state) if r.name == "mac").last_used, 0)


class TouchedTest(Sandbox):
    def test_a_turns_steps_say_which_repositories_were_read_written_and_whose_rules_were_read(self):
        core = make_repo(self.home / "core")
        lib = make_repo(self.home / "lib")
        other = make_repo(self.home / "other")
        tree = self.data / "worktrees" / "T7-abcdef12" / "core"
        run_git(core, "worktree", "add", str(tree), "-b", "topic/T7-abcdef12")
        make_repo(self.data / "inside")  # Under the data root: never taken in.
        repos = [repomap.Repo(name="core", path=str(core)), repomap.Repo(name="lib", path=str(lib))]
        trace = trace_of(("读取文件", str(core / "AGENTS.md")), ("修改文件", f"{tree / 'app.py'}, {tree / 'b.py'}"),
                         ("执行命令", f"提交 · cd {lib} && git commit -am x"), ("执行命令", "cat other/README"),
                         ("执行命令", f"ls {self.data / 'inside'}"), ("搜索文件", "core"))
        found = {(r.name, r.worktree): r for r in topic_repos.touched(trace, repos, workdir=self.home, home=self.home,
                                                                       skip=(self.data,), now=5.0)}
        self.assertEqual(sorted(found), [("core", ""), ("core", str(tree)), ("lib", ""), ("other", "")])
        self.assertEqual((found[("core", "")].mode, found[("core", "")].rules_read_at), ("read", 5.0))
        self.assertEqual((found[("core", str(tree))].mode, found[("core", str(tree))].path), ("write", str(core)))
        self.assertEqual(found[("lib", "")].mode, "write")
        self.assertEqual((found[("other", "")].path, found[("other", "")].source), (str(other), "touched"))

    def test_a_repository_under_the_homes_runs_or_sessions_root_is_never_taken_in(self):
        """T923 §7: the map took in a topic's fixtures and drafts (``repo``, ``work``, ``demo`` under misc-tasks/runs). One
        under the runs or sessions root is neither read nor written into the map; a listed one there still counts."""
        draft = make_repo(self.home / "tasks" / "runs" / "20261128-T7-x" / "repo")
        fixture = make_repo(self.home / "tasks" / "sessions" / "20261128-T7-x" / "demo")
        listed = make_repo(self.home / "tasks" / "runs" / "kept")
        repos = [repomap.Repo(name="kept", path=str(listed))]
        trace = trace_of(("修改文件", str(draft / "app.py")), ("读取文件", str(fixture / "AGENTS.md")),
                         ("读取文件", str(listed / "app.py")))
        found = topic_repos.touched(trace, repos, workdir=self.home, home=self.home,
                                    skip=topic_repos.skip_roots(self.state, self.home), now=5.0)
        self.assertEqual([(r.name, r.mode) for r in found], [("kept", "read")])

    def test_a_quoted_comparison_is_no_write_and_a_linked_repository_is_found_by_its_real_path(self):
        core = make_repo(self.home / "core")
        (self.root / "link").symlink_to(core)
        repos = [repomap.Repo(name="core", path=str(self.root / "link"))]
        tree = self.data / "worktrees" / "T7-abcdef12" / "core"
        run_git(core, "worktree", "add", str(tree), "-b", "topic/T7-abcdef12")
        trace = trace_of(("执行命令", f"cd {core} && python -c \"if 2 > 1: print(1)\" && awk '$1 > 5' app.py"),
                         ("修改文件", str(tree / "app.py")))
        found = {(r.name, r.worktree): r.mode for r in topic_repos.touched(trace, repos, workdir=self.home, home=self.home)}
        self.assertEqual(found, {("core", ""): "read", ("core", str(tree)): "write"})

    def test_a_codex_turn_may_write_the_run_directory_the_topics_worktrees_and_its_repositories(self):
        core, lib = make_repo(self.home / "core"), make_repo(self.home / "lib")
        data = {"repos": [{"name": "core", "path": str(core), "mode": "write", "worktree": "/absolute/wt/core"},
                          {"name": "lib", "path": str(lib), "mode": "write", "worktree": str(lib)},
                          {"name": "ro", "path": "/absolute/ro", "mode": "read"},
                          {"name": "old", "path": "/absolute/old", "mode": "write"}]}
        folder = self.data / "worktrees" / "T7-abcdef12"
        roots = topic_repos.writable_roots(data, task_dir="/absolute/runs/om_1", worktrees=folder, frozen=["/absolute/old"])
        self.assertEqual(roots, ["/absolute/runs/om_1", str(folder), str(core / ".git"), "/absolute/wt/core",
                                 str(lib / ".git"), str(lib)])
        self.assertTrue(folder.is_dir())  # Made before the turn: a worktree made in it is writable from the first turn.
        pending = {"repos": [{"name": "core", "path": str(core), "mode": "write"}]}  # Its worktree not made yet.
        self.assertEqual(topic_repos.writable_roots(pending), [str(core / ".git")])  # Never its main checkout.
        self.assertEqual(topic_repos.writable_roots(pending, inplace=[str(core)]), [str(core / ".git"), str(core)])

    def test_repo_detection_requires_git_head_and_supports_worktree_and_submodule(self):
        # Empty .git dir on home must not match home or plain files under it, and must not block real child repos.
        (self.home / ".git").mkdir()
        plain = self.home / "notes"
        plain.mkdir()
        self.assertEqual(topic_repos.repo_of(self.home), "")
        self.assertEqual(topic_repos.repo_of(plain), "")
        self.assertEqual(topic_repos.checkout_of(plain), ("", False))
        valid = make_repo(self.home / "valid")
        self.assertEqual(topic_repos.repo_of(valid / "app.py"), str((valid / ".git").resolve()))
        self.assertEqual(topic_repos.checkout_of(valid / "app.py"), (str(valid), False))
        # Real linked worktree (.git file pointing to <main>/.git/worktrees/<name>).
        tree = self.data / "worktrees" / "T7-wt" / "valid"
        run_git(valid, "worktree", "add", str(tree), "-b", "topic/wt-check")
        self.assertEqual(topic_repos.repo_of(tree / "app.py"), str((valid / ".git").resolve()))
        self.assertEqual(topic_repos.checkout_of(tree / "app.py"), (str(tree), True))
        # Submodule (.git file with relative gitdir pointing to a valid gitdir with HEAD).
        mod_git = valid / ".git" / "modules" / "sub"
        mod_git.mkdir(parents=True)
        (mod_git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        sub = valid / "sub"
        sub.mkdir()
        (sub / ".git").write_text("gitdir: ../.git/modules/sub\n", encoding="utf-8")
        self.assertEqual(topic_repos.repo_of(sub), str(mod_git.resolve()))
        self.assertEqual(topic_repos.checkout_of(sub), (str(sub), True))
        # Broken or dangling .git file stops upward search instead of misattributing to an outer repository.
        broken = self.home / "broken-wt"
        broken.mkdir()
        (broken / ".git").write_text("gitdir: /nonexistent/path/worktrees/x\n", encoding="utf-8")
        self.assertEqual(topic_repos.repo_of(broken), "")
        self.assertEqual(topic_repos.checkout_of(broken), ("", False))
        shadow = valid / "dangling-sub"
        shadow.mkdir()
        (shadow / ".git").write_text("gitdir: /nonexistent/path/worktrees/y\n", encoding="utf-8")
        self.assertEqual(topic_repos.repo_of(shadow), "")
        self.assertEqual(topic_repos.checkout_of(shadow), ("", False))
        garbage = valid / "garbage-sub"
        garbage.mkdir()
        (garbage / ".git").write_text("garbage\n", encoding="utf-8")
        self.assertEqual(topic_repos.repo_of(garbage), "")
        self.assertEqual(topic_repos.checkout_of(garbage), ("", False))
        # Touched ignores files in a home with an empty .git directory and still detects valid child repos.
        trace = trace_of(("读取文件", str(plain / "a.txt")), ("读取文件", str(valid / "app.py")))
        found = topic_repos.touched(trace, [], workdir=self.home, home=self.home, skip=(self.data,), now=5.0)
        self.assertEqual([r.name for r in found], ["valid"])


class ReposTurnTest(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.home / "core")
        repomap.write(self.state, [repomap.Repo(name="core", path=str(self.repo))])
        self.job = SimpleNamespace(topic_id=TOPIC, job_id=3, message_id="om_3", tool_trace=None)

    def test_a_declared_repositorys_rules_are_inlined_until_a_turn_has_seen_them(self):
        self.topic(home_start=True, repos=[{"name": "core", "path": str(self.repo), "mode": "write", "source": "declared"}])
        block = repos_turn.tail(self.ctx(), self.job)
        self.assertIn("本话题用到的仓库：\n- core（写，worktree 还没建：先 covey repo use core --write", block)
        self.assertIn("规范 AGENTS.md 未读", block)
        self.assertIn("core 的规范（AGENTS.md 开头；这个仓库是派活时点名的，先照它做）：\n<<<\n# 规范", block)
        repos_turn.settle(self.ctx(), self.job, None)
        block = repos_turn.tail(self.ctx(), self.job)
        self.assertIn("规范 AGENTS.md ✓已读", block)
        self.assertNotIn("<<<", block)

    def test_a_repository_named_only_to_read_is_a_line_with_its_path_not_its_rules_head(self):
        """A read-only look carried the first 4 KB of each named repository's rules (how to commit, merge, deploy there):
        four of them in one review turn. To read, the list's line with its path and its rules file is enough."""
        self.topic(home_start=True, repos=[{"name": "core", "path": str(self.repo), "mode": "read", "source": "declared"}])
        block = repos_turn.tail(self.ctx(), self.job)
        self.assertIn(f"- core（读，{self.repo}；规范 AGENTS.md 未读，动它之前先读）", block)
        self.assertNotIn("<<<", block)
        self.assertNotIn("的规范（AGENTS.md 开头", block)

    def test_a_write_without_the_rules_inlines_them_next_turn_and_a_main_checkout_write_is_said(self):
        self.topic(home_start=True)
        self.job.tool_trace = trace_of(("修改文件", str(self.repo / "app.py")))
        repos_turn.settle(self.ctx(), self.job, None)
        (entry,) = self.topic_data()["repos"]
        self.assertEqual((entry["mode"], entry["source"], entry["rules_miss"], entry[repos_turn.CHECKOUT_WRITES]),
                         ("write", "touched", 1, 1))
        block = repos_turn.tail(self.ctx(), self.job)
        self.assertIn("上一轮改到了 core 的原仓库目录", block)
        self.assertIn("上一轮改了它却没读它的规范", block)
        self.assertIn("- core（写，worktree 还没建：先 covey repo use core --write", block)
        self.job.tool_trace = trace_of(("读取文件", str(self.repo / "AGENTS.md")))
        repos_turn.settle(self.ctx(), self.job, None)
        block = repos_turn.tail(self.ctx(), self.job)
        self.assertNotIn("原仓库目录", block)
        self.assertNotIn("<<<", block)
        self.assertEqual(repomap.read(self.state)[0].last_used > 0, True)

    def test_the_map_is_noted_later_and_a_turn_that_changes_nothing_takes_no_lock(self):
        """T870 Wave 3.5 (Fable P1-12): the end of every turn read topic.json under LOCK and took the map's file lock before
        its answer went out. A turn that changes nothing of the topic's repos takes no lock; the map is noted after."""
        import threading
        from covey.core import topics as core_topics
        self.topic(home_start=True)
        self.job.tool_trace = trace_of(("读取文件", str(self.repo / "AGENTS.md")))
        note = repos_turn.settle(self.ctx(), self.job, None, later=True)
        self.assertTrue(callable(note))
        self.assertEqual(repomap.read(self.state)[0].last_used, 0.0)  # Not yet: after the answer.
        note()
        self.assertGreater(repomap.read(self.state)[0].last_used, 0)
        held, done = threading.Event(), threading.Event()

        def hold():
            with core_topics.LOCK:
                held.set()
                done.wait(5)
        other = threading.Thread(target=hold)
        other.start()
        self.addCleanup(other.join)
        held.wait(5)
        try:
            started = time.monotonic()
            core_topics.update_repos(self.state, TOPIC, lambda entries: entries)  # Nothing changes: no LOCK.
            self.assertLess(time.monotonic() - started, 1.0)
        finally:
            done.set()

    def test_a_repository_its_steps_only_read_is_kept_but_never_shown(self):
        """T923 §7 (T922, T923 had a data repository listed as read for a file they looked at): a listed repository a turn's steps only
        read stays in topic.json, but the repository block does not list it; once written, it does. An unlisted one only
        read is not taken into the map."""
        other = make_repo(self.home / "other")
        self.topic(home_start=True)
        self.job.tool_trace = trace_of(("读取文件", str(self.repo / "app.py")), ("读取文件", str(other / "app.py")))
        repos_turn.settle(self.ctx(), self.job, None)
        self.assertEqual([(e["name"], e["mode"], e["source"]) for e in self.topic_data()["repos"]],
                         [("core", "read", "touched"), ("other", "read", "touched")])
        self.assertEqual(repos_turn.tail(self.ctx(), self.job), "")
        self.assertEqual([repo.name for repo in repomap.read(self.state)], ["core"])
        self.job.tool_trace = trace_of(("修改文件", str(other / "app.py")))
        repos_turn.settle(self.ctx(), self.job, None)
        block = repos_turn.tail(self.ctx(), self.job)
        self.assertIn("- other（写", block)
        self.assertNotIn("- core", block)
        self.assertEqual([repo.name for repo in repomap.read(self.state)], ["core"])  # Written: the ledger's, not the map's (T994).

    def test_an_external_topics_relative_paths_are_where_its_harness_started(self):
        """VERIFY-P1 第 5 节 3: Antigravity starts a topic that keeps off this machine's files in its outputs directory
        (``external_cwd``), so a relative path of its steps is that directory's, not the home's."""
        self.topic(home_start=True, origin={"local": False}, started_at=time.mktime((2026, 11, 28, 3, 0, 0, 0, 0, -1)),
                   slug="paper")
        home.write(self.state, home.HomeConfig())
        self.job.tool_trace = trace_of(("执行命令", "cat core/app.py"))
        self.job.harness_capabilities = SimpleNamespace(external_cwd=True)
        self.assertTrue(repos_turn.start_of(self.ctx(), self.job, self.topic_data()).startswith(
            str(self.home / "tasks" / "runs") + os.sep))
        repos_turn.settle(self.ctx(), self.job, None)
        self.assertNotIn("repos", self.topic_data())
        self.job.harness_capabilities = SimpleNamespace(external_cwd=False)  # Claude Code, Codex: the workdir, as before.
        self.assertEqual(repos_turn.start_of(self.ctx(), self.job, self.topic_data()), str(self.home))
        repos_turn.settle(self.ctx(), self.job, None)
        self.assertEqual([e["name"] for e in self.topic_data()["repos"]], ["core"])

    def test_an_old_topics_repository_written_without_its_rules_is_counted_once(self):
        """T870 Wave 3.5 review: update_repos may call ``change`` twice (read without LOCK, then under it); the old topic's
        own repository was the same dict both times, its rules_miss counted twice."""
        self.topic(workdir=str(self.repo))  # From before the home: no repos yet, its workdir the repository.
        self.job.tool_trace = trace_of(("修改文件", str(self.repo / "app.py")))
        repos_turn.settle(self.ctx(workdir=self.repo), self.job, None)
        (entry,) = self.topic_data()["repos"]
        self.assertEqual((entry["name"], entry["mode"], entry.get("rules_miss", 0)), ("core", "write", 0))

    def test_a_head_cut_short_is_never_read_and_a_write_without_the_rules_brings_it_again(self):
        """T900 W0-4: rules inlined only in part (their first RULES_INLINE_BYTES of 89 KB) counted as read: the row said
        ✓已读 and a turn that then wrote the repository without reading them got no rules_miss."""
        (self.repo / "AGENTS.md").write_text("# 规范\n" + "".join(f"第 {i} 条：只在 worktree 里改。\n" for i in range(400)))
        self.topic(home_start=True, repos=[{"name": "core", "path": str(self.repo), "mode": "write", "source": "declared"}])
        block = repos_turn.tail(self.ctx(), self.job)
        self.assertIn("core 的规范（AGENTS.md 开头，后面还有，动手前读全文；这个仓库是派活时点名的，先照它做）", block)
        repos_turn.settle(self.ctx(), self.job, None)
        (entry,) = self.topic_data()["repos"]
        self.assertNotIn("rules_read_at", entry)
        self.assertGreater(entry["rules_inlined_at"], 0)
        block = repos_turn.tail(self.ctx(), self.job)
        self.assertIn("规范 AGENTS.md 未读，动它之前先读", block)
        self.assertNotIn("<<<", block)  # Shown once: not the same 4 KB every turn.
        self.job.tool_trace = trace_of(("修改文件", str(self.repo / "app.py")))  # Written without reading them.
        repos_turn.settle(self.ctx(), self.job, None)
        (entry,) = self.topic_data()["repos"]
        self.assertEqual((entry["rules_miss"], "rules_inlined_at" in entry), (1, False))
        block = repos_turn.tail(self.ctx(), self.job)
        self.assertIn("上一轮改了它却没读它的规范", block)
        self.assertIn("<<<\n# 规范", block)
        self.job.tool_trace = trace_of(("读取文件", str(self.repo / "AGENTS.md")))
        repos_turn.settle(self.ctx(), self.job, None)
        block = repos_turn.tail(self.ctx(), self.job)
        self.assertIn("规范 AGENTS.md ✓已读", block)
        self.assertNotIn("<<<", block)

    def test_covey_repo_use_printing_a_head_cut_short_is_no_reading(self):
        """T900 W0-4: ``covey repo use`` prints at most 4 KB of the rules; a request saying so (``rules_cut``) leaves them
        unread. One of an older release (no ``rules_cut``) counts as read, as before."""
        self.topic(home_start=True)
        task = self.state / "runs" / "om_3"
        topic_repos.add_request(task, {"at": 9.0, "name": "core", "path": str(self.repo), "mode": "read",
                                       "rules_file": "AGENTS.md", "rules_cut": True})
        repos_turn.settle(self.ctx(), self.job, task)
        (entry,) = self.topic_data()["repos"]
        self.assertEqual((entry.get("rules_read_at"), entry["rules_inlined_at"]), (None, 9.0))
        self.assertIn("规范 AGENTS.md 未读", repos_turn.tail(self.ctx(), self.job))
        self.job.tool_trace = trace_of(("修改文件", str(self.repo / "app.py")))
        repos_turn.settle(self.ctx(), self.job, None)
        self.assertIn("上一轮改了它却没读它的规范", repos_turn.tail(self.ctx(), self.job))

    def test_the_tasks_requests_are_folded_in_with_their_worktree_and_base(self):
        self.topic(home_start=True)
        task = self.state / "runs" / "om_3"
        topic_repos.add_request(task, {"at": 9.0, "name": "core", "path": str(self.repo), "mode": "write",
                                       "worktree": "/absolute/wt/core", "branch": "topic/T7-abcdef12", "base": "origin/main@1234",
                                       "base_oid": "1" * 40, "rules_file": "AGENTS.md"})
        repos_turn.settle(self.ctx(), self.job, task)
        (entry,) = self.topic_data()["repos"]
        self.assertEqual({k: entry[k] for k in ("mode", "worktree", "branch", "base_oid", "source", "rules_read_at")},
                         {"mode": "write", "worktree": "/absolute/wt/core", "branch": "topic/T7-abcdef12",
                          "base_oid": "1" * 40, "source": "cli", "rules_read_at": 9.0})
        self.assertIn("- core（写，worktree /absolute/wt/core，分支 topic/T7-abcdef12；规范 AGENTS.md", repos_turn.tail(self.ctx(), self.job))
        self.assertEqual(repos_turn.write_dirs(self.ctx(), self.job), [("core", "/absolute/wt/core")])

    def test_another_topics_worktree_is_never_taken_for_this_topics(self):
        self.topic(home_start=True)
        theirs = self.data / "worktrees" / "T12-ffffffff" / "core"
        run_git(self.repo, "worktree", "add", str(theirs), "-b", "topic/T12-ffffffff")
        self.job.tool_trace = trace_of(("读取文件", str(theirs / "app.py")))
        repos_turn.settle(self.ctx(), self.job, None)
        (entry,) = self.topic_data()["repos"]
        self.assertNotIn("worktree", entry)
        self.assertEqual(repos_turn.write_dirs(self.ctx(), self.job), [])

    def test_a_topic_from_before_the_home_gets_its_workdirs_repository_and_no_block(self):
        self.topic(workdir=str(self.repo))
        repos_turn.settle(self.ctx(workdir=self.repo), self.job, None)
        (entry,) = self.topic_data()["repos"]
        self.assertEqual((entry["name"], entry["mode"], bool(entry["rules_read_at"])), ("core", "read", True))
        self.assertEqual(repos_turn.tail(self.ctx(workdir=self.repo), self.job), "")
        self.job.tool_trace = trace_of(("修改文件", str(self.repo / "app.py")))
        repos_turn.settle(self.ctx(workdir=self.repo), self.job, None)
        self.assertNotIn(repos_turn.CHECKOUT_WRITES, self.topic_data()["repos"][0])  # Its own checkout: its way of working.

    def test_the_bridge_tool_lists_the_map_and_what_the_topic_uses(self):
        self.topic(home_start=True, repos=[{"name": "core", "path": str(self.repo), "mode": "write", "worktree": "/absolute/wt"},
                                            {"name": "x", "path": "/absolute/x", "mode": "read"}])
        found = repos_turn.repos_list(self.ctx())
        self.assertEqual(found["home"], str(self.home))
        self.assertEqual(found["repos"][0]["used"], "write")
        self.assertEqual(found["unmapped"], [{"name": "x", "path": "/absolute/x", "used": "read", "worktree": ""}])


class ReadWorktreeTest(Sandbox):
    """T900 W0-5: ``covey repo use`` without ``--write`` read the repository's main checkout, 87 commits behind; it reads a
    detached worktree of the latest main branch now, says which commit and when, and its rules come from it."""

    def setUp(self):
        super().setUp()
        self.upstream = make_repo(self.root / "upstream", rules="# 规范\n旧规范。\n")
        run_git(self.root, "clone", "-q", str(self.upstream), str(self.home / "core"))
        self.repo = self.home / "core"
        (self.upstream / "AGENTS.md").write_text("# 规范\n新规范：只读最新主干。\n", encoding="utf-8")
        commit_all(self.upstream, "rules")  # The upstream moves on: the main checkout is behind.
        self.latest = run_git(self.upstream, "rev-parse", "main").strip()
        repomap.write(self.state, [repomap.Repo(name="core", path=str(self.repo))])
        self.topic(home_start=True)
        self.task = self.state / "runs" / "om_1"
        self.task.mkdir(parents=True)
        os.environ.update(COVEY_STATE=str(self.state), COVEY_HOME=str(self.home), COVEY_TOPIC=TOPIC,
                          **{TASK_DIR_ENV: str(self.task)})
        self.job = SimpleNamespace(topic_id=TOPIC, job_id=3, message_id="om_1", tool_trace=None)

    def use(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = repomap.main(["use", "core", *argv])
        return code, out.getvalue()

    def test_reading_is_in_the_latest_main_branch_with_its_commit_and_time_and_its_rules(self):
        self.assertNotEqual(run_git(self.repo, "rev-parse", "HEAD").strip(), self.latest)
        code, out = self.use("--json")
        made = json.loads(out)
        tree = self.data / "worktrees" / "_read" / "core" / self.latest[:12]
        self.assertEqual((code, made["worktree"], made["base_oid"], made["base"]),
                         (0, str(tree), self.latest, f"origin/main@{self.latest[:8]}"))
        self.assertEqual(run_git(tree, "rev-parse", "HEAD").strip(), self.latest)
        self.assertEqual(run_git(self.repo, "rev-parse", "origin/main").strip(), self.latest)  # Fetched.
        self.assertIn("新规范", made["rules"]["text"])  # The rules of the latest main branch, not the checkout's.
        self.assertEqual((made["note"], made["stale"]), ("", 0))
        code, text = self.use()
        at = repomap.when(made["base_at"])
        self.assertTrue(at)
        self.assertIn(f"在这里读：{tree}（最新主干的只读 worktree，origin/main 的提交 {self.latest[:8]}，提交于 {at}", text)
        self.assertNotIn("可能落后", text)
        self.assertEqual(json.loads(self.use("--json")[1])["created"], False)  # The same commit: used again.
        repos_turn.settle(self.ctx(), self.job, self.task)
        (entry,) = self.topic_data()["repos"]
        self.assertEqual((entry["mode"], entry["worktree"], entry["base_oid"]), ("read", str(tree), self.latest))
        block = repos_turn.tail(self.ctx(), self.job)
        self.assertIn(f"- core（读，最新主干的只读 worktree {tree}，origin/main 的提交 {self.latest[:8]}，提交于 {at}；规范 AGENTS.md", block)
        self.assertEqual(repos_turn._rules(topic_repos.of_topic(self.topic_data())[0], {}, 4096)[1],
                         "# 规范\n新规范：只读最新主干。\n")
        # Writing it later is in the topic's own worktree, never the shared read one.
        made = json.loads(self.use("--write", "--json")[1])
        self.assertEqual(made["worktree"], str(self.data / "worktrees" / "T7-abcdef12" / "core"))
        repos_turn.settle(self.ctx(), self.job, self.task)
        self.use("--json")  # A read after it keeps the topic's own worktree.
        repos_turn.settle(self.ctx(), self.job, self.task)
        (entry,) = self.topic_data()["repos"]
        self.assertEqual((entry["mode"], entry["worktree"]), ("write", made["worktree"]))
        self.assertNotIn("base_at", entry)

    def test_what_an_add_cut_short_left_is_made_again(self):
        left = self.data / "worktrees" / "_read" / "core" / self.latest[:12]
        left.mkdir(parents=True)
        (left / "app.py").write_text("half\n")  # No .git: no worktree.
        made = json.loads(self.use("--json")[1])
        self.assertEqual((made["worktree"], made["created"], made["note"]), (str(left), True, ""))
        self.assertEqual((left / "app.py").read_text(), "print('old')\n")

    def test_a_fetch_that_fails_says_it_may_be_behind(self):
        run_git(self.repo, "fetch", "-q", "origin")
        run_git(self.repo, "remote", "set-url", "origin", str(self.root / "gone.git"))
        (self.upstream / "app.py").write_text("print('newer')\n")
        commit_all(self.upstream, "newer")  # Not fetched: the remote branch as last fetched is a commit behind.
        code, out = self.use("--json")
        made = json.loads(out)
        self.assertEqual((code, made["base_oid"], made["stale"]), (0, self.latest, 1))
        self.assertIn("git fetch 没成功", made["note"])
        self.assertIn("可能落后，未能确认是最新主干", made["note"])
        self.assertNotIn(str(self.root / "gone.git"), made["note"])  # The exit status only, not git's words.
        repos_turn.settle(self.ctx(), self.job, self.task)
        self.assertIn("当时 fetch 没成功，可能落后", repos_turn.tail(self.ctx(), self.job))

    def test_without_a_read_worktree_it_reads_the_checkout_and_says_so(self):
        with mock.patch.object(repomap, "read_worktree", side_effect=repomap.RepoError("建不了", later=True)):
            code, out = self.use("--json")
        made = json.loads(out)
        self.assertEqual((code, made["worktree"], made["stale"]), (0, "", 1))
        self.assertIn("读的是仓库目录本身，可能落后，未能确认是最新主干", made["note"])
        self.assertIn("旧规范", made["rules"]["text"])
        self.assertFalse(topic_repos.requests(self.task)[0]["pending"])  # A read is never pending a write.
        # A repository without a remote has no main branch to be behind of: read where it is, as before.
        run_git(self.repo, "remote", "remove", "origin")
        made = json.loads(self.use("--json")[1])
        self.assertEqual((made["worktree"], made["note"]), ("", ""))

    def test_read_worktrees_no_turn_used_for_a_day_are_removed_and_a_turn_keeps_its_own(self):
        first = json.loads(self.use("--json")[1])["worktree"]
        repos_turn.settle(self.ctx(), self.job, self.task)
        old = time.time() - repomap.READ_IDLE - 60
        marker = Path(first + repomap.READ_USED)
        os.utime(marker, (old, old))
        note = repos_turn.settle(self.ctx(), self.job, None, later=True)  # A turn of the topic reading it keeps it.
        note()
        self.assertGreater(marker.stat().st_mtime, old + 60)
        os.utime(marker, (old, old))
        (self.upstream / "app.py").write_text("print('next')\n")
        commit_all(self.upstream, "next")
        second = json.loads(self.use("--json")[1])["worktree"]
        self.assertNotEqual(second, first)
        self.assertFalse(Path(first).exists())  # Clean and idle a day: removed with the commit's marker.
        self.assertFalse(marker.exists())
        self.assertNotIn(first, run_git(self.repo, "worktree", "list"))
        self.assertIn("之前的只读 worktree 已清理", repos_turn.tail(self.ctx(), self.job))
        # One with changes stays, however idle.
        (Path(second) / "scratch.txt").write_text("x")
        os.utime(Path(second + repomap.READ_USED), (old, old))
        (self.upstream / "app.py").write_text("print('last')\n")
        commit_all(self.upstream, "last")
        self.use("--json")
        self.assertTrue(Path(second).is_dir())

    def test_a_write_into_the_read_worktree_is_no_topic_write_is_said_next_turn_and_is_not_read_again(self):
        """W1-C P1-9: a turn that wrote into the shared read worktree had its topic record it as "写，worktree …/_read/…",
        no word next turn, and every topic reading that commit read the changed file."""
        tree = Path(json.loads(self.use("--json")[1])["worktree"])
        repos_turn.settle(self.ctx(), self.job, self.task)
        (tree / "app.py").write_text("print('changed in the read tree')\n")
        wrote = SimpleNamespace(topic_id=TOPIC, job_id=4, message_id="om_2",
                                tool_trace=trace_of(("修改文件", str(tree / "app.py"))))
        repos_turn.settle(self.ctx(), wrote, None)
        (entry,) = self.topic_data()["repos"]
        self.assertEqual((entry["mode"], entry["worktree"]), ("read", str(tree)))  # Not the topic's write …
        self.assertEqual(entry[repos_turn.READ_WRITES], [str(tree)])
        self.assertNotIn("rules_miss", entry)
        block = repos_turn.tail(self.ctx(), self.job)  # … and its next turn is told.
        self.assertIn(f"core 的只读 worktree {tree} 现在有 1 处没提交的改动", block)
        self.assertIn("covey repo use core --write", block)
        self.assertNotIn("（写，", block)
        self.assertEqual(repos_turn.write_dirs(self.ctx(), self.job), [])
        # Another topic reading that commit gets a clean one; the changed one stays as it is.
        made = json.loads(self.use("--json")[1])
        self.assertEqual((made["worktree"], made["created"]), (str(tree) + "-2", True))
        self.assertEqual(Path(made["worktree"], "app.py").read_text(), "print('old')\n")
        self.assertEqual((tree / "app.py").read_text(), "print('changed in the read tree')\n")
        # The topic's next turn keeps saying so while the change is there, and stops once it is taken out.
        repos_turn.settle(self.ctx(), self.job, None)
        self.assertNotIn(repos_turn.READ_WRITES, self.topic_data()["repos"][0])
        run_git(tree, "checkout", "--", "app.py")
        self.assertNotIn("只读 worktree", repos_turn.tail(self.ctx(), self.job).replace("最新主干的只读 worktree", ""))

    def test_an_entry_that_says_it_writes_in_a_read_worktree_reads_as_a_read(self):
        """W1-C P1-9 and P1-11: an entry a release before it (or one rolled back to) wrote as "write, worktree _read/…" is
        never a topic's writable worktree: not in a Codex turn's writable roots, not snapshotted for a diff."""
        tree = str(self.data / "worktrees" / "_read" / "core" / self.latest[:12])
        self.topic(home_start=True, repos=[{"name": "core", "path": str(self.repo), "mode": "write", "worktree": tree}])
        (entry,) = topic_repos.of_topic(self.topic_data())
        self.assertEqual((entry.mode, entry.worktree), ("read", tree))
        self.assertNotIn(tree, topic_repos.writable_roots(self.topic_data()))
        self.assertEqual(repos_turn.write_dirs(self.ctx(), self.job), [])

    def test_a_read_worktree_still_being_checked_out_is_never_handed_out(self):
        """W1-C P1-10: the lock-free path handed out a read worktree another topic was still checking out (only its .git,
        11.5 s on the live NAS); it waits for the lock now and gets the tree once its checkout is complete."""
        run_git(self.repo, "fetch", "-q", "origin")
        folder = self.data / "worktrees" / "_read" / "core"
        tree = folder / self.latest[:12]
        folder.mkdir(parents=True)
        lock = open(folder / ".lock", "a+")  # Another topic's checkout holds the repository's lock …
        self.addCleanup(lock.close)
        import fcntl
        import threading
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        run_git(self.repo, "worktree", "add", "--no-checkout", "--detach", str(tree), self.latest)  # … half done.
        got = {}
        reader = threading.Thread(target=lambda: got.update(made=repomap.read_worktree(repomap.read(self.state)[0])))
        reader.start()
        reader.join(1.0)
        self.assertTrue(reader.is_alive(), got)  # Not handed out while the checkout runs.
        run_git(tree, "reset", "-q", "--hard")  # The checkout completes …
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        reader.join(30)
        self.assertEqual((got["made"]["worktree"], got["made"]["created"]), (str(tree), False))
        self.assertEqual((tree / "app.py").read_text(), "print('old')\n")
        self.assertTrue(Path(str(tree) + repomap.READ_USED).exists())  # Marked complete under the lock.

    def test_a_complete_read_worktree_without_its_marker_is_marked_under_the_lock_and_used_again(self):
        """One made before the marker meant "complete" (or whose marker could not be written) is used as it is, not made
        again, once the lock says no checkout runs."""
        first = json.loads(self.use("--json")[1])["worktree"]
        Path(first + repomap.READ_USED).unlink()
        again = json.loads(self.use("--json")[1])
        self.assertEqual((again["worktree"], again["created"]), (first, False))
        self.assertTrue(Path(first + repomap.READ_USED).exists())



class HomeRulesTest(Sandbox):
    def test_the_standard_part_and_the_turns_rules_are_put_together_from_one_set_of_words(self):
        """A1 (DESIGN 6.7): every rule's words are core/home.py RULE_LINES'; the turn's home block is every topic's
        prompt cache prefix, so its words are frozen here: change them on purpose and update the digest."""
        for key, said in home.RULE_LINES.items():
            if "agents" in said and key != "home":
                self.assertIn(f"- {said['agents']}\n", home.RULES)
        self.assertIn(home.RULE_LINES["home"]["agents"], home.RULES)
        self.assertIn(f"- {home.RULE_LINES['repo_map']['turn']}", home_turn.RULES)
        for key in ("search", "read_guide", "repo_use", "repo_write"):
            self.assertNotIn(home.RULE_LINES[key]["turn"], home_turn.RULES)
        self.assertEqual(home_turn.EXTERNAL.splitlines(),
                         [home.RULE_LINES[key]["external"] for key in ("scope", "repo_use", "search")])
        import hashlib

        turn = "\x00".join((home_turn.RULES, home_turn.EXTERNAL, home_turn.OUTPUTS_LINE, home_turn.DEVICE_RULE,
                            home.RULE_LINES["home"]["turn"], home.RULE_LINES["map"]["turn"]))
        self.assertEqual(hashlib.sha256(turn.encode()).hexdigest()[:16], TURN_RULES_DIGEST)
        self.assertEqual(hashlib.sha256(home.RULES.encode()).hexdigest()[:16], STANDARD_PART_DIGEST)

    def test_the_standard_part_names_the_folders_the_deployments_home_json_puts_sessions_in(self):
        """T1035: a deployment that keeps its topics' sessions elsewhere (its home.json) gets the standard part with its
        folders; the defaults' words, and their digest, stay as they are."""
        config = home.HomeConfig(sessions_template="{home}/misc-tasks/sessions/{date}-{slug}-{topic8}")
        mine = home.standard_part(config)
        self.assertIs(home.standard_part(), home.RULES)
        self.assertIs(home.standard_part(home.HomeConfig()), home.RULES)
        self.assertIn("- `misc-tasks/sessions/<话题>/`：", mine)
        self.assertIn("- `misc-tasks/shared/<工具>/`：", mine)
        self.assertEqual(mine.replace("`misc-tasks/", "`tasks/"), home.RULES)
        self.assertEqual(home.folders(home.HomeConfig(sessions_template="/abs/x/sessions/{date}")),
                         {"sessions": "/abs/x/sessions", "shared": "/abs/x/shared"})
        self.assertEqual(home.folders(home.HomeConfig(sessions_template="{home}/s/{date}")), {"sessions": "s", "shared": "shared"})
        for nothing in ("{home}/{date}-T{no}", "{home}/fixed"):
            self.assertEqual(home.folders(home.HomeConfig(sessions_template=nothing)), home.DEFAULT_FOLDERS, nothing)
        # A taken-over home with the marks gets its deployment's folders at refresh, and keeps them the next time.
        (self.home / "AGENTS.md").write_text(home.RULES + "\n# 我的\n")
        self.assertEqual(home.refresh(self.home, config), ["AGENTS.md"])
        self.assertEqual((self.home / "AGENTS.md").read_text(), mine + "\n# 我的\n")
        self.assertEqual(home.refresh(self.home, config), [])
        self.assertEqual(home.refresh(self.home), ["AGENTS.md"], "without the config: the defaults' words again")
        self.assertEqual((self.home / "AGENTS.md").read_text(), home.RULES + "\n# 我的\n")

    def test_kind_says_whether_covey_made_the_home(self):
        self.assertEqual(home.kind(self.home), "adopted")
        home.seed_home(self.root / "fresh")
        self.assertEqual(home.kind(self.root / "fresh"), "seeded")

    def test_resolved_is_the_home_a_new_topic_starts_in(self):
        (self.root / "link").symlink_to(self.home)
        ctx = self.ctx(default_workdir=self.root / "link")
        self.assertEqual(home.of(ctx), self.root / "link")
        self.assertEqual(home.resolved(ctx), self.home)

    def test_outputs_for_names_the_topics_directory_and_a_runs_under_it(self):
        self.topic(home_start=True, started_at=time.mktime((2026, 11, 27, 3, 0, 0, 0, 0, -1)), slug="fix-diff")
        data = self.topic_data()
        self.assertEqual(home.outputs_for(self.ctx(), data), "")  # No home.json.
        home.write(self.state, home.HomeConfig(run_scope="turn"))
        self.assertEqual(home.outputs_for(self.ctx(), data), f"{self.home}/tasks/runs/20261127-T7-fix-diff")
        run = home.outputs_for(self.ctx(), data, task_key="ab-cd12")
        self.assertTrue(run.startswith(f"{self.home}/tasks/runs/20261127-T7-fix-diff/"), run)
        self.assertTrue(run.endswith("-abcd"), run)
        today = time.strftime("%Y%m%d")
        self.assertEqual(home.outputs_for(self.ctx(), None, config=home.HomeConfig()),
                         f"{self.home}/tasks/runs/{today}-T0-topic")  # A config given: home.json not read.


class CheckHomeTest(Sandbox):
    """check_home (DESIGN 6.3): the nine rules, the new install's <数据根>/home and a home that holds the data root."""

    def setUp(self):
        super().setUp()
        # The sandbox may itself be in a temporary directory (/dev/shm, /tmp): keep that root out of the rules here.
        self.temp_roots = home.TEMP_ROOTS
        kept = tuple(root for root in home.TEMP_ROOTS
                     if not any(str(self.root).startswith(form.rstrip("/") + "/") for form in home._forms(root)))
        for patcher in (mock.patch.object(home, "TEMP_ROOTS", kept),
                        mock.patch.dict(os.environ, {"HOME": str(self.root / "me")})):
            patcher.start()
            self.addCleanup(patcher.stop)
        (self.root / "me").mkdir()
        self.install = self.root / "covey"
        self.install.mkdir()

    def check(self, path, **given):
        values = {"state_dir": self.state, "data_root": self.data, "install_dirs": (self.install,),
                  "current": self.home}
        return home.check_home(path, **{**values, **given})

    def failed(self, path, **given) -> dict:
        return {item["key"]: item["words"] for item in self.check(path, **given).items if not item["ok"]}

    def test_1_a_path_that_is_not_absolute_is_looked_at_no_further(self):
        for path in ("work/home", "", None, "./x"):
            found = self.check(path)
            self.assertEqual((found.ok, [item["key"] for item in found.items]), (False, ["absolute"]), path)
            self.assertEqual(found.items[0]["words"], "要写完整路径，从 / 开头")
            self.assertEqual(found.facts, home.NO_FACTS)
        self.assertTrue(self.check("~/proj").ok)  # ~ expanded: the user's home directory is HOME.

    def test_2_never_the_root_or_a_users_home_directory(self):
        self.assertIn("家目录", self.failed(self.root / "me")["home_dir"])
        self.assertIn("家目录", self.failed("~")["home_dir"])
        self.assertIn("家目录", self.failed("/root")["home_dir"])
        self.assertIn("根目录", self.failed("/")["home_dir"])
        self.assertNotIn("home_dir", self.failed(self.root / "me" / "work"))  # Below it is what it asks for.

    def test_3_never_in_a_temporary_or_system_directory(self):
        with mock.patch.object(home, "TEMP_ROOTS", self.temp_roots):  # All of them: no path here is the sandbox.
            for path in ("/tmp/x", "/var/tmp", "/dev/shm/a/b", "/proc/1", "/usr/local/x", "/etc", "/boot/x"):
                self.assertEqual(self.failed(path).get("system"), "这是系统目录", path)
                self.assertNotIn("writable", [item["key"] for item in self.check(path).items], path)  # No probe there.

    def test_4_never_the_data_root_its_parts_or_the_state_directory(self):
        (self.data / "releases").mkdir()
        for path in (self.data, self.data / "releases" / "abc", self.data / "worktrees", self.data / "bridge-services",
                     self.state, self.state / "topics"):
            self.assertEqual(self.failed(path), {"data": "这是 Covey 自己的数据目录"}, path)

    def test_5_never_in_a_release_or_a_checkout(self):
        for path in (self.install, self.install / "covey"):
            self.assertEqual(self.failed(path), {"install": "这是 Covey 的安装目录"}, path)

    def test_6_a_directory_or_one_whose_parent_is_there(self):
        self.assertTrue(self.check(self.root / "new").ok)  # Not there yet: its parent is.
        self.assertEqual(self.failed(self.root / "no" / "such"), {"parent": "父目录不存在"})
        (self.root / "file").write_text("x")
        self.assertEqual(self.failed(self.root / "file"), {"parent": "这是一个文件，不是目录"})

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root writes into a read-only directory")
    def test_7_covey_can_write_in_it_and_leaves_no_probe(self):
        work = self.root / "work"
        work.mkdir()
        self.assertTrue(self.check(work).ok)
        self.assertEqual(list(work.iterdir()), [])  # The probe was removed.
        work.chmod(0o500)
        self.addCleanup(work.chmod, 0o700)
        self.assertEqual(self.failed(work), {"writable": "Covey 写不进"})
        self.assertEqual(self.failed(work / "new"), {"writable": "Covey 写不进"})  # Made in its parent, which it cannot.

    def test_8_not_the_home_it_is_now(self):
        self.assertEqual(self.failed(self.home), {"same": "和现在的一样"})
        (self.root / "link").symlink_to(self.home)
        self.assertEqual(self.failed(self.root / "link"), {"same": "和现在的一样"})  # Resolved first.
        self.assertTrue(self.check(self.home, current="").ok)

    def test_9_only_a_path_of_this_machine(self):
        found = self.check("gpu1:/data/proj")
        self.assertEqual((found.ok, found.items), (False, [{"key": "local", "ok": False, "words": "只能是本机路径"}]))
        self.assertEqual([item["key"] for item in self.check(self.root / "new").items], list(home.CHECKS))

    def test_a_new_installs_home_in_the_data_root_may_be_chosen(self):
        self.assertTrue(self.check(self.data / "home").ok)
        (self.data / "home").mkdir()
        self.assertTrue(self.check(self.data / "home" / "sub").ok)
        self.assertEqual(self.failed(self.data / "homework"), {"data": "这是 Covey 自己的数据目录"})

    def test_a_home_that_holds_the_data_root_may_be_chosen(self):
        found = self.check(self.root, current=self.home)
        self.assertTrue(found.ok, found.items)
        self.assertTrue(found.facts["exists"])

    def test_the_facts_read_the_first_level_only(self):
        work = self.root / "work"
        (work / "deep" / "deeper").mkdir(parents=True)
        for name in ("AGENTS.md", home.SEED_MARK):
            (work / name).write_text("x")
        (work / ".git").mkdir()
        facts = self.check(work).facts
        shown = ("exists", "empty", "entries", "agents", "claude", "seeded", "git")
        self.assertEqual({key: facts[key] for key in shown},
                         {"exists": True, "empty": False, "entries": 4, "agents": True, "claude": False, "seeded": True,
                          "git": True})
        self.assertIsInstance(facts["free"], int)
        empty = self.root / "empty"
        empty.mkdir()
        self.assertTrue(self.check(empty).facts["empty"])
        self.assertFalse(self.check(self.root / "new").facts["exists"])


class HomeBlockTest(Sandbox):
    def test_a_home_topic_has_the_home_block_and_an_older_one_none(self):
        self.topic()
        self.assertEqual(home_turn.static_block(self.ctx()), "")
        self.topic(home_start=True, started_at=time.mktime((2026, 11, 27, 3, 0, 0, 0, 0, -1)), slug="fix-diff")
        block = home_turn.static_block(self.ctx())
        self.assertIn(f"主目录：{self.home}", block)
        self.assertIn(f"常用路径：{self.state / 'repos.md'}", block)
        self.assertIn("covey repo add", block)
        self.assertNotIn("产物目录", block)  # No home.json: the taken-over home's AGENTS.md says where outputs go.
        self.assertEqual(block, home_turn.static_block(self.ctx()))  # The same every turn: one cacheable prefix.
        home.write(self.state, home.HomeConfig(cache_env=True))
        block = home_turn.static_block(self.ctx())
        self.assertIn(f"本话题产物目录：{self.home}/tasks/runs/20261127-T7-fix-diff", block)
        self.assertEqual(home_turn.static_block(self.ctx(device="gpu1")), "")
        environment = home_turn.env(self.ctx())
        self.assertTrue(environment["TMPDIR"].startswith(f"{self.home}/tasks/runs/20261127-T7-fix-diff/"))

    def test_an_external_topics_block_has_its_outputs_and_none_of_the_homes_repositories(self):
        """T923 §5: ``local`` false (origin.local): the outputs directory, the boundary line and ``covey repo use`` for when
        the owner names local code; never the home's AGENTS.md, the repo map or the write command. The same every turn."""
        self.topic(home_start=True, origin={"local": False}, started_at=time.mktime((2026, 11, 28, 3, 0, 0, 0, 0, -1)),
                   slug="paper")
        block = home_turn.static_block(self.ctx())
        self.assertEqual(block, home_turn.OUTPUTS_LINE.format(self.state / "topics" / TOPIC / "outputs") + "\n"
                         + home_turn.EXTERNAL)  # No home.json: the state's outputs directory, as a read-only turn's.
        home.write(self.state, home.HomeConfig())
        block = home_turn.static_block(self.ctx())
        self.assertIn(f"本话题产物目录：{self.home}/tasks/runs/20261128-T7-paper", block)
        for words in ("主目录：", "常用路径", "AGENTS.md", "--write", "repos.md"):
            self.assertNotIn(words, block)
        self.assertEqual(block, home_turn.static_block(self.ctx()))
        found = home_turn.external(self.ctx())
        self.assertEqual(found, {"home": str(self.home), "dir": f"{self.home}/tasks/runs/20261128-T7-paper"})
        self.assertTrue(Path(found["dir"]).is_dir())
        self.assertEqual((home_turn.static_block(self.ctx(device="gpu1")), home_turn.external(self.ctx(device="gpu1"))), ("", {}))
        self.topic(home_start=True, origin={"local": True})
        self.assertEqual(home_turn.external(self.ctx()), {})
        self.assertIn("先遵守这里的 AGENTS.md", home_turn.static_block(self.ctx()))

    def test_the_task_runner_puts_the_home_in_its_environment(self):
        runner.export_home(self.ctx())
        self.assertEqual((os.environ["COVEY_HOME"], os.environ["COVEY_TOPIC"], os.environ["COVEY_STATE"]),
                         (str(self.home), TOPIC, str(self.state)))
        self.assertEqual(os.environ["PATH"].split(os.pathsep)[0], str(self.data / "bin"))


class AdoptedMapHeadTest(Sandbox):
    """A4: two taken-over homes share the state directory's repos.md (core/repomap.py ``rendered_path``). After a change of home a
    topic of the old one and a topic of the new one render it in turn: its text no longer names a home, so it stays the same."""

    def test_a_taken_over_homes_map_names_no_home_and_a_seeded_ones_does(self):
        a, b = self.root / "A", self.root / "B"
        a.mkdir(), b.mkdir()
        repomap.write(self.state, [repomap.Repo(name="covey", path=str(self.root / "covey"), note="核心")])
        first = repomap.render(self.state, a)
        text = first.read_text()
        self.assertEqual(first, self.state / repomap.RENDERED_FILE)
        self.assertNotIn("主目录：", text)
        stamp = first.stat().st_mtime_ns
        self.assertEqual(repomap.render(self.state, b), first)
        self.assertEqual(first.read_text(), text, "the same file, the same text whichever home renders it")
        self.assertEqual(first.stat().st_mtime_ns, stamp, "not written again")
        seeded = self.root / "C"
        home.seed_home(seeded)
        own = repomap.render(self.state, seeded)
        self.assertEqual(own, seeded / repomap.RENDERED_FILE)
        self.assertIn(f"主目录：`{seeded}`", own.read_text())


class StartedHomeTest(Sandbox):
    """DESIGN 6.5 (A2): the service's ``--workdir`` (``default_workdir``) moved from A to B. A topic that started in A goes
    on in A, its rules' home block, ``COVEY_HOME``, Claude's search hook and outputs directory all A's, byte for byte what
    they were before the move (its prompt cache prefix); a topic started after the move is B's."""

    START = time.mktime((2026, 11, 27, 3, 0, 0, 0, 0, -1))

    def setUp(self):
        super().setUp()
        self.a, self.b = self.root / "A", self.root / "B"
        for folder in (self.a, self.b):
            folder.mkdir()
            home.seed_home(folder)  # Covey's homes both: each has its own repos.md, so the map's path tells them apart.
        home.write(self.state, home.HomeConfig(cache_env=True))
        repomap.write(self.state, [repomap.Repo(name="covey", path=str(self.root / "covey"), note="核心")])

    def old_topic(self, **fields):
        """A topic that started in A, before ``home`` and ``runs_template`` were recorded: its topic.json's ``workdir`` is A."""
        self.topic(home_start=True, workdir=str(self.a), started_at=self.START, slug="fix-diff", **fields)
        return self.topic_data()

    def moved(self, **overrides):
        """A turn of the topic once the service runs with ``--workdir`` B: the task runner's ``default_workdir`` is B, the
        topic's workdir (topic.json) still A."""
        return self.ctx(default_workdir=self.b, workdir=self.a, **overrides)

    def hook_home(self, ctx) -> str:
        import shlex
        from covey.backends.claude import argv as claude_argv
        hooks = claude_argv.home_hooks(ctx)
        if not hooks:
            return ""
        [entry] = hooks["PreToolUse"]
        words = shlex.split(entry["hooks"][0]["command"])
        return words[words.index("--home") + 1]

    def test_an_old_topic_goes_on_in_the_home_it_started_in_and_a_new_one_starts_in_the_new_home(self):
        from covey.app.launch.launch_submit import home_selection
        from covey.core.topics import mark_home, start_marks

        self.old_topic()
        before = home_turn.static_block(self.ctx(default_workdir=self.a, workdir=self.a))
        block = home_turn.static_block(self.moved())
        self.assertEqual(block, before)  # Byte for byte: the topic's prompt cache prefix survives the move.
        self.assertIn(f"主目录：{self.a}（", block)
        self.assertIn(f"常用路径：{self.a / 'repos.md'}", block)
        self.assertIn(f"本话题产物目录：{self.a}/tasks/runs/20261127-T7-fix-diff", block)
        self.assertNotIn(str(self.b), block)
        self.assertEqual(home.of(self.moved()), self.a)
        environment = home_turn.env(self.moved())
        self.assertEqual(environment["COVEY_HOME"], str(self.a))
        self.assertTrue(environment["TMPDIR"].startswith(f"{self.a}/tasks/runs/20261127-T7-fix-diff/"), environment)
        self.assertEqual(self.hook_home(self.moved()), str(self.a))  # cwd and hook agree: the hook is still put in.
        self.assertEqual(home.outputs_for(self.moved(), self.topic_data()), f"{self.a}/tasks/runs/20261127-T7-fix-diff")

        # A new topic: the launch card starts it in B, and it records B and the template of now.
        self.assertEqual(home_selection(self.moved()), str(self.b))
        new = "1234567890abcdef"
        ctx = self.ctx(default_workdir=self.b, workdir=self.b, topic_id=new,
                       history_path=self.state / "topics" / new / "history.jsonl",
                       session_path=self.state / "topics" / new / "session")
        (self.state / "topics" / new).mkdir(parents=True)
        (self.state / "topics" / new / "topic.json").write_text(json.dumps({"topic_id": new, "topic_number": 8}))
        # As the launch card binds it (app/launch/launch_submit.py _bind_topic): its workdir the home, marked as started there.
        path = self.state / "topics" / new / "topic.json"
        bound = {**json.loads(path.read_text()), "workdir": str(self.b), "workspace_locked": True}
        path.write_text(json.dumps(mark_home(bound, title="new work", now=self.START, **start_marks(self.state, self.b))))
        data = json.loads((self.state / "topics" / new / "topic.json").read_text())
        self.assertEqual((data["home"], data["runs_template"], data["workdir"]),
                         (str(self.b), home.HomeConfig().runs_template, str(self.b)))
        block = home_turn.static_block(ctx)
        self.assertIn(f"主目录：{self.b}（", block)
        self.assertIn(f"常用路径：{self.b / 'repos.md'}", block)
        self.assertIn(f"本话题产物目录：{self.b}/tasks/runs/20261127-T8-new-work", block)
        self.assertNotIn(str(self.a), block)
        self.assertEqual(home_turn.env(ctx)["COVEY_HOME"], str(self.b))
        self.assertEqual(self.hook_home(ctx), str(self.b))

    def test_a_recorded_home_and_template_win_over_the_service_and_home_json_of_now(self):
        self.old_topic(home=str(self.a), runs_template="{home}/work/{date}-T{no}/{run}")
        home.write(self.state, home.HomeConfig(runs_template="{home}/elsewhere/T{no}-{slug}/{run}", cache_env=True))
        self.assertIn(f"本话题产物目录：{self.a}/work/20261127-T7", home_turn.static_block(self.moved()))
        self.assertTrue(home_turn.env(self.moved())["TMPDIR"].startswith(f"{self.a}/work/20261127-T7/"))
        self.assertIn(os.path.join(str(self.a), "work"), topic_repos.skip_roots(self.state, self.a, self.topic_data()))
        home.path(self.state).unlink()  # home.json gone: the topic still names the directory it started with.
        self.assertIn(f"本话题产物目录：{self.a}/work/20261127-T7", home_turn.static_block(self.moved()))
        # Without the template recorded, home.json of now (as before), in the home it started in.
        self.old_topic(home=str(self.a))
        self.assertNotIn("产物目录", home_turn.static_block(self.moved()))

    def test_any_other_topic_and_a_device_turn_take_the_services_home(self):
        self.topic(workdir=str(self.a))  # A topic from before the home: its workspace block, the service's home.
        self.assertEqual((home_turn.static_block(self.moved()), home.of(self.moved())), ("", self.b))
        self.old_topic(home="gpu1:/srv/x")  # No absolute path recorded: its workdir.
        self.assertEqual(home.of(self.moved()), self.a)
        self.topic(home_start=True, workdir="gpu1:/srv/x")
        self.assertEqual(home.of(self.moved()), self.b)
        self.assertEqual(home.of(SimpleNamespace(default_workdir=self.b, workdir=self.b)), self.b)  # No topic at all.
        self.assertEqual(home.resolved(self.moved()), self.b)  # Where a new topic starts is never a topic's own.

    def test_a_butler_pinned_to_the_old_home_keeps_its_home_env_and_hook_with_its_directory(self):
        """A4: the butler (and its tracks, a lead) never starts in the home, so ``of`` took the service's B while its cwd stayed A:
        COVEY_HOME pointed at B and Claude's search hook was left out (cwd and home differed). Pinned to A when the service moved
        (app/launch/home_switch.py ``pin``), it is A's again; its rules (no home block: it never started in the home) do not change."""
        self.topic(main_thread=True, workdir=str(self.a))
        self.assertEqual(home.of(self.moved()), self.b)  # Not pinned: as before A4.
        self.assertEqual(self.hook_home(self.moved()), "")
        self.topic(main_thread=True, workdir=str(self.a), pinned_home=str(self.a))
        self.assertEqual(home.of(self.moved()), self.a)
        self.assertEqual(home_turn.env(self.moved())["COVEY_HOME"], str(self.a))
        self.assertEqual(self.hook_home(self.moved()), str(self.a))
        self.assertEqual(home_turn.static_block(self.moved()), "")
        self.topic(main_thread=True, workdir=str(self.b), pinned_home=str(self.a))  # It moved on since: the service's.
        self.assertEqual(home.of(self.ctx(default_workdir=self.b, workdir=self.b)), self.b)
        self.topic(main_thread=True, workdir=str(self.a))
        never = self.ctx(default_workdir=self.a, workdir=self.a)  # A service that never moved: the same as before.
        self.assertEqual((home.of(never), self.hook_home(never)), (self.a, str(self.a)))

    def test_mark_home_records_where_it_starts_once(self):
        from covey.core.topics import mark_home, start_marks
        data = mark_home({}, title="x", now=1.0, **start_marks(self.state, self.a))
        self.assertEqual((data["home"], data["runs_template"]), (str(self.a), home.HomeConfig().runs_template))
        mark_home(data, title="y", now=2.0, home=str(self.b), runs_template="{home}/other/{run}")
        self.assertEqual((data["home"], data["runs_template"], data["started_at"]),
                         (str(self.a), home.HomeConfig().runs_template, 1.0))
        home.path(self.state).unlink()
        self.assertEqual(start_marks(self.state, self.b), {"home": str(self.b), "runs_template": ""})
        self.assertNotIn("runs_template", mark_home({}, **start_marks(self.state, self.b)))
        self.assertNotIn("home", mark_home({}))  # Nothing given: an older caller writes what it wrote before.

    def test_a_fork_goes_on_in_the_home_and_template_of_its_source(self):
        from covey.app.butler.forks import home_fields
        fields = home_fields({"home_start": True, "workdir": str(self.a), "slug": "s", "runs_template": "{home}/r/{run}"},
                             now=5.0)
        self.assertEqual((fields["home"], fields["runs_template"], fields["started_at"]),
                         (str(self.a), "{home}/r/{run}", 5.0))
        fields = home_fields({"home_start": True, "workdir": str(self.a)}, now=5.0)  # An old source: its workdir.
        self.assertEqual(fields["home"], str(self.a))
        self.assertNotIn("runs_template", fields)

    def test_the_repos_list_tool_answers_a_topic_with_the_home_it_started_in(self):
        from covey.app.butler import butler_tools
        self.old_topic()
        harness = SimpleNamespace(context=SimpleNamespace(default_workdir=self.b))
        env = SimpleNamespace(state_dir=self.state, topics=SimpleNamespace(harnesses={"claude": harness}, default="claude"))
        request = SimpleNamespace(job_key="job-1", args={})
        with mock.patch.object(butler_tools, "read_job_record", return_value={"topic_id": TOPIC}):
            found = butler_tools.repos_list(env, request)
        self.assertEqual(found["data"]["home"], str(self.a))
        self.assertEqual(found["data"]["map"], str(self.a / "repos.md"))
        self.assertIn(f"主目录：{self.a}", found["text"])
        with mock.patch.object(butler_tools, "read_job_record", return_value=None):  # No topic: the service's home.
            self.assertEqual(butler_tools.repos_list(env, request)["data"]["home"], str(self.b))


class MultiRepoDiffTest(Sandbox):
    def test_a_worktree_made_in_the_turn_has_its_diff_from_the_commit_it_started_from(self):
        repo = make_repo(self.home / "core")
        job = SimpleNamespace(job_id=4, message_id="om_4", tool_trace=None)
        snapshot = capture_job_diff_snapshot(self.home)  # The home is no git repository.
        tree = self.data / "worktrees" / "T7-abcdef12" / "core"
        base = run_git(repo, "rev-parse", "HEAD").strip()
        run_git(repo, "worktree", "add", str(tree), "-b", "topic/T7-abcdef12", base)
        topic_repos.add_request(self.state / "runs" / "om_4", {"name": "core", "path": str(repo), "mode": "write",
                                                               "worktree": str(tree), "base_oid": base, "created": True})
        (tree / "app.py").write_text("print('new')\n")
        commit_all(tree, "change")
        (tree / "extra.py").write_text("x = 1\n")
        result = finalize_job_diff(snapshot, self.state, job)
        self.assertEqual([(f.path, f.status) for f in result.files], [("core/app.py", "M"), ("core/extra.py", "A")])
        self.assertIn("+print('new')", result.files[0].diff_text)
        again = self.state / "runs" / "om_9"  # Used again, not made in the turn: what it held before is not this turn's.
        topic_repos.add_request(again, {"name": "core", "path": str(repo), "mode": "write", "worktree": str(tree),
                                        "base_oid": base, "created": False})
        self.assertEqual(finalize_job_diff(snapshot, self.state, SimpleNamespace(job_id=9, message_id="om_9", tool_trace=None)).files, [])

    def test_a_repository_written_without_a_base_lists_its_files_by_name_only(self):
        repo = make_repo(self.home / "lib")
        job = SimpleNamespace(job_id=5, message_id="om_5", tool_trace=ToolTrace.restore(trace_of(("修改文件", str(repo / "app.py")))))
        snapshot = capture_job_diff_snapshot(self.home)
        (repo / "app.py").write_text("print('new')\n")
        result = finalize_job_diff(snapshot, self.state, job)
        self.assertEqual([(f.path, f.hidden_reason, f.diff_text) for f in result.files], [("lib/app.py", NO_BASE, "")])

    def test_a_commit_any_repository_of_the_turn_has_is_not_missing(self):
        one, two = make_repo(self.home / "one"), make_repo(self.home / "two")
        head = run_git(two, "rev-parse", "HEAD").strip()
        self.assertEqual(missing_in_repos([one, two], [head, "f" * 40]), ["f" * 40])
        self.assertIsNone(missing_in_repos([self.home / "none"], [head]))

    def test_the_topics_other_repositories_are_snapshotted_before_the_turn(self):
        main, other = make_repo(self.home / "main"), make_repo(self.home / "other")
        job = SimpleNamespace(job_id=6, message_id="om_6", tool_trace=None)
        snapshot = capture_job_diff_snapshot(main, repos=[("other", str(other)), ("main-again", str(main))])
        self.assertEqual([part.label for part in snapshot.others], ["other"])
        (main / "app.py").write_text("print('a')\n")
        (other / "app.py").write_text("print('b')\n")
        result = finalize_job_diff(snapshot, self.state, job)
        self.assertEqual([f.path for f in result.files], ["app.py", "other/app.py"])


    def test_each_repository_of_the_topic_is_asked_once_and_the_home_not_at_all(self):
        """The commit lookup asked its first COMMIT_DIRS directories: the home (no repository) the first, each
        repository's worktree and its checkout two more, so the fourth repository's commit read as missing (T1128)."""
        from covey.app.turns import answer_cards
        repos = [make_repo(self.home / name) for name in ("a", "b", "c", "relay")]
        entries = []
        for repo in repos[:3]:
            tree = self.data / "worktrees" / "T7-abcdef12" / repo.name
            run_git(repo, "worktree", "add", "-q", "-b", "topic/T7-abcdef12", str(tree))
            entries.append({"name": repo.name, "path": str(repo), "mode": "write", "worktree": str(tree)})
        entries.append({"name": "relay", "path": str(repos[3]), "mode": "read"})
        self.topic(home_start=True, repos=entries)
        job = SimpleNamespace(workdir=str(self.home), topic_id=TOPIC, device="")
        self.assertEqual(answer_cards.written_dirs(job, self.state), [entry["worktree"] for entry in entries[:3]] + [str(repos[3])])
        by_hand = self.data / "by-hand" / "relay"  # A worktree the turn made itself, the topic not told of it …
        run_git(repos[3], "worktree", "add", "-q", "-b", "by-hand", str(by_hand))
        (by_hand / "app.py").write_text("print('new')\n")
        commit_all(by_hand, "relay change")
        head = run_git(by_hand, "rev-parse", "HEAD").strip()  # … its commit is in the repository all the same.
        self.assertEqual(answer_cards.absent_commits(job, {"commit": f"{head} {'f' * 40}"}, self.state), ["f" * 40])
        # A worktree that is gone: its checkout answers for it, not the directory above it.
        run_git(repos[0], "worktree", "remove", "--force", entries[0]["worktree"])
        self.assertEqual(answer_cards.written_dirs(job, self.state)[0], str(repos[0]))
        # More repositories than it asks: it cannot tell, and calls none missing.
        many = [make_repo(self.home / f"r{index}") for index in range(answer_cards.COMMIT_DIRS + 1)]
        self.topic(repos=[{"name": repo.name, "path": str(repo), "mode": "read"} for repo in many])
        self.assertEqual(answer_cards.written_dirs(job, self.state), [])
        self.assertEqual(answer_cards.absent_commits(job, {"commit": "f" * 40}, self.state), [])

class CodexRootsTest(Sandbox):
    def params(self, sandbox):
        ctx = self.ctx(options={"sandbox": sandbox})
        return appserver.thread_params(ctx, None)[0]["config"]["sandbox_workspace_write.writable_roots"]

    def test_workspace_write_gets_the_repositories_roots_and_full_access_does_not_need_them(self):
        repo = make_repo(self.home / "core")
        self.topic(home_start=True, repos=[{"name": "core", "path": str(repo), "mode": "write",
                                            "worktree": str(self.data / "worktrees" / "T7-abcdef12" / "core")}])
        repomap.write(self.state, [repomap.Repo(name="core", path=str(repo))])
        os.environ[TASK_DIR_ENV] = str(self.state / "runs" / "om_1")
        folder = self.data / "worktrees" / "T7-abcdef12"
        self.assertEqual(self.params("workspace-write"), [str(self.state / "checkpoints"), str(self.state / "runs" / "om_1"),
                                                          str(folder), str(repo / ".git")])
        self.assertTrue(folder.is_dir())
        self.assertEqual(self.params("danger-full-access"), [str(self.state / "checkpoints")])
        self.topic()  # A topic from before the home, no repositories: no worktrees directory made for it.
        os.rmdir(folder)
        self.assertEqual(self.params("workspace-write"), [str(self.state / "checkpoints"), str(self.state / "runs" / "om_1")])
        self.assertFalse(folder.exists())
        repomap.write(self.state, [repomap.Repo(name="core", path=str(repo), status="frozen")])
        self.assertNotIn(str(repo / ".git"), self.params("workspace-write"))

    def test_the_lock_directory_is_writable_when_the_services_lock_there(self):
        """``covey repo use`` in a Codex turn takes its locks in COVEY_LOCK_ROOT, as the services do (T1128): the sandbox
        lets it open them there. Without it, the roots are as before."""
        os.environ[TASK_DIR_ENV] = str(self.state / "runs" / "om_1")
        self.topic()
        before = self.params("workspace-write")
        self.assertNotIn(str(self.root / "locks"), before)
        os.environ["COVEY_LOCK_ROOT"] = str(self.root / "locks")
        self.assertEqual(self.params("workspace-write"), before)  # Not made yet: no sandbox root that is not there.
        (self.root / "locks").mkdir(mode=0o700)
        self.assertEqual(self.params("workspace-write"), before + [str(self.root / "locks")])
        self.assertEqual(self.params("danger-full-access"), [str(self.state / "checkpoints")])

    def test_workspace_write_includes_topic_outputs_dir_when_outside_workdir(self):
        outputs_base = self.root / "external-runs"
        home.write(self.state, home.HomeConfig(runs_template=str(outputs_base) + "/{date}-T{no}-{slug}/{run}"))
        self.topic(home_start=True, started_at=1764201600, slug="demo")
        os.environ[TASK_DIR_ENV] = str(self.state / "runs" / "om_1")
        expected = outputs_base / "20251127-T7-demo"
        roots = self.params("workspace-write")
        self.assertIn(str(expected), roots)
        self.assertTrue(expected.is_dir())
        self.assertEqual(self.params("danger-full-access"), [str(self.state / "checkpoints")])


if __name__ == "__main__":
    unittest.main()
