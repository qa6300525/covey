"""Stage 1 regression tests for project workspace hosting, atomic split/merge, synchronous auto-worktree,
launch_submit recovery and read-only managed worktree maintenance inventory (design-v1.md v1.2)."""
from __future__ import annotations

import itertools
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.fake_lark import FakeCardKit
from support.world import UnifiedCase

from covey.app import butler_topics, launch_submit, project_lead, project_members, project_tools, repo_peers
from covey.app.butler_env import ButlerEnv
from covey.app.projects import Projects
from covey.app.tidy_apply import Applier
from covey.core import butler_settings, maintenance, project_library, projects
from covey.core.butler_requests import Request
from covey.core.jobs import upsert_job_record
from covey.core.state import read_object, write_json
from covey.core.topics import load_topic, set_topic_project, topic_file
from covey.core.workspaces import (add_topic_worktree, config_path, inspect_managed_worktrees,
                                   plan_topic_worktree)


CHAT = "oc_owner_dm"


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _init_repo(root: Path, branch: str = "main") -> tuple[Path, str]:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-b", branch)
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(root, "commit", "-m", "init")
    sha = _git(root, "rev-parse", "HEAD")
    return root, sha


class RepoLocationAndPeerWarningTest(unittest.TestCase):
    def setUp(self):
        repo_peers._cache.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        repo_peers._cache.clear()
        self.tmp.cleanup()

    def test_repo_location_uses_commondir_even_when_repo_path_contains_worktrees(self):
        # Parent path literally contains a directory named "worktrees" which previously broke parts.index("worktrees").
        repo_dir, _ = _init_repo(self.base / "worktrees" / "demo-repo")
        sub = repo_dir / "nested"
        sub.mkdir()
        wt_plan = plan_topic_worktree(sub, "abcdef1234567890", root=self.base / "wt-root", suffix="ab12")
        wt_subdir, _ = add_topic_worktree(wt_plan, timeout=30)

        main_repo, main_top = repo_peers.repo_location(sub)
        wt_repo, wt_top = repo_peers.repo_location(wt_subdir)

        self.assertEqual(main_repo, str((repo_dir / ".git").resolve()))
        self.assertEqual(main_top, str(repo_dir.resolve()))
        self.assertEqual(wt_repo, main_repo)
        self.assertEqual(wt_top, str(Path(wt_plan["dest"]).resolve()))
        self.assertNotEqual(wt_top, main_top)

    def test_note_warns_strongly_when_another_writer_shares_same_physical_checkout(self):
        repo_dir, _ = _init_repo(self.base / "repo")
        state = self.base / "state"
        state.mkdir()
        other_topic = "a" * 32
        write_json(topic_file(state, other_topic), {"topic_id": other_topic, "origin": {"title": "改接口"}})
        upsert_job_record(
            state, "job-other",
            job_id=1, topic_id=other_topic, chat_id="oc_dm", status="running",
            workdir=str(repo_dir), kind="chat",
        )
        ctx = SimpleNamespace(state_dir=state, topic_id="b" * 32, workdir=str(repo_dir), device=None)
        job = SimpleNamespace(topic_id="b" * 32, chat_id="oc_dm", read_only=False)
        line = repo_peers.note(ctx, job)
        self.assertTrue(line.startswith("同一个仓库里还有话题在做："))
        self.assertIn("正在同一个物理目录写入", line)
        self.assertIn("git status", line)


class _Stage1UnifiedCase(UnifiedCase):
    def _init_butler_env(self):
        FakeCardKit().start(self)
        self.app.runtime.access.remember_owner_chat(CHAT)
        self.roots = itertools.count(1)
        self.app.messenger.create_and_send_card = mock.Mock(side_effect=self._sent_card)
        self.app.messenger.put_card = mock.Mock(return_value={"code": 0})
        self.env = ButlerEnv(runtime=self.app.runtime, topics=self.app.topics, messenger=self.app.messenger,
                             voice=self.app.voice, state_dir=self.ctx.state_dir, profile="test-bot")
        self.state = Path(self.env.state_dir)

    def _sent_card(self, profile, chat, card, key, **kwargs):
        number = next(self.roots)
        return kwargs.get("card_id") or f"card-{number}", f"om_root{number}"


class ProjectWorkspaceAndAtomicMoveTest(_Stage1UnifiedCase):
    def setUp(self):
        super().setUp()
        repo_peers._cache.clear()
        self.old_projects = os.environ.get("COVEY_PROJECTS")
        os.environ["COVEY_PROJECTS"] = "1"
        self._init_butler_env()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.repo_a, _ = _init_repo(self.base / "repo-a")
        self.repo_b, _ = _init_repo(self.base / "repo-b")
        write_json(config_path(self.state), {
            "default": "repo-a",
            "workspaces": {"repo-a": str(self.repo_a), "repo-b": str(self.repo_b)},
        })

    def tearDown(self):
        if self.old_projects is None:
            os.environ.pop("COVEY_PROJECTS", None)
        else:
            os.environ["COVEY_PROJECTS"] = self.old_projects
        self.tmp.cleanup()
        super().tearDown()

    def test_plan_start_explicit_workspace_overrides_global_topic_default(self):
        butler_settings.update(self.state, topic_defaults=butler_settings.TopicDefaults(workspace="repo-a"))
        settings = butler_settings.load(self.state)
        plan = butler_topics.plan_start(self.env, {"workspace": "repo-b"}, settings, ask=False)
        self.assertIsInstance(plan, dict)
        self.assertEqual(plan["workspace"], "repo-b")
        self.assertEqual(plan["workdir"], str(self.repo_b.resolve()))

    def test_project_topic_start_inherits_project_workspace_and_guards_replay_after_move(self):
        rec = projects.new_record(chat_id=CHAT, name="主专项", goal="测试目标", workspace="repo-b")
        rec, _ = projects.create(self.state, rec)
        other = projects.new_record(chat_id=CHAT, name="另一专项", goal="目标2", workspace="repo-a")
        other, _ = projects.create(self.state, other)
        # Bind lead topic so project_tools.lead() resolves rec.
        lead_tid = rec["lead_topic_id"]
        write_json(topic_file(self.state, lead_tid), {
            "topic_id": lead_tid, "chat_id": CHAT,
            "project": projects.project_field(rec["id"], projects.LEAD),
        })
        lead_job = upsert_job_record(self.state, "lead-job-1", job_id=10, topic_id=lead_tid, chat_id=CHAT, status="running")
        req = Request("req-inherit-1", "project_topic_start",
                      {"title": "自动继承测试", "prompt": "查一下状态", "why": "测试继承"},
                      lead_job["key"], 0.0)
        ans = project_tools.project_topic_start(self.env, req)
        self.assertTrue(ans["ok"], ans)
        tid = ans["data"]["topic_id"]
        tdata = load_topic(self.state, tid)
        self.assertEqual(tdata["workspace_name"], "repo-b")
        self.assertIn(tid, projects.read_record(self.state, rec["id"])["threads"])

        # Move topic to other project; replaying the same project_topic_start must NOT re-add it to source threads.
        project_members.move_topic(self.state, rec["id"], other["id"], tid, why="拆过去", by="owner")
        self.assertNotIn(tid, projects.read_record(self.state, rec["id"])["threads"])
        replay = project_tools.project_topic_start(self.env, req)
        self.assertTrue(replay["ok"])
        self.assertNotIn(tid, projects.read_record(self.state, rec["id"])["threads"])
        self.assertIn(tid, projects.read_record(self.state, other["id"])["threads"])

    def test_state_pack_includes_local_default_workspace_and_live_member_workspaces(self):
        rec = projects.new_record(chat_id=CHAT, name="测试专项", goal="目标", workspace="repo-a")
        rec, _ = projects.create(self.state, rec)
        t1 = "1" * 32
        t2 = "2" * 32
        write_json(topic_file(self.state, t1), {"topic_id": t1, "workspace_name": "repo-a"})
        write_json(topic_file(self.state, t2), {"topic_id": t2, "workspace_name": "repo-b"})
        projects.add_member(self.state, rec["id"], t1)
        projects.add_member(self.state, rec["id"], t2)
        fresh = projects.read_record(self.state, rec["id"])
        pack = project_lead.state_pack(self.state, fresh, "k1", full=True, receipts=[])
        self.assertIn("默认工作区「repo-a」", pack)
        self.assertIn("成员话题涉及工作区：repo-a、repo-b", pack)

    def test_branch_validates_workspace_recomputes_workdir_and_moves_atomically(self):
        proj_mgr = Projects(self.env)
        src = projects.new_record(chat_id=CHAT, name="源专项", goal="源目标", workspace="repo-a",
                                  origin={"kind": "direct", "workspace": "repo-a", "workdir": str(self.repo_a)})
        src, _ = projects.create(self.state, src)
        tid = "3" * 32
        write_json(topic_file(self.state, tid), {
            "topic_id": tid, "chat_id": CHAT, "workspace_name": "repo-a",
            "origin": {"title": "独立子任务"},
            "worktree": {"managed": True, "branch": "bridge/demo"},
        })
        set_topic_project(self.state, tid, src["id"], projects.MEMBER)
        projects.add_member(self.state, src["id"], tid)
        src = projects.read_record(self.state, src["id"])

        bad_req = SimpleNamespace(id="branch-bad", job_key="jk-bad", args={})
        bad = proj_mgr.branch(bad_req, src["id"], src, {"title": "新专项", "goal": "新目标", "workspace": "nonexistent"})
        self.assertFalse(bad["ok"])
        self.assertIn("没有登记工作区", bad["text"])

        good_req = SimpleNamespace(id="branch-good", job_key="jk-good", args={})
        with mock.patch("covey.app.butler_topics.find_topic",
                        return_value=("T3", SimpleNamespace(topic_id=tid))):
            good = proj_mgr.branch(good_req, src["id"], src, {
                "title": "拆分专项", "goal": "独立完成 B 仓改造", "workspace": "repo-b", "topics": ["T3"],
            })
        self.assertTrue(good["ok"], good)
        new_pid = good["data"]["project_id"]
        new_rec = projects.read_record(self.state, new_pid)
        self.assertEqual(new_rec.get("workspace"), "repo-b")
        self.assertEqual(new_rec["origin"]["workdir"], str(self.repo_b.resolve()))
        self.assertIn(tid, new_rec["threads"])
        self.assertNotIn(tid, projects.read_record(self.state, src["id"])["threads"])
        self.assertEqual(projects.topic_project(self.state, tid).id, new_pid)
        # Target gets start receipt with physical context, NOT duplicate per-topic joined receipt.
        inbox = project_lead.peek_receipts(self.state, new_pid)
        kinds = [item.get("kind") for item in inbox]
        self.assertIn("start", kinds)
        self.assertNotIn("joined", kinds)
        start_text = next(item["text"] for item in inbox if item.get("kind") == "start")
        self.assertIn("分支 bridge/demo", start_text)

    def test_tidy_apply_split_creates_first_and_leaves_no_orphan_when_create_fails(self):
        src = projects.new_record(chat_id=CHAT, name="大专项", goal="目标", workspace="repo-a")
        src, _ = projects.create(self.state, src)
        t1, t2 = "4" * 32, "5" * 32
        for tid in (t1, t2):
            write_json(topic_file(self.state, tid), {"topic_id": tid, "chat_id": CHAT, "workspace_name": "repo-a"})
            set_topic_project(self.state, tid, src["id"], projects.MEMBER)
            projects.add_member(self.state, src["id"], tid)

        applier = Applier(self.env.runtime, self.env.messenger, self.env.voice, self.env)
        ctx = SimpleNamespace(state_dir=self.state, profile=self.env.profile)
        proposal = {"id": "p-split-fail", "kind": "split", "project": src["id"], "name": "拆出专项", "topics": [t1, t2]}
        with mock.patch.object(applier, "create", return_value=""):
            ok, _ = applier.apply(ctx, CHAT, proposal)
        self.assertFalse(ok)
        # Neither topic was prematurely detached from source project (A6 fix).
        for tid in (t1, t2):
            self.assertEqual(projects.topic_project(self.state, tid).id, src["id"])
            self.assertIn(tid, projects.read_record(self.state, src["id"])["threads"])

    def test_tidy_apply_merge_uses_atomic_move_topic_with_physical_context(self):
        kept = projects.new_record(chat_id=CHAT, name="保留专项", goal="目标1", workspace="repo-a")
        kept, _ = projects.create(self.state, kept)
        gone = projects.new_record(chat_id=CHAT, name="被合专项", goal="目标2", workspace="repo-b")
        gone, _ = projects.create(self.state, gone)
        tid = "6" * 32
        write_json(topic_file(self.state, tid), {
            "topic_id": tid, "chat_id": CHAT, "workspace_name": "repo-b",
            "origin": {"title": "迁移任务"}, "worktree": {"managed": True, "branch": "bridge/merge-me"},
        })
        set_topic_project(self.state, tid, gone["id"], projects.MEMBER)
        projects.add_member(self.state, gone["id"], tid)

        applier = Applier(self.env.runtime, self.env.messenger, self.env.voice, self.env)
        ctx = SimpleNamespace(state_dir=self.state, profile=self.env.profile)
        ok, _ = applier.apply(ctx, CHAT, {
            "id": "p-merge-1", "kind": "merge", "project": kept["id"], "projects": [kept["id"], gone["id"]],
        })
        self.assertTrue(ok)
        self.assertEqual(projects.topic_project(self.state, tid).id, kept["id"])
        self.assertIn(tid, projects.read_record(self.state, kept["id"])["threads"])
        inbox = project_lead.peek_receipts(self.state, kept["id"])
        joined = [item["text"] for item in inbox if item.get("kind") == "joined"]
        self.assertTrue(joined and "工作区 repo-b" in joined[-1] and "分支 bridge/merge-me" in joined[-1])


class SynchronousAutoWorktreeTest(_Stage1UnifiedCase):
    def setUp(self):
        super().setUp()
        repo_peers._cache.clear()
        self.saved_env = {k: os.environ.get(k) for k in ("COVEY_AUTO_WORKTREE", "COVEY_AUTO_WORKTREE_MAX", "COVEY_PROJECTS")}
        self._init_butler_env()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.repo, self.main_sha = _init_repo(self.base / "monorepo", branch="main")
        self.sub_ws = self.repo / "urm"
        self.sub_ws.mkdir()
        (self.sub_ws / "app.py").write_text("x = 1\n", encoding="utf-8")
        _git(self.repo, "add", "urm/app.py")
        _git(self.repo, "commit", "-m", "add urm")
        self.main_sha = _git(self.repo, "rev-parse", "main")
        # Checkout a separate feature branch with an extra commit and uncommitted dirty change in main checkout.
        _git(self.repo, "checkout", "-b", "feat/wip")
        (self.repo / "wip.txt").write_text("wip\n", encoding="utf-8")
        _git(self.repo, "add", "wip.txt")
        _git(self.repo, "commit", "-m", "wip commit")
        (self.repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")

        self.wt_root = self.base / "worktrees-managed"
        write_json(config_path(self.state), {
            "default": "monorepo",
            "workspaces": {"monorepo": str(self.repo), "urm": str(self.sub_ws)},
        })
        os.environ.pop("COVEY_AUTO_WORKTREE", None)
        os.environ.pop("COVEY_AUTO_WORKTREE_MAX", None)

    def tearDown(self):
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        repo_peers._cache.clear()
        self.tmp.cleanup()
        super().tearDown()

    def _add_active_writer(self, topic_id: str, workdir: Path, *, managed_wt: dict | None = None):
        tdata = {"topic_id": topic_id, "chat_id": CHAT, "workdir": str(workdir), "origin": {"title": "占用任务"}}
        if managed_wt is not None:
            tdata["worktree"] = managed_wt
        write_json(topic_file(self.state, topic_id), tdata)
        upsert_job_record(
            self.state, f"job-{topic_id[:8]}",
            job_id=100 + len(topic_id), topic_id=topic_id, chat_id=CHAT,
            status="running", workdir=str(workdir), kind="chat",
        )

    def test_default_off_does_not_create_worktree(self):
        self._add_active_writer("a" * 32, self.repo)
        req = SimpleNamespace(id="req-off", job_key="jk-off", args={
            "title": "关闭开关测试", "prompt": "改代码", "workspace": "monorepo", "why": "test",
        })
        ans = butler_topics.topic_start(self.env, req)
        self.assertTrue(ans["ok"], ans)
        tdata = load_topic(self.state, ans["data"]["topic_id"])
        self.assertEqual(tdata["workdir"], str(self.repo.resolve()))
        self.assertNotIn("worktree", tdata)

    def test_auto_worktree_matches_by_git_root_starts_click_free_from_trunk_and_notes_dirty_source(self):
        # Enable by main repo workspace name "monorepo"; subdirectory workspace "urm" shares the same Git root.
        os.environ["COVEY_AUTO_WORKTREE"] = "monorepo"
        self._add_active_writer("b" * 32, self.repo)
        req = SimpleNamespace(id="req-auto-1", job_key="jk-auto-1", args={
            "title": "URM并发修复", "prompt": "修一下 urm", "workspace": "urm", "why": "并行开发",
        })
        default_app = self.app.topics.apps[self.app.topics.default]
        with mock.patch("covey.core.workspaces.worktree_root", return_value=self.wt_root), \
             mock.patch.object(default_app.submission, "enqueue_chat_job", wraps=default_app.submission.enqueue_chat_job) as spy:
            ans = butler_topics.topic_start(self.env, req)
        self.assertTrue(ans["ok"], ans)
        self.assertTrue(ans["data"]["started"])
        self.assertIn("已自动建独立 worktree", ans["text"])
        self.assertIn("源目录存在未提交改动", ans["text"])
        tid = ans["data"]["topic_id"]
        tdata = load_topic(self.state, tid)
        wt = tdata.get("worktree")
        self.assertIsInstance(wt, dict)
        self.assertTrue(wt["managed"])
        self.assertEqual(wt["base_commit"], self.main_sha)  # Trunk "main", NOT feature HEAD.
        self.assertEqual(wt["base_ref"], "main")
        self.assertTrue(Path(tdata["workdir"]).is_dir())
        self.assertTrue(tdata["workdir"].endswith("/urm"))
        self.assertFalse((Path(wt["dest"]) / "dirty.txt").exists())
        # Verify handoff prompt passed to enqueue also contains dirty-source notice.
        enqueued_kwargs = spy.call_args.kwargs
        self.assertIn("源目录存在未提交改动", enqueued_kwargs["prompt_content"])

    def test_auto_worktree_refuses_on_cap_without_falling_back_to_occupied_dir(self):
        os.environ["COVEY_AUTO_WORKTREE"] = "1"
        os.environ["COVEY_AUTO_WORKTREE_MAX"] = "1"
        self._add_active_writer("c" * 32, self.repo)
        # Create one active managed worktree occupying the single allowed slot.
        wt_plan = plan_topic_worktree(self.repo, "d" * 16, root=self.wt_root, base_commit=self.main_sha, suffix="1111")
        wt_dir, wt_branch = add_topic_worktree(wt_plan, timeout=30)
        self._add_active_writer("d" * 32, wt_dir, managed_wt={"managed": True, "dest": wt_plan["dest"], "branch": wt_branch})

        req = SimpleNamespace(id="req-cap", job_key="jk-cap", args={
            "title": "超限测试", "prompt": "写代码", "workspace": "monorepo", "why": "test",
        })
        default_app = self.app.topics.apps[self.app.topics.default]
        with mock.patch("covey.core.workspaces.worktree_root", return_value=self.wt_root), \
             mock.patch.object(default_app.submission, "enqueue_chat_job") as spy:
            ans = butler_topics.topic_start(self.env, req)
        self.assertFalse(ans["ok"])
        self.assertIn("上限 1", ans["text"])
        self.assertIn("不会回退", ans["text"])
        spy.assert_not_called()

    def test_auto_worktree_rolls_back_and_refuses_when_git_checkout_fails(self):
        os.environ["COVEY_AUTO_WORKTREE"] = "1"
        self._add_active_writer("e" * 32, self.repo)
        req = SimpleNamespace(id="req-fail", job_key="jk-fail", args={
            "title": "建树失败测试", "prompt": "写代码", "workspace": "monorepo", "why": "test",
        })
        default_app = self.app.topics.apps[self.app.topics.default]
        with mock.patch("covey.core.workspaces.worktree_root", return_value=self.wt_root), \
             mock.patch("covey.app.butler_topics.add_topic_worktree", side_effect=ValueError("模拟超时")), \
             mock.patch("covey.app.butler_topics.remove_topic_worktree") as cleanup, \
             mock.patch.object(default_app.submission, "enqueue_chat_job") as spy:
            ans = butler_topics.topic_start(self.env, req)
        self.assertFalse(ans["ok"])
        self.assertIn("不会回退原目录", ans["text"])
        cleanup.assert_called_once()
        spy.assert_not_called()


class ManagedWorktreeInventoryAndLaunchRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.repo, self.main_sha = _init_repo(self.base / "repo", branch="main")
        (self.repo / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
        _git(self.repo, "add", ".gitignore")
        _git(self.repo, "commit", "-m", "ignore rule")
        self.main_sha = _git(self.repo, "rev-parse", "main")
        self.state = self.base / "state"
        self.state.mkdir()
        self.wt_root = self.base / "wt-root"

    def tearDown(self):
        self.tmp.cleanup()

    def _make_managed_wt(self, tid: str, *, created_days_ago: int = 10, managed: bool = True):
        wt_plan = plan_topic_worktree(self.repo, tid, root=self.wt_root, base_commit=self.main_sha, suffix=tid[:4])
        wt_dir, branch = add_topic_worktree(wt_plan, timeout=30)
        old_ts = time.time() - created_days_ago * 86400
        tdata = {
            "topic_id": tid, "workdir": str(wt_dir),
            "origin": {"at": old_ts},
        }
        if managed:
            tdata["worktree"] = {
                "managed": True, "top": wt_plan["top"], "dest": wt_plan["dest"],
                "branch": branch, "base_commit": self.main_sha, "created_at": old_ts,
            }
        write_json(topic_file(self.state, tid), tdata)
        return Path(wt_plan["dest"]), branch

    def test_inspect_managed_worktrees_enforces_all_six_conditions_and_never_deletes(self):
        # 1. Clean, merged, idle 10d, managed -> reclaimable.
        clean_dest, _ = self._make_managed_wt("1" * 32, created_days_ago=10)
        # 2. Manual worktree (no managed flag) -> ignored completely.
        manual_dest, _ = self._make_managed_wt("2" * 32, created_days_ago=10, managed=False)
        # 3. Has ignored file (--ignored check) -> kept.
        ignored_dest, _ = self._make_managed_wt("3" * 32, created_days_ago=10)
        (ignored_dest / "cache.ignored").write_text("secret\n", encoding="utf-8")
        # 4. Unmerged commit -> kept.
        unmerged_dest, _ = self._make_managed_wt("4" * 32, created_days_ago=10)
        (unmerged_dest / "new.txt").write_text("wip\n", encoding="utf-8")
        _git(unmerged_dest, "add", "new.txt")
        _git(unmerged_dest, "commit", "-m", "unmerged")
        # 5. Referenced by project library path -> kept.
        lib_dest, _ = self._make_managed_wt("5" * 32, created_days_ago=10)
        proj = projects.new_record(chat_id="oc_dm", name="资料库测试")
        proj, _ = projects.create(self.state, proj)
        write_json(project_library.index_path(self.state, proj["id"]), {
            "schema_version": 1,
            "entries": [{"id": "e1", "name": "out", "kind": "path", "ref": str(lib_dest / "out.md"), "at": time.time()}],
        })
        # 6. Fork topic bound to clean_dest with active job would block it; test separately on wt6.
        forked_dest, _ = self._make_managed_wt("6" * 32, created_days_ago=10)
        fork_tid = "f" * 32
        write_json(topic_file(self.state, fork_tid), {"topic_id": fork_tid, "workdir": str(forked_dest)})
        upsert_job_record(self.state, "job-fork", job_id=50, topic_id=fork_tid, chat_id="oc_dm",
                          status="waiting_user", workdir=str(forked_dest))

        # 7. Orphan planned directory in main-thread/opened/.
        from covey.core import butler_opened
        orphan_dir = self.wt_root / "orphan-dir"
        orphan_dir.mkdir(parents=True, exist_ok=True)
        write_json(butler_opened.folder(self.state) / "req-orphan.json", {
            "at": time.time() - 7200,
            "worktree_planned": {"top": str(self.repo), "dest": str(orphan_dir), "branch": "bridge/orphan"},
        })

        report = inspect_managed_worktrees(self.state, idle_days=7)
        reclaim_dests = {item["dest"] for item in report["reclaimable"]}
        kept_by_dest = {item["dest"]: item["reason"] for item in report["kept"]}
        orphan_dests = {item["dest"] for item in report["orphans"]}

        self.assertEqual(reclaim_dests, {str(clean_dest.resolve())})
        self.assertNotIn(str(manual_dest.resolve()), reclaim_dests)
        self.assertNotIn(str(manual_dest.resolve()), kept_by_dest)
        self.assertIn("忽略", kept_by_dest[str(ignored_dest.resolve())])
        self.assertIn("未合入", kept_by_dest[str(unmerged_dest.resolve())])
        self.assertIn("资料库", kept_by_dest[str(lib_dest.resolve())])
        self.assertIn("活跃任务", kept_by_dest[str(forked_dest.resolve())])
        self.assertEqual(orphan_dests, {str(orphan_dir.resolve())})
        # Read-only guarantee: nothing deleted on disk, including dry-run report.
        text = maintenance.dry_run_report(self.state)
        self.assertIn("阶段 1 仅列清单不删盘", text)
        self.assertTrue(clean_dest.exists() and orphan_dir.exists())

    def test_launch_submit_clears_creating_worktree_on_uncertain_intent_without_resending_card(self):
        from covey.core import run_dir

        tid = "9" * 32
        tdir = self.state / "topics" / tid
        tdir.mkdir(parents=True)
        form_path = self.state / "launch-forms" / ("a" * 24 + ".json")
        write_json(tdir / "topic.json", {"topic_id": tid, "launching": form_path.stem})
        write_json(form_path, {
            "status": launch_submit.WORKTREE_STATUS,
            "pending": {"worktree": {"top": str(self.repo), "dest": str(self.wt_root / "x"), "branch": "b", "subdir": "."}},
        })
        ctx = SimpleNamespace(state_dir=self.state, topic_id=tid, history_path=tdir / "history.jsonl")
        app = SimpleNamespace(
            runtime=SimpleNamespace(log=mock.Mock(), shutdown=None),
            messenger=SimpleNamespace(reply=mock.Mock()),
        )
        with mock.patch("covey.app.launch_submit.add_topic_worktree", return_value=(self.repo, "b")), \
             mock.patch("covey.core.run_dir.inflight_intent", side_effect=run_dir.UncertainIntentError("ambiguous")):
            launch_submit.finish_worktree_launch(app, ctx, form_path)

        self.assertEqual(read_object(form_path)["status"], "worktree_failed")
        self.assertNotIn("launching", read_object(tdir / "topic.json"))
        app.messenger.reply.assert_not_called()


if __name__ == "__main__":
    unittest.main()
