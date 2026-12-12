"""Who is changing what right now (core/occupancy.py) and its readers: a topic's turn line and the butler's topic_start
(app/launch/repo_peers.py), ``covey repo use --write`` (core/repomap.py: soft for a worktree repository, refused for an
in-place one unless ``--force-concurrent``), the device channel's one change at a time (core/device_access.py G8) and the
lead's state pack (app/project/project_lead.py). Real git in throwaway repositories; no device but the local one."""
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

from support.git import commit_all, init_git_repo, run_git
from support.records import write_job, write_topic
from test_device_access import TOPIC as DEVICE_TOPIC
from test_device_access import ChannelCase
from test_project_lead import CHAT as LEAD_CHAT
from test_project_lead import Case as LeadCase

from covey.app.launch import repo_peers
from covey.app.project import project_lead
from covey.core import device_access as access
from covey.core import repomap, topic_repos

try:  # ``test_map.py prove`` runs these on the code before core/occupancy.py: the old entry points' tests fail on asserts.
    from covey.core import occupancy
except ImportError:
    occupancy = None
from covey.core.run_dir import DEVICES, run_dir
from covey.core.state import write_json
from covey.core.task_processes import TASK_DIR_ENV

MINE, PEER, OLD = "a1" * 16, "b2" * 16, "c3" * 16


def make_repo(root: Path) -> Path:
    """A repository on ``main`` whose ``origin/main`` (and ``origin/HEAD``) is its first commit, as a fetched clone's."""
    root.mkdir(parents=True)
    init_git_repo(root)
    (root / "AGENTS.md").write_text("# 规范\n", encoding="utf-8")
    (root / "app.py").write_text("print('old')\n", encoding="utf-8")
    (root / "lib.py").write_text("X = 1\n", encoding="utf-8")
    commit_all(root)
    run_git(root, "branch", "-M", "main")
    run_git(root, "update-ref", "refs/remotes/origin/main", "main")
    run_git(root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    return root


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data, self.state, self.home = self.root / "data", self.root / "state", self.root / "home"
        for folder in (self.data, self.state, self.home):
            folder.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("COVEY_", "LARK_BRIDGE_"))}
        patcher = mock.patch.dict(os.environ, {**env, "COVEY_DATA_HOME": str(self.data)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        topic_repos.cache.clear()
        if occupancy is not None:
            occupancy._cache.clear()
            self.addCleanup(occupancy._cache.clear)
            wait = mock.patch.object(occupancy, "BRIDGE_WAIT", 60.0)  # A slow disk's git is waited for in a test.
            wait.start()
            self.addCleanup(wait.stop)
        self.repo = make_repo(self.home / "core")
        repomap.write(self.state, [repomap.Repo(name="core", path=str(self.repo))])
        self.worktrees = self.data / "worktrees"

    def topic(self, topic_id, number, title, **fields):
        write_topic(self.state, topic_id=topic_id, topic_number=number, origin={"title": title}, chat_id="oc_chat",
                    workdir=str(self.home), **fields)

    def job(self, topic_id, key, *, status="running", **fields):
        write_job(self.state, key, topic_id=topic_id, chat_id="oc_chat", job_id=abs(hash(key)) % 100000, kind="chat",
                  status=status, workdir=str(self.home), **fields)
        task = run_dir(self.state, key)
        task.mkdir(parents=True, exist_ok=True)
        return task

    def worktree(self, number, topic_id) -> Path:
        made = repomap.worktree_for(repomap.read(self.state)[0], number, topic_id, root=self.worktrees)
        return Path(made["worktree"])

    def request(self, task, tree, *, path=None, device=""):
        """What ``covey repo use --write`` writes into a running task's repos.json (a turn not settled yet)."""
        topic_repos.add_request(task, {"at": time.time(), "name": "core", "path": str(path or self.repo), "mode": "write",
                                       "worktree": str(tree), "branch": "", "base": "origin/main@0000", "base_oid": "",
                                       **({"device": device} if device else {})})

    def mine_entry(self, tree, **more):
        return {"name": "core", "path": str(self.repo), "mode": "write", "worktree": str(tree), "base": "origin/main@0000",
                **more}


class SnapshotTest(Case):
    def test_a_first_turn_s_request_counts_before_the_topic_record_has_it(self):
        # Blind spot: a topic's first turn ran `covey repo use --write`; its topic.json has no repos until the turn settles.
        self.topic(PEER, 12, "修登录")
        tree = self.worktree(12, PEER)
        self.request(self.job(PEER, "om_peer"), tree)
        snap = occupancy.snapshot(self.state)
        (write,) = snap.writes
        self.assertEqual((write.label, write.name, write.worktree, write.place, write.status),
                         ("T12", "core", str(tree), str(self.repo / ".git"), "running"))
        self.assertFalse(write.in_place)
        self.assertEqual(occupancy.summary(snap), "活跃写仓与远端占用（运行中的话题）：core ← T12")

    def test_ended_stale_and_butler_records_are_not_writing(self):
        self.topic(PEER, 12, "修登录", repos=[self.mine_entry(self.root / "wt")])
        self.job(PEER, "om_peer", status="done")
        self.assertEqual(occupancy.snapshot(self.state).writes, ())
        self.job(PEER, "om_peer2")
        later = time.time() + occupancy.WINDOW + 60
        self.assertEqual(occupancy.snapshot(self.state, now=later).writes, ())
        self.assertEqual(len(occupancy.snapshot(self.state).writes), 1)

    def test_what_a_branch_changes_leaves_out_what_the_upstream_already_has(self):
        tree = self.worktree(12, PEER)
        (tree / "app.py").write_text("print('new')\n")
        (tree / "new.py").write_text("x = 1\n")
        found = occupancy.changed({str(tree): "origin/main@0000"}, wait=60)[str(tree)]
        self.assertEqual((found.files, found.total), (("app.py", "new.py"), 2))
        (tree / "new.py").unlink()
        commit_all(tree, "改 app")
        run_git(self.repo, "cherry-pick", run_git(tree, "rev-parse", "HEAD").strip())  # Landed: cherry-picked, a new commit.
        (self.repo / "app.py").write_text("print('new')\nprint('more')\n")
        commit_all(self.repo, "main 接着改 app")  # Main moved on in the same file: the landed one is still landed.
        run_git(self.repo, "update-ref", "refs/remotes/origin/main", "main")
        occupancy._cache.clear()
        self.assertEqual(occupancy.changed({str(tree): ""}, wait=60)[str(tree)].total, 0)
        (tree / "lib.py").write_text("X = 9\n")
        commit_all(tree, "改 lib")  # Not landed: counted.
        occupancy._cache.clear()
        found = occupancy.changed({str(tree): ""}, wait=60)[str(tree)]
        self.assertEqual((found.files, found.total), (("lib.py",), 1))
        self.assertEqual(occupancy.Changed(tuple(f"f{n}.py" for n in range(7)), 7).shown(),
                         "f0.py、f1.py、f2.py、f3.py、f4.py 等 7 个文件")

    def test_a_device_change_of_a_running_topic_is_in_the_snapshot(self):
        # Blind spot: devices were skipped altogether.
        self.topic(PEER, 12, "热升机器")
        task = self.job(PEER, "om_peer")
        rows = [{"at": time.time() - 120, "device": "box", "op": "run", "command": "ls"},
                {"at": time.time() - 60, "device": "box", "op": "run", "command": "systemctl restart svc",
                 "change": "systemctl restart（停、重启或关掉服务）"},
                {"at": time.time(), "device": "box", "op": "run", "refused": "不让", "change": "rm（删文件）"}]
        (task / DEVICES).write_text("".join(json.dumps(row) + "\n" for row in rows))
        snap = occupancy.snapshot(self.state)
        (change,) = snap.devices
        self.assertEqual((change.label, change.alias, change.command), ("T12", "box", "systemctl restart svc"))
        self.assertIn("设备 box ← T12（systemctl restart，1 分钟前）", occupancy.summary(snap))
        self.assertEqual(occupancy.device_changes(self.state, "box", mine=PEER), [])
        self.assertEqual(occupancy.device_changes(self.state, "box", now=time.time() + occupancy.DEVICE_WINDOW + 60), [])


class NoteTest(Case):
    def ctx(self):
        return SimpleNamespace(state_dir=self.state, topic_id=MINE, workdir=self.home, device="")

    def note(self):
        return repo_peers.note(self.ctx(), SimpleNamespace(topic_id=MINE, chat_id="oc_chat", read_only=False))

    def test_the_turn_line_names_the_files_unmerged_branches_and_a_clash(self):
        mine = self.worktree(7, MINE)
        self.topic(MINE, 7, "改启动", repos=[self.mine_entry(mine)])
        peer = self.worktree(12, PEER)
        self.topic(PEER, 12, "修登录")
        self.request(self.job(PEER, "om_peer"), peer)  # Its first turn: only the run's repos.json says so.
        old = self.worktree(20, OLD)
        (old / "lib.py").write_text("X = 2\n")
        commit_all(old, "lib")  # A topic not running any more, its branch not merged.
        (peer / "app.py").write_text("print('peer')\n")
        (mine / "app.py").write_text("print('mine')\n")
        line = self.note()
        self.assertTrue(line.startswith(f"同一个仓库里还有话题在做：T12《修登录》 也在改 core（worktree {peer}；改了 app.py）。"), line)
        self.assertIn("同仓还没合进主干的分支：T20（改了 lib.py）。", line)
        self.assertIn("【撞文件】你这边改的文件别的话题也在改：T12 也改了 app.py。", line)
        # The clash is checked against this topic's own worktree's base, then merged the repository's own way.
        self.assertTrue(line.endswith(repo_peers.CHECK.format(diff="（git diff origin/main...HEAD）")), line)
        self.assertNotIn("rebase", line)

    def test_a_clash_names_the_base_this_topics_worktree_was_made_from(self):
        # A repository whose main line is master (the extension): the line named origin/main whatever the base.
        mine = self.worktree(7, MINE)
        self.topic(MINE, 7, "改启动", repos=[self.mine_entry(mine, base="origin/master@1111")])
        peer = self.worktree(12, PEER)
        self.topic(PEER, 12, "修登录")
        self.request(self.job(PEER, "om_peer"), peer)
        (peer / "app.py").write_text("print('peer')\n")
        (mine / "app.py").write_text("print('mine')\n")
        line = self.note()
        self.assertIn("（git diff origin/master...HEAD）核对重叠的行", line)
        self.assertNotIn("origin/main", line)

    def test_a_repository_whose_landing_releases_this_machine_says_its_merge_is_a_deploy(self):
        """Merging could start the automatic release (scripts/land.py's hook) while the handoff said "merge, then stop
        and leave the deploy to the lead". Said only when this machine releases from that checkout and its clone has a
        land hook: a hook alone may run anything."""
        mine = self.worktree(7, MINE)
        self.topic(MINE, 7, "改启动", repos=[self.mine_entry(mine)])
        self.assertEqual(self.note(), "")
        (self.data / "auto-release").mkdir()
        write_json(self.data / "upgrade-stage.json", {"repos": {"core": str(self.repo), "ext": ""}})
        self.assertEqual(self.note(), "")  # No hook in the clone.
        run_git(self.repo, "config", "covey.land-hook", "python3 /absolute/auto_release.py --commit {commit}")
        said = repo_peers.RELEASES.format(names="core")
        self.assertEqual(self.note(), said)
        self.assertIn("合入就等于部署", said)
        self.assertIn("不再自己部署", said)
        write_json(self.data / "upgrade-stage.json", {"repos": {"core": str(self.root / "elsewhere"), "ext": ""}})
        self.assertEqual(self.note(), "")  # A hook, but this machine releases from another checkout.
        write_json(self.data / "upgrade-stage.json", {"repos": {"core": str(self.repo), "ext": ""}})
        (self.data / "auto-release").rmdir()
        self.assertEqual(self.note(), "")  # No automatic release on this machine.

    def test_no_clash_no_loud_part_and_no_one_else_no_line(self):
        mine = self.worktree(7, MINE)
        self.topic(MINE, 7, "改启动", repos=[self.mine_entry(mine)])
        self.assertEqual(self.note(), "")
        peer = self.worktree(12, PEER)
        self.topic(PEER, 12, "修登录", repos=[self.mine_entry(peer)])
        self.job(PEER, "om_peer")
        (peer / "lib.py").write_text("X = 3\n")
        (mine / "app.py").write_text("print('mine')\n")
        line = self.note()
        self.assertIn("改了 lib.py", line)
        self.assertNotIn("撞文件", line)

    def test_a_topic_started_in_the_home_hears_of_a_like_one_without_naming_repos(self):
        # Blind spot: started in the home with no repos, the butler's 可能重复 compared nothing.
        self.topic(PEER, 12, "查昨晚的失败日志", repos=[self.mine_entry(self.root / "wt")])
        self.job(PEER, "om_peer")
        self.topic(MINE, 7, "查失败日志")
        self.assertEqual(repo_peers.duplicates(self.state, MINE, self.home, "查失败日志"), ["T12《查昨晚的失败日志》（在改 core）"])
        self.assertEqual(repo_peers.duplicates(self.state, MINE, self.home, "部署网关"), [])
        self.assertEqual(repo_peers.writing(self.state, MINE, self.home), [])  # Names no repository: nothing shared.
        write_topic(self.state, topic_id=MINE, topic_number=7, repos=[{"name": "core", "path": str(self.repo), "mode": "write"}])
        self.assertEqual(repo_peers.writing(self.state, MINE, self.home), [("T12《查昨晚的失败日志》", "T12《查昨晚的失败日志》（core）")])


class UseWriteTest(Case):
    def setUp(self):
        super().setUp()
        self.topic(MINE, 7, "改启动")
        self.task = self.job(MINE, "om_mine")
        os.environ.update(COVEY_STATE=str(self.state), COVEY_HOME=str(self.home), COVEY_TOPIC=MINE,
                          **{TASK_DIR_ENV: str(self.task)})

    def run_main(self, *argv) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = repomap.main(list(argv))
        return code, out.getvalue()

    def test_a_worktree_repository_lists_the_others_and_is_never_refused(self):
        # Blind spot: a topic started in the home learned of the others only after its turn (`use` said nothing).
        peer = self.worktree(12, PEER)
        self.topic(PEER, 12, "修登录")
        self.request(self.job(PEER, "om_peer"), peer)
        (peer / "app.py").write_text("print('peer')\n")
        code, out = self.run_main("use", "core", "--write")
        self.assertEqual(code, 0, out)
        self.assertIn("同仓还有话题在改（只提醒，不拦；不同目标照常并行）：", out)
        self.assertIn("- T12《修登录》 · 运行中 · 改了 app.py", out)
        self.assertNotIn("撞文件", out)
        mine = self.worktrees / f"T7-{MINE[:8]}" / "core"
        self.assertTrue((mine / ".git").is_file())  # Made all the same.
        (mine / "app.py").write_text("print('mine')\n")
        if occupancy is not None:
            occupancy._cache.clear()
        code, out = self.run_main("use", "core", "--write")
        self.assertEqual(code, 0, out)
        self.assertIn("【撞文件】你这边改的文件别的话题也在改：T12（app.py）", out)
        code, out = self.run_main("--json", "use", "core", "--write")
        (row,) = json.loads(out)["peers"]
        self.assertEqual((row["label"], row["status"], row["files"], row["total"], row["overlap"]),
                         ("T12", "running", ["app.py"], 1, ["app.py"]))

    def test_an_in_place_directory_another_running_topic_writes_is_refused_unless_forced(self):
        repomap.write(self.state, [repomap.Repo(name="core", path=str(self.repo), write_mode="inplace")])
        self.topic(PEER, 12, "改配置")
        self.request(self.job(PEER, "om_peer"), self.repo)
        code, out = self.run_main("use", "core", "--write")
        self.assertEqual(code, 4, out)  # repomap.CONFLICT
        self.assertIn("T12《改配置》", out)
        self.assertIn("--force-concurrent", out)
        self.assertEqual(topic_repos.requests(self.task), [])  # Not recorded.
        code, out = self.run_main("use", "core", "--write", "--force-concurrent")
        self.assertEqual(code, 0, out)
        self.assertIn("已按 --force-concurrent 强开：T12《改配置》", out)
        self.assertEqual([item["mode"] for item in topic_repos.requests(self.task)], ["write"])
        self.assertEqual(self.run_main("use", "core")[0], 0)  # Reading is never held.

    def test_a_queued_a_worktree_or_an_earlier_turn_s_writer_does_not_hold_an_in_place_directory(self):
        # A refusal is a hard stop: only the turn under way counts, never what an earlier turn left in topic.json.
        repomap.write(self.state, [repomap.Repo(name="core", path=str(self.repo), write_mode="inplace")])
        self.topic(PEER, 12, "改配置")
        self.request(self.job(PEER, "om_peer", status="queued"), self.repo)
        self.topic(OLD, 20, "在 worktree 里改")
        self.request(self.job(OLD, "om_old"), self.root / "elsewhere")
        other = "d4" * 16  # Wrote it in earlier turns, runs something else now.
        self.topic(other, 21, "别的事", repos=[{"name": "core", "path": str(self.repo), "mode": "write", "source": "cli",
                                                 "worktree": str(self.repo), "first_at": time.time() - 3 * 86400}])
        self.job(other, "om_other")
        code, out = self.run_main("use", "core", "--write")
        self.assertEqual(code, 0, out)
        declared = "e5" * 16  # Named for it by the butler: it is about to write there.
        self.topic(declared, 22, "改同一份配置", repos=[{"name": "core", "path": str(self.repo), "mode": "write",
                                                        "source": "declared", "first_at": time.time()}])
        self.job(declared, "om_declared")
        self.assertEqual(self.run_main("use", "core", "--write")[0], 4)

    def test_a_device_path_written_in_place_by_another_is_refused_too(self):
        repomap.write(self.state, [repomap.Repo(name="cfg", path="box:/srv/cfg")])
        self.topic(PEER, 12, "改设备配置")
        self.request(self.job(PEER, "om_peer"), "", path="box:/srv/cfg", device="box")
        code, out = self.run_main("use", "cfg", "--write")
        self.assertEqual(code, 4, out)
        self.assertIn("T12《改设备配置》", out)


class DeviceTest(ChannelCase):
    def setUp(self):
        super().setUp()
        write_topic(self.state, topic_id=PEER, topic_number=12, origin={"title": "热升机器"}, chat_id="oc_chat")
        write_topic(self.state, topic_id=DEVICE_TOPIC, topic_number=7, chat_id="oc_chat")

    def peer_changed(self, alias="gpu1", status="running", key="om_peer-1"):
        write_job(self.state, key, topic_id=PEER, chat_id="oc_chat", job_id=abs(hash(key)) % 1000, kind="chat", status=status)
        row = {"at": time.time() - 30, "device": alias, "op": "run", "phase": "start", "command": "./install upgrade",
               "change": "install upgrade（安装、升级或部署）"}
        task = run_dir(self.state, key)
        task.mkdir(parents=True, exist_ok=True)
        (task / DEVICES).write_text(json.dumps(row) + "\n")

    def restart_script(self):
        (self.device_home / "restart.sh").write_text("echo done > restarted.txt\n")

    def test_a_change_is_refused_while_another_running_topic_changes_the_device(self):
        self.peer_changed()
        self.restart_script()
        ch = self.channel()
        with self.assertRaises(access.Refused) as caught:
            ch.run("gpu1", ["sh", "restart.sh"])
        self.assertIn("T12《热升机器》", str(caught.exception))
        self.assertIn("install upgrade", str(caught.exception))
        self.assertFalse((self.device_home / "restarted.txt").exists())  # Never asked of the device.
        refused = self.audit()[-1]
        self.assertEqual((refused["change"], refused["conflict"]), ("restart.sh（安装、升级、部署或启停）", ["T12"]))
        with self.assertRaises(access.Refused):  # A dangerous one: refused for the clash before the owner is asked.
            ch.run("gpu1", ["systemctl", "restart", "svc"], approved="whatever")
        with self.assertRaises(access.Refused):
            ch.job_start("gpu1", ["pip", "install", "x"])
        self.assertEqual(ch.run("gpu1", ["ls"])["code"], 0)  # Reading goes on, whatever words it has.
        self.assertEqual(ch.run("gpu1", ["ls", "restart.sh"])["code"], 0)

    def test_another_device_or_an_ended_topic_does_not_hold_it_and_a_change_is_marked(self):
        self.peer_changed(alias="team")
        self.restart_script()
        ch = self.channel()
        self.assertEqual(ch.run("gpu1", ["sh", "restart.sh"])["code"], 0)
        self.assertTrue((self.device_home / "restarted.txt").exists())
        start = [row for row in self.audit() if row.get("phase") == "start"][-1]
        self.assertEqual(start["change"], "restart.sh（安装、升级、部署或启停）")  # What the next topic reads.
        self.peer_changed(status="done")
        self.assertEqual(ch.run("gpu1", ["sh", "restart.sh"])["code"], 0)
        self.peer_changed(key="om_peer-2")  # Its next turn changes the device again.
        with self.assertRaises(access.Refused):
            ch.run("gpu1", ["sh", "restart.sh"])
        self.assertEqual(ch.run("gpu1", ["rm", "restarted.txt"])["code"], 0)  # One file of its own holds no one up.

    def test_change_reads_through_wrappers_and_lets_reading_be(self):
        for argv in (["./install", "upgrade"], ["sudo", "apt-get", "install", "-y", "x"], ["bash", "scripts/upgrade.sh"],
                     ["sh", "-c", "cd /srv && git pull"], ["pm2", "restart", "all"], ["rm", "-rf", "build"],
                     ["systemctl", "restart", "svc"], ["systemctl", "start", "svc"], ["bash", "restart.sh"],
                     ["python3", "scripts/deploy.py"], ["make", "install"], ["docker", "compose", "up", "-d"],
                     ["kubectl", "apply", "-f", "x.yaml"], ["git", "checkout", "release"]):
            self.assertTrue(access.change(argv), argv)
        for argv in (["ls", "-la"], ["git", "status"], ["python3", "train.py"], ["pytest", "-q"], ["npm", "install"],
                     ["./deploy.sh", "--check-only"], ["apt", "list", "--upgradable"], ["echo", "upgrade"],
                     ["rg", "-n", "restart", "/var/log"], ["tail", "-n", "50", "update"], ["ls", "update"], ["rm", "a.txt"],
                     ["git", "checkout", "--", "a.py"], ["apt-get", "install", "-s", "x"], ["make", "test"]):
            self.assertEqual(access.change(argv), "", argv)
        self.assertEqual(access.danger(["bash", "scripts/upgrade.sh"]), "")  # G4 is as it was.


class LeadPackTest(LeadCase):
    def test_the_pack_says_which_repositories_and_devices_running_topics_write(self):
        # Blind spot: the lead had no view of what the running topics write before opening another.
        self.assertNotIn("活跃写仓与远端占用", project_lead.state_pack(self.state, self.reload(), "lead-1", full=True))
        write_topic(self.state, topic_id=PEER, topic_number=12, origin={"title": "修登录"}, chat_id=LEAD_CHAT,
                    repos=[{"name": "core", "path": "/absolute/core", "mode": "write", "worktree": "/absolute/wt"}])
        write_job(self.state, "om_peer", topic_id=PEER, chat_id=LEAD_CHAT, job_id=12, kind="chat", status="running")
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True)
        self.assertIn("活跃写仓与远端占用（运行中的话题）：core ← T12（开新话题前看一眼", pack)
        self.assertIn("活跃写仓与远端占用", project_lead.state_pack(self.state, self.reload(), "lead-2", full=False))


class RemoteExecOccupancyTest(Case):
    """FEAT-019 x T293/T248: remote execution placeholder workspaces allow non-conflicting turns and refuse concurrent
    in-place writes without deadlocking after turn completion."""

    def setUp(self):
        super().setUp()
        self.remote_ws = self.root / "remote-workspaces" / "rubrics"
        self.remote_ws.mkdir(parents=True)
        self.home = self.remote_ws
        repomap.write(self.state, [
            repomap.Repo(name="rubrics", path=str(self.remote_ws), kind="dir", write_mode="inplace"),
        ])
        self.topic(MINE, 312, "远端执行B6放行测试")
        self.task = self.job(MINE, "om_mine_remote")
        os.environ.update(COVEY_STATE=str(self.state), COVEY_HOME=str(self.home), COVEY_TOPIC=MINE,
                          **{TASK_DIR_ENV: str(self.task)})

    def run_main(self, *argv) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = repomap.main(list(argv))
        return code, out.getvalue()

    def test_remote_exec_placeholder_allows_parallel_non_writing_turns_and_refuses_concurrent_inplace_write(self):
        # 1. Peer runs on the same remote placeholder workdir without claiming --write -> allowed (no false deadlock).
        self.topic(PEER, 293, "远端执行只读任务")
        peer_task = self.job(PEER, "om_peer_remote")
        self.assertEqual(occupancy.in_place(self.state, occupancy.place_of(str(self.remote_ws)), mine=MINE), [])
        code, out = self.run_main("use", "rubrics", "--write")
        self.assertEqual(code, 0, out)
        # Clear MINE's own request to test PEER holding in-place write.
        (self.task / "repos.json").unlink()

        # 2. Peer actively registers in-place --write on the remote placeholder -> MINE is refused (CONFLICT = 4).
        topic_repos.add_request(peer_task, {
            "at": time.time(), "name": "rubrics", "path": str(self.remote_ws), "mode": "write",
            "worktree": str(self.remote_ws), "branch": "", "base": "", "base_oid": "",
        })
        code, out = self.run_main("use", "rubrics", "--write")
        self.assertEqual(code, repomap.CONFLICT, out)
        self.assertIn("T293《远端执行只读任务》", out)
        self.assertIn("--force-concurrent", out)
        self.assertEqual(topic_repos.requests(self.task), [])

        # 3. Read-only use and explicit --force-concurrent remain allowed while peer writes.
        self.assertEqual(self.run_main("use", "rubrics")[0], 0)
        code, out = self.run_main("use", "rubrics", "--write", "--force-concurrent")
        self.assertEqual(code, 0, out)
        self.assertIn("已按 --force-concurrent 强开", out)
        (self.task / "repos.json").unlink()

        # 4. Once peer finishes (done), MINE is allowed again without --force-concurrent (no stale lock).
        write_job(self.state, "om_peer_remote", topic_id=PEER, chat_id="oc_chat", job_id=293, kind="chat",
                  status="done", workdir=str(self.remote_ws))
        code, out = self.run_main("use", "rubrics", "--write")
        self.assertEqual(code, 0, out)


if __name__ == "__main__":
    unittest.main()
