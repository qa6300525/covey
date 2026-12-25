"""Stage 1 regression tests for project workspace hosting, atomic split/merge, synchronous auto-worktree,
launch_submit recovery and read-only managed worktree maintenance inventory (design-v1.md v1.2)."""
from __future__ import annotations

import dataclasses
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

        # After leaving all projects (topic_project is None), replaying must still NOT re-add to source threads.
        project_members.leave_topic(self.state, other["id"], tid, why="移出")
        self.assertIsNone(projects.topic_project(self.state, tid))
        replay2 = project_tools.project_topic_start(self.env, req)
        self.assertTrue(replay2["ok"])
        self.assertNotIn(tid, projects.read_record(self.state, rec["id"])["threads"])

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

    def test_launch_submit_restart_gate_abandons_creating_worktree_cleanly(self):
        import contextlib
        tid = "8" * 32
        tdir = self.state / "topics" / tid
        tdir.mkdir(parents=True)
        form_path = self.state / "launch-forms" / ("b" * 24 + ".json")
        write_json(tdir / "topic.json", {"topic_id": tid, "harness_id": "claude", "launching": form_path.stem})
        write_json(form_path, {
            "status": launch_submit.WORKTREE_STATUS,
            "chat_id": CHAT,
            "pending": {"worktree": {"top": str(self.repo), "dest": str(self.wt_root / "y"), "branch": "b", "subdir": "."}},
        })
        ctx = SimpleNamespace(state_dir=self.state, topic_id=tid, history_path=tdir / "history.jsonl")
        app = SimpleNamespace(
            runtime=SimpleNamespace(log=mock.Mock(), shutdown=None),
            messenger=SimpleNamespace(reply=mock.Mock()),
            topics=None,
            key=lambda *parts: "-".join(parts),
            voice=None,
        )

        @contextlib.contextmanager
        def gate_none(*_a, **_k):
            yield None

        with mock.patch("covey.app.launch_submit.add_topic_worktree", return_value=(self.repo, "b")), \
             mock.patch("covey.core.run_dir.inflight_intent", side_effect=gate_none):
            launch_submit.finish_worktree_launch(app, ctx, form_path)

        self.assertEqual(read_object(form_path)["status"], "worktree_failed")
        self.assertNotIn("launching", read_object(tdir / "topic.json"))
        app.messenger.reply.assert_called_once()

    def test_inspect_managed_worktrees_keeps_young_custom_branch_and_renamed_branch_and_respects_custom_base_env(self):
        # 1. Idle less than 7 days -> kept.
        young_dest, _ = self._make_managed_wt("a" * 32, created_days_ago=2)
        # 2. Topic ran `git checkout -b custom-work` with an unmerged commit while recorded branch stayed at main -> kept.
        custom_dest, _ = self._make_managed_wt("b" * 32, created_days_ago=10)
        _git(custom_dest, "checkout", "-b", "custom-work")
        (custom_dest / "custom.txt").write_text("work\n", encoding="utf-8")
        _git(custom_dest, "add", "custom.txt")
        _git(custom_dest, "commit", "-m", "custom branch work")
        # 3. Topic renamed the recorded branch (`git branch -m`) -> recorded branch missing, must be kept (unknown).
        renamed_dest, _ = self._make_managed_wt("c" * 32, created_days_ago=10)
        _git(renamed_dest, "branch", "-m", "renamed-work")

        report = inspect_managed_worktrees(self.state, idle_days=7)
        reclaim_dests = {item["dest"] for item in report["reclaimable"]}
        kept_by_dest = {item["dest"]: item["reason"] for item in report["kept"]}

        self.assertEqual(reclaim_dests, set())
        self.assertIn("静默不足 7 天", kept_by_dest[str(young_dest.resolve())])
        self.assertIn("当前 HEAD", kept_by_dest[str(custom_dest.resolve())])
        self.assertIn("不存在", kept_by_dest[str(renamed_dest.resolve())])

        # Verify COVEY_AUTO_WORKTREE_BASE overrides default trunk lookup.
        from covey.core.workspaces import resolve_worktree_base
        _git(self.repo, "checkout", "-b", "custom-trunk")
        (self.repo / "trunk.txt").write_text("t\n", encoding="utf-8")
        _git(self.repo, "add", "trunk.txt")
        _git(self.repo, "commit", "-m", "custom trunk")
        custom_sha = _git(self.repo, "rev-parse", "custom-trunk")
        _git(self.repo, "checkout", "main")
        old_base = os.environ.get("COVEY_AUTO_WORKTREE_BASE")
        try:
            os.environ["COVEY_AUTO_WORKTREE_BASE"] = "custom-trunk"
            commit, ref, _ = resolve_worktree_base(self.repo)
            self.assertEqual((commit, ref), (custom_sha, "custom-trunk"))
        finally:
            if old_base is None:
                os.environ.pop("COVEY_AUTO_WORKTREE_BASE", None)
            else:
                os.environ["COVEY_AUTO_WORKTREE_BASE"] = old_base


class T520BlockerAndBlindspotRegressionTest(_Stage1UnifiedCase):
    def setUp(self):
        super().setUp()
        repo_peers._cache.clear()
        self.saved_env = {
            k: os.environ.get(k)
            for k in ("COVEY_AUTO_WORKTREE", "COVEY_AUTO_WORKTREE_MAX", "COVEY_AUTO_WORKTREE_BASE", "COVEY_PROJECTS")
        }
        os.environ["COVEY_PROJECTS"] = "1"
        self._init_butler_env()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.repo, self.main_sha = _init_repo(self.base / "repo", branch="main")
        self.wt_root = self.base / "wt-root"
        write_json(config_path(self.state), {
            "default": "repo",
            "workspaces": {"repo": str(self.repo)},
        })

    def tearDown(self):
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        repo_peers._cache.clear()
        self.tmp.cleanup()
        super().tearDown()

    def test_p1_half_completed_move_resumes_in_step_members_without_split_ownership(self):
        proj_mgr = Projects(self.env)
        src = projects.new_record(chat_id=CHAT, name="源专项", goal="源目标", workspace="repo")
        src, _ = projects.create(self.state, src)
        tid = "1" * 31 + "a"
        write_json(topic_file(self.state, tid), {
            "topic_id": tid, "chat_id": CHAT, "workspace_name": "repo", "origin": {"title": "半途续做测试"},
        })
        set_topic_project(self.state, tid, src["id"], projects.MEMBER)
        projects.add_member(self.state, src["id"], tid)
        src = projects.read_record(self.state, src["id"])

        real_add = projects.add_member
        calls = {"n": 0}

        def fail_once(state_dir, pid, topic, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("simulated crash right after topic.json switch")
            return real_add(state_dir, pid, topic, **kw)

        req = SimpleNamespace(id="branch-p1", job_key="jk-p1", args={})
        with mock.patch("covey.app.butler_topics.find_topic", return_value=("T1", SimpleNamespace(topic_id=tid))), \
             mock.patch("covey.core.projects.add_member", side_effect=fail_once):
            ans = proj_mgr.branch(req, src["id"], src, {"title": "续做新专项", "goal": "目标", "topics": ["T1"]})
        self.assertTrue(ans["ok"], ans)
        new_pid = ans["data"]["project_id"]
        # After mid-move failure, topic.json points to new_pid while src.threads still holds tid.
        self.assertEqual(projects.topic_project(self.state, tid).id, new_pid)
        self.assertIn(tid, projects.read_record(self.state, src["id"])["threads"])
        self.assertNotIn(tid, projects.read_record(self.state, new_pid)["threads"])

        # Resuming advance() must complete the remaining half instead of skipping.
        self.assertTrue(proj_mgr.advance(new_pid))
        self.assertEqual(projects.topic_project(self.state, tid).id, new_pid)
        self.assertIn(tid, projects.read_record(self.state, new_pid)["threads"])
        self.assertNotIn(tid, projects.read_record(self.state, src["id"])["threads"])
        start_texts = [item["text"] for item in project_lead.peek_receipts(self.state, new_pid) if item.get("kind") == "start"]
        self.assertTrue(start_texts and "半途续做测试" in start_texts[0])

    def test_p2_split_carries_over_council_held_and_retry_held_receipts(self):
        from covey.app import project_loop
        proj_mgr = Projects(self.env)
        src = projects.new_record(chat_id=CHAT, name="原专项", goal="源目标", workspace="repo")
        src, _ = projects.create(self.state, src)
        tid = "2" * 31 + "b"
        write_json(topic_file(self.state, tid), {
            "topic_id": tid, "chat_id": CHAT, "workspace_name": "repo", "origin": {"title": "暂挂回执话题"},
        })
        set_topic_project(self.state, tid, src["id"], projects.MEMBER)
        projects.add_member(self.state, src["id"], tid)

        def seed_held(data):
            data[project_loop.COUNCIL_HELD] = [{"topic": tid, "key": "job-council-1", "council_id": "mc-1"}]
            data[project_loop.RETRY_HELD] = [{"topic": tid, "key": "job-retry-1", "job_id": 9}]

        src = projects.update(self.state, src["id"], seed_held)
        req = SimpleNamespace(id="branch-p2", job_key="jk-p2", args={})
        with mock.patch("covey.app.butler_topics.find_topic", return_value=("T2", SimpleNamespace(topic_id=tid))):
            ans = proj_mgr.branch(req, src["id"], src, {"title": "承接回执专项", "goal": "目标", "topics": ["T2"]})
        self.assertTrue(ans["ok"], ans)
        new_pid = ans["data"]["project_id"]
        src_after = projects.read_record(self.state, src["id"])
        dst_after = projects.read_record(self.state, new_pid)
        self.assertFalse(src_after.get(project_loop.COUNCIL_HELD))
        self.assertFalse(src_after.get(project_loop.RETRY_HELD))
        self.assertEqual([r["key"] for r in dst_after.get(project_loop.COUNCIL_HELD) or ()], ["job-council-1"])
        self.assertEqual([r["key"] for r in dst_after.get(project_loop.RETRY_HELD) or ()], ["job-retry-1"])

    def test_p3_real_git_timeout_cleans_locked_worktree_and_branch(self):
        # Configure a real slow smudge filter so `git worktree add` genuinely times out (SIGKILL -> locked initializing).
        (self.repo / ".gitattributes").write_text("slow.dat filter=slow\n", encoding="utf-8")
        (self.repo / "slow.dat").write_text("payload\n", encoding="utf-8")
        _git(self.repo, "add", ".gitattributes", "slow.dat")
        _git(self.repo, "commit", "-m", "add slow file")
        _git(self.repo, "config", "filter.slow.smudge", "sleep 4; cat")
        _git(self.repo, "config", "filter.slow.clean", "cat")

        os.environ["COVEY_AUTO_WORKTREE"] = "1"
        other_tid = "3" * 32
        write_json(topic_file(self.state, other_tid), {"topic_id": other_tid, "chat_id": CHAT, "workdir": str(self.repo)})
        upsert_job_record(self.state, "job-busy-p3", job_id=301, topic_id=other_tid, chat_id=CHAT,
                          status="running", workdir=str(self.repo), kind="chat")

        req = SimpleNamespace(id="req-real-timeout", job_key="jk-real-timeout", args={
            "title": "真超时清理测试", "prompt": "改代码", "workspace": "repo", "why": "test",
        })
        # Do NOT mock remove_topic_worktree: verify real --force --force cleans locked initializing worktree + branch.
        with mock.patch("covey.core.workspaces.worktree_root", return_value=self.wt_root), \
             mock.patch.object(butler_topics, "AUTO_WORKTREE_GIT_TIMEOUT", 1):
            ans = butler_topics.topic_start(self.env, req)
        self.assertFalse(ans["ok"])
        self.assertIn("不会回退原目录", ans["text"])
        wt_list = _git(self.repo, "worktree", "list", "--porcelain")
        self.assertNotIn("locked", wt_list)
        self.assertNotIn(str(self.wt_root), wt_list)
        self.assertEqual(_git(self.repo, "branch", "--list", "bridge/*"), "")

    def test_p4_worktree_created_then_send_root_fails_appears_in_orphan_inventory(self):
        os.environ["COVEY_AUTO_WORKTREE"] = "1"
        other_tid = "4" * 32
        write_json(topic_file(self.state, other_tid), {"topic_id": other_tid, "chat_id": CHAT, "workdir": str(self.repo)})
        upsert_job_record(self.state, "job-busy-p4", job_id=302, topic_id=other_tid, chat_id=CHAT,
                          status="running", workdir=str(self.repo), kind="chat")

        req = SimpleNamespace(id="req-send-fail", job_key="jk-send-fail", args={
            "title": "发卡失败孤儿测试", "prompt": "改代码", "workspace": "repo", "why": "test",
        })
        with mock.patch("covey.core.workspaces.worktree_root", return_value=self.wt_root), \
             mock.patch.object(butler_topics, "send_root", return_value=False):
            ans = butler_topics.topic_start(self.env, req)
        self.assertFalse(ans["ok"])
        # Advance now by 2 hours so the >1h orphan grace period passes.
        report = inspect_managed_worktrees(self.state, idle_days=7, now=time.time() + 7200)
        self.assertEqual(len(report["orphans"]), 1)
        self.assertTrue(Path(report["orphans"][0]["dest"]).is_dir())

    def test_tidy_apply_split_success_and_merge_blocked_keeps_source_active(self):
        self.env = dataclasses.replace(self.env, projects=Projects(self.env))
        src = projects.new_record(chat_id=CHAT, name="待拆专项", goal="目标", workspace="repo")
        src, _ = projects.create(self.state, src)
        t1, t2 = "5" * 31 + "a", "5" * 31 + "b"
        for tid in (t1, t2):
            write_json(topic_file(self.state, tid), {"topic_id": tid, "chat_id": CHAT, "workspace_name": "repo"})
            set_topic_project(self.state, tid, src["id"], projects.MEMBER)
            projects.add_member(self.state, src["id"], tid)

        applier = Applier(self.env.runtime, self.env.messenger, self.env.voice, self.env)
        ctx = SimpleNamespace(state_dir=self.state, profile=self.env.profile)
        ok, words = applier.apply(ctx, CHAT, {
            "id": "p-split-ok", "kind": "split", "project": src["id"], "name": "拆出的新专项", "topics": [t1, t2],
        })
        self.assertTrue(ok, words)
        self.assertIn("已拆出专项", words)
        self.assertEqual(projects.read_record(self.state, src["id"])["threads"], [])
        new_pid = projects.topic_project(self.state, t1).id
        self.assertEqual(projects.topic_project(self.state, t2).id, new_pid)
        self.assertNotEqual(new_pid, src["id"])
        self.assertEqual(set(projects.read_record(self.state, new_pid)["threads"]), {t1, t2})

        # Blocked merge: expired target must NOT end source project or claim success.
        expired_dst = projects.new_record(chat_id=CHAT, name="已过期目标", goal="目标")
        expired_dst["expired"] = True
        expired_dst, _ = projects.create(self.state, expired_dst)
        ok_m, msg_m = applier.apply(ctx, CHAT, {
            "id": "p-merge-blocked", "kind": "merge", "project": expired_dst["id"],
            "projects": [expired_dst["id"], new_pid],
        })
        self.assertFalse(ok_m)
        self.assertIn("合并受阻", msg_m)
        self.assertEqual(projects.read_record(self.state, new_pid)["state"], projects.ACTIVE)
        self.assertEqual(set(projects.read_record(self.state, new_pid)["threads"]), {t1, t2})

    def test_repo_peers_mixed_checkout_names_exact_same_dir_writer_and_excludes_collab_consult(self):
        wt_plan = plan_topic_worktree(self.repo, "6" * 16, root=self.wt_root, base_commit=self.main_sha, suffix="mix1")
        wt_dir, _ = add_topic_worktree(wt_plan, timeout=30)

        wt_tid = "6" * 31 + "a"
        same_tid = "6" * 31 + "b"
        consult_tid = "6" * 31 + "c"
        write_json(topic_file(self.state, wt_tid), {"topic_id": wt_tid, "origin": {"title": "独立树任务"}})
        write_json(topic_file(self.state, same_tid), {"topic_id": same_tid, "origin": {"title": "同目录写任务"}})
        write_json(topic_file(self.state, consult_tid), {"topic_id": consult_tid, "origin": {"title": "只读咨询任务"}})

        # Topic A runs in a separate worktree; Topic B is waiting_user in main checkout; Topic C is a collab consult turn.
        upsert_job_record(self.state, "job-wt", job_id=401, topic_id=wt_tid, chat_id=CHAT,
                          status="running", workdir=str(wt_dir), kind="chat")
        upsert_job_record(self.state, "job-same", job_id=402, topic_id=same_tid, chat_id=CHAT,
                          status="waiting_user", workdir=str(self.repo), kind="chat")
        upsert_job_record(self.state, "job-consult", job_id=403, topic_id=consult_tid, chat_id=CHAT,
                          status="running", workdir=str(self.repo), kind="chat",
                          turn_source={"kind": "collab", "version": 1})

        writers = repo_peers.active_checkout_writers(self.state, str(self.repo))
        self.assertEqual([w["topic_id"] for w in writers], [same_tid])

        ctx = SimpleNamespace(state_dir=self.state, topic_id="7" * 32, workdir=str(self.repo), device=None)
        job = SimpleNamespace(topic_id="7" * 32, chat_id=CHAT, read_only=False)
        line = repo_peers.note(ctx, job)
        self.assertTrue(line.startswith("同一个仓库里还有话题在做："))
        self.assertIn("同目录写任务", line)
        self.assertIn("正在同一个物理目录写入", line)
        # Ensure the same-dir callout names Topic B and does NOT misattribute Topic A.
        same_part = line.split("正在同一个物理目录写入", 1)[0].split("其中 ", 1)[1]
        self.assertIn("同目录写任务", same_part)
        self.assertNotIn("独立树任务", same_part)
        self.assertLessEqual(line.count("《"), repo_peers.SHOWN)

    def test_p3_large_repo_mid_checkout_timeout_kills_process_group_leaving_no_residue(self):
        # Build a real 25,000-file repository via git plumbing (fast to create, slow multi-worker checkout).
        big_repo = self.base / "big-repo"
        big_repo.mkdir()
        _git(big_repo, "init", "-b", "main")
        _git(big_repo, "config", "user.email", "test@example.com")
        _git(big_repo, "config", "user.name", "Test User")
        blob_sha = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"], cwd=big_repo,
            input="hello world\n", text=True, capture_output=True, check=True,
        ).stdout.strip()
        index_lines = "".join(f"100644 {blob_sha}\td{i // 250:03d}/f{i:05d}.txt\n" for i in range(25000))
        subprocess.run(
            ["git", "update-index", "--index-info"], cwd=big_repo,
            input=index_lines, text=True, capture_output=True, check=True,
        )
        tree_sha = _git(big_repo, "write-tree")
        commit_sha = _git(big_repo, "commit-tree", tree_sha, "-m", "25k files")
        _git(big_repo, "update-ref", "refs/heads/main", commit_sha)

        write_json(config_path(self.state), {"default": "big", "workspaces": {"big": str(big_repo)}})
        os.environ["COVEY_AUTO_WORKTREE"] = "1"
        busy_tid = "7" * 31 + "a"
        write_json(topic_file(self.state, busy_tid), {"topic_id": busy_tid, "chat_id": CHAT, "workdir": str(big_repo)})
        upsert_job_record(self.state, "job-busy-big", job_id=501, topic_id=busy_tid, chat_id=CHAT,
                          status="running", workdir=str(big_repo), kind="chat")

        timeouts = 0
        for idx in range(4):
            req = SimpleNamespace(id=f"req-big-timeout-{idx}", job_key=f"jk-big-{idx}", args={
                "title": f"大仓超时{idx}", "prompt": "改代码", "workspace": "big", "why": "test",
            })
            with mock.patch("covey.core.workspaces.worktree_root", return_value=self.wt_root), \
                 mock.patch.object(butler_topics, "AUTO_WORKTREE_GIT_TIMEOUT", 0.08):
                ans = butler_topics.topic_start(self.env, req)
            if not ans["ok"]:
                timeouts += 1
                self.assertIn("已清理残留", ans["text"])
        self.assertGreaterEqual(timeouts, 1, "expected at least one mid-checkout timeout on 25k-file repo")
        # Give any stray child a brief moment if process-group kill had failed; none should exist or recreate dirs.
        time.sleep(0.2)
        leftover_dirs = list(self.wt_root.iterdir()) if self.wt_root.exists() else []
        self.assertEqual(leftover_dirs, [])
        self.assertNotIn(str(self.wt_root), _git(big_repo, "worktree", "list", "--porcelain"))
        self.assertEqual(_git(big_repo, "branch", "--list", "bridge/*"), "")

    def test_p3_cleanup_leftover_keeps_worktree_planned_and_reports_honestly(self):
        os.environ["COVEY_AUTO_WORKTREE"] = "1"
        busy_tid = "7" * 31 + "b"
        write_json(topic_file(self.state, busy_tid), {"topic_id": busy_tid, "chat_id": CHAT, "workdir": str(self.repo)})
        upsert_job_record(self.state, "job-busy-left", job_id=502, topic_id=busy_tid, chat_id=CHAT,
                          status="running", workdir=str(self.repo), kind="chat")

        def fail_leaving_dir(wt_plan, **_kw):
            Path(wt_plan["dest"]).mkdir(parents=True, exist_ok=True)
            (Path(wt_plan["dest"]) / "partial.txt").write_text("partial\n", encoding="utf-8")
            raise ValueError("创建 worktree 失败：模拟中断")

        req = SimpleNamespace(id="req-leftover", job_key="jk-leftover", args={
            "title": "残留目录如实报告", "prompt": "改代码", "workspace": "repo", "why": "test",
        })
        with mock.patch("covey.core.workspaces.worktree_root", return_value=self.wt_root), \
             mock.patch("covey.app.butler_topics.add_topic_worktree", side_effect=fail_leaving_dir), \
             mock.patch("covey.app.butler_topics.remove_topic_worktree"):  # Simulate cleanup failing to remove dir.
            ans = butler_topics.topic_start(self.env, req)
        self.assertFalse(ans["ok"])
        self.assertIn("未清干净", ans["text"])
        self.assertNotIn("已清理残留", ans["text"])
        report = inspect_managed_worktrees(self.state, idle_days=7, now=time.time() + 7200)
        self.assertEqual(len(report["orphans"]), 1)
        self.assertTrue(Path(report["orphans"][0]["dest"]).is_dir())

    def test_head_trunk_fallback_does_not_mark_unmerged_worktree_reclaimable(self):
        # Repo whose only branch is "develop" (none of origin/HEAD, origin/main, main, master), so trunk falls back to HEAD.
        # Commit on a new branch inside the worktree while recorded branch stays at dev_sha, so only HEAD check catches it.
        dev_repo, dev_sha = _init_repo(self.base / "dev-only-repo", branch="develop")
        wt_plan = plan_topic_worktree(dev_repo, "8" * 16, root=self.wt_root, base_commit=dev_sha, suffix="dev1")
        wt_dir, branch = add_topic_worktree(wt_plan, timeout=30)
        _git(wt_dir, "checkout", "-b", "custom-dev")
        (wt_dir / "feature.txt").write_text("unmerged\n", encoding="utf-8")
        _git(wt_dir, "add", "feature.txt")
        _git(wt_dir, "commit", "-m", "unmerged feature")

        old_ts = time.time() - 10 * 86400
        tid = "8" * 31 + "c"
        write_json(topic_file(self.state, tid), {
            "topic_id": tid, "workdir": str(wt_dir), "origin": {"at": old_ts},
            "worktree": {
                "managed": True, "top": wt_plan["top"], "dest": wt_plan["dest"],
                "branch": branch, "base_commit": dev_sha, "created_at": old_ts,
            },
        })
        report = inspect_managed_worktrees(self.state, idle_days=7)
        self.assertEqual(report["reclaimable"], [])
        kept = {item["dest"]: item["reason"] for item in report["kept"]}
        self.assertIn("未合入", kept[str(Path(wt_plan["dest"]).resolve())])

    def test_tidy_apply_merge_drops_stale_member_and_completes_cleanly(self):
        kept = projects.new_record(chat_id=CHAT, name="合并目标", goal="目标1", workspace="repo")
        kept, _ = projects.create(self.state, kept)
        gone = projects.new_record(chat_id=CHAT, name="含失效成员源专项", goal="目标2", workspace="repo")
        gone, _ = projects.create(self.state, gone)
        valid_tid = "9" * 31 + "a"
        stale_tid = "9" * 31 + "b"
        write_json(topic_file(self.state, valid_tid), {"topic_id": valid_tid, "chat_id": CHAT, "workspace_name": "repo"})
        set_topic_project(self.state, valid_tid, gone["id"], projects.MEMBER)
        projects.add_member(self.state, gone["id"], valid_tid)
        # stale_tid is listed in gone.threads, but its topic.json no longer belongs to gone.
        write_json(topic_file(self.state, stale_tid), {"topic_id": stale_tid, "chat_id": CHAT, "workspace_name": "repo"})
        projects.add_member(self.state, gone["id"], stale_tid)

        applier = Applier(self.env.runtime, self.env.messenger, self.env.voice, self.env)
        ctx = SimpleNamespace(state_dir=self.state, profile=self.env.profile)
        ok, words = applier.apply(ctx, CHAT, {
            "id": "p-merge-stale", "kind": "merge", "project": kept["id"], "projects": [kept["id"], gone["id"]],
        })
        self.assertTrue(ok, words)
        self.assertEqual(projects.topic_project(self.state, valid_tid).id, kept["id"])
        self.assertIn(valid_tid, projects.read_record(self.state, kept["id"])["threads"])
        self.assertNotIn(stale_tid, projects.read_record(self.state, kept["id"])["threads"])
        gone_after = projects.read_record(self.state, gone["id"])
        self.assertEqual(gone_after["state"], projects.CANCELLED)
        self.assertEqual(gone_after["threads"], [])

    def test_t159_b1_preexisting_dest_and_branch_are_never_deleted_on_conflict(self):
        from covey.core.workspaces import WorktreeConflictError, worktree_branch_exists

        # Pre-create both a user directory with valuable data and a local branch with the colliding name.
        existing_dest = self.wt_root / "preexisting-dir"
        existing_dest.mkdir(parents=True, exist_ok=True)
        precious = existing_dest / "precious.txt"
        precious.write_text("DO NOT DELETE\n", encoding="utf-8")
        existing_branch = "bridge/preexisting-branch"
        _git(self.repo, "branch", existing_branch, self.main_sha)

        colliding_plan = {
            "top": str(self.repo), "dest": str(existing_dest),
            "branch": existing_branch, "subdir": ".", "base_commit": self.main_sha,
        }
        with self.assertRaises(WorktreeConflictError):
            add_topic_worktree(colliding_plan, timeout=30)
        self.assertTrue(precious.exists() and precious.read_text(encoding="utf-8") == "DO NOT DELETE\n")
        self.assertTrue(worktree_branch_exists(self.repo, existing_branch))

        os.environ["COVEY_AUTO_WORKTREE"] = "1"
        busy_tid = "a" * 31 + "1"
        write_json(topic_file(self.state, busy_tid), {"topic_id": busy_tid, "chat_id": CHAT, "workdir": str(self.repo)})
        upsert_job_record(self.state, "job-busy-b1", job_id=601, topic_id=busy_tid, chat_id=CHAT,
                          status="running", workdir=str(self.repo), kind="chat")

        req = SimpleNamespace(id="req-b1-conflict", job_key="jk-b1", args={
            "title": "撞名不误删", "prompt": "改代码", "workspace": "repo", "why": "test",
        })
        default_app = self.app.topics.apps[self.app.topics.default]
        with mock.patch("covey.app.butler_topics.plan_topic_worktree", return_value=colliding_plan), \
             mock.patch.object(default_app.submission, "enqueue_chat_job") as spy:
            ans = butler_topics.topic_start(self.env, req)
        self.assertFalse(ans["ok"])
        self.assertTrue(precious.exists() and precious.read_text(encoding="utf-8") == "DO NOT DELETE\n")
        self.assertTrue(worktree_branch_exists(self.repo, existing_branch))
        spy.assert_not_called()

    def test_t159_b2_mkdir_oserror_and_replay_never_fall_back_to_occupied_direct_dir(self):
        os.environ["COVEY_AUTO_WORKTREE"] = "1"
        busy_tid = "a" * 31 + "2"
        write_json(topic_file(self.state, busy_tid), {"topic_id": busy_tid, "chat_id": CHAT, "workdir": str(self.repo)})
        upsert_job_record(self.state, "job-busy-b2", job_id=602, topic_id=busy_tid, chat_id=CHAT,
                          status="running", workdir=str(self.repo), kind="chat")

        # Make worktree_root a regular file so dest.parent.mkdir(...) genuinely raises FileExistsError (OSError).
        bad_root = self.base / "not-a-directory"
        bad_root.write_text("file blocking mkdir\n", encoding="utf-8")

        req = SimpleNamespace(id="req-b2-replay", job_key="jk-b2", args={
            "title": "mkdir失败重放", "prompt": "改代码", "workspace": "repo", "why": "test",
        })
        default_app = self.app.topics.apps[self.app.topics.default]
        with mock.patch("covey.core.workspaces.worktree_root", return_value=bad_root), \
             mock.patch.object(default_app.submission, "enqueue_chat_job") as spy:
            first = butler_topics.topic_start(self.env, req)
            self.assertFalse(first["ok"])
            self.assertIn("不会回退原目录", first["text"])
            # Replay the exact same request: MUST NOT bypass isolation and start in the occupied direct checkout.
            replay = butler_topics.topic_start(self.env, req)
            self.assertFalse(replay["ok"])
            self.assertIn("不会回退原目录", replay["text"])
            spy.assert_not_called()

    def test_t159_b3_merge_resumes_half_moved_member_into_kept_without_losing_membership(self):
        from covey.app import project_loop

        kept = projects.new_record(chat_id=CHAT, name="保留目标", goal="目标1", workspace="repo")
        kept, _ = projects.create(self.state, kept)
        gone = projects.new_record(chat_id=CHAT, name="半途中断源专项", goal="目标2", workspace="repo")
        gone, _ = projects.create(self.state, gone)
        tid = "a" * 31 + "3"
        write_json(topic_file(self.state, tid), {"topic_id": tid, "chat_id": CHAT, "workspace_name": "repo"})
        set_topic_project(self.state, tid, gone["id"], projects.MEMBER)
        projects.add_member(self.state, gone["id"], tid)
        projects.update(self.state, gone["id"], lambda d: d.update({
            project_loop.COUNCIL_HELD: [{"topic": tid, "key": "job-mc-b3", "council_id": "mc-b3"}],
        }))

        applier = Applier(self.env.runtime, self.env.messenger, self.env.voice, self.env)
        ctx = SimpleNamespace(state_dir=self.state, profile=self.env.profile)
        proposal = {"id": "p-merge-b3", "kind": "merge", "project": kept["id"], "projects": [kept["id"], gone["id"]]}

        # Interrupt the first merge right after topic.json switches to kept, before kept.threads is written.
        real_add = projects.add_member
        calls = {"n": 0}

        def fail_once(state_dir, pid, topic, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("simulated crash mid-merge")
            return real_add(state_dir, pid, topic, **kw)

        with mock.patch("covey.core.projects.add_member", side_effect=fail_once):
            with self.assertRaises(OSError):
                applier.apply(ctx, CHAT, proposal)

        # Confirm half-moved state: topic.json points to kept, but neither kept.threads nor gone.threads finished.
        self.assertEqual(projects.topic_project(self.state, tid).id, kept["id"])
        self.assertNotIn(tid, projects.read_record(self.state, kept["id"])["threads"])
        self.assertIn(tid, projects.read_record(self.state, gone["id"])["threads"])

        # Retrying merge must resume via move_topic instead of dropping tid as stale.
        ok, words = applier.apply(ctx, CHAT, proposal)
        self.assertTrue(ok, words)
        kept_after = projects.read_record(self.state, kept["id"])
        gone_after = projects.read_record(self.state, gone["id"])
        self.assertIn(tid, kept_after["threads"])
        self.assertEqual([r["key"] for r in kept_after.get(project_loop.COUNCIL_HELD) or ()], ["job-mc-b3"])
        self.assertEqual(gone_after["threads"], [])
        self.assertEqual(gone_after["state"], projects.CANCELLED)

    def test_t159_b4_active_writers_and_managed_worktrees_not_masked_by_100_waiting_records(self):
        other_repo, _ = _init_repo(self.base / "other-noise-repo", branch="main")
        wt_plan = plan_topic_worktree(self.repo, "b" * 16, root=self.wt_root, base_commit=self.main_sha, suffix="b4wt")
        wt_dir, wt_branch = add_topic_worktree(wt_plan, timeout=30)

        # Target repo has an older running write task on main checkout and one on a managed worktree.
        main_tid = "b" * 31 + "1"
        wt_tid = "b" * 31 + "2"
        write_json(topic_file(self.state, main_tid), {"topic_id": main_tid, "chat_id": CHAT, "workdir": str(self.repo)})
        write_json(topic_file(self.state, wt_tid), {
            "topic_id": wt_tid, "chat_id": CHAT, "workdir": str(wt_dir),
            "worktree": {"managed": True, "top": str(self.repo), "dest": wt_plan["dest"], "branch": wt_branch},
        })
        now = time.time()
        old_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 600))
        new_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5))
        upsert_job_record(self.state, "job-target-main", job_id=10, topic_id=main_tid, chat_id=CHAT,
                          status="running", workdir=str(self.repo), kind="chat", updated_at=old_iso)
        upsert_job_record(self.state, "job-target-wt", job_id=11, topic_id=wt_tid, chat_id=CHAT,
                          status="running", workdir=str(wt_dir), kind="chat", updated_at=old_iso)

        # Flood another directory with 110 newer waiting_user records (> old [:SEEN * 2] = 100 cutoff).
        for idx in range(110):
            ntid = f"c{idx:031x}"
            write_json(topic_file(self.state, ntid), {"topic_id": ntid, "chat_id": CHAT, "workdir": str(other_repo)})
            upsert_job_record(self.state, f"job-noise-{idx:03d}", job_id=1000 + idx, topic_id=ntid, chat_id=CHAT,
                              status="waiting_user", workdir=str(other_repo), kind="chat", updated_at=new_iso)

        repo_git, main_top = repo_peers.repo_location(self.repo)
        writers = repo_peers.active_checkout_writers(self.state, main_top, now=now)
        managed = repo_peers.active_managed_worktrees(self.state, repo_git, now=now)
        self.assertEqual([w["topic_id"] for w in writers], [main_tid])
        self.assertEqual([m["topic_id"] for m in managed], [wt_tid])


if __name__ == "__main__":
    unittest.main()
