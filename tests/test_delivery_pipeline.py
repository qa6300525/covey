"""交付进度 (core/delivery_pipeline.py, docs/web.md 数据约定 v92): the progress files of the automatic release, the installer's
upgrade, deploy.py and the page's server read into the stages from landing to live, the five ways the Bridge and its page stand
to each other, and the stage of a turn's commits, from a real git checkout and nothing over the network."""
from __future__ import annotations

import ast
import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from unittest import TestCase, mock

from covey.core import delivery_pipeline as dp


def git(repo, *args) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, text=True, capture_output=True).stdout.strip()


class PipelineCase(TestCase):
    """A core checkout with main: c1 changes the page, c2 the Bridge only, c3 the page again; a side branch a topic handed in
    (h); a release running c2; a data home and a state directory with no progress file yet."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="covey-pipeline-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.root)])
        self.repo = self.root / "covey"
        (self.repo / "web").mkdir(parents=True)
        (self.repo / "covey").mkdir()
        git(self.root, "init", "-q", "-b", "main", str(self.repo))
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        self.c0 = self.commit("covey/a.py", "0", "start")
        self.c1 = self.commit("web/page.ts", "1", "page")
        self.c2 = self.commit("covey/a.py", "2", "bridge")
        self.c3 = self.commit("web/page.ts", "3", "page again")
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.c3)
        git(self.repo, "checkout", "-q", "-b", "topic", self.c1)
        self.h = self.commit("covey/b.py", "h", "topic work")
        git(self.repo, "checkout", "-q", "main")
        self.home, self.state = self.root / "data", self.root / "data" / "bot"
        (self.state / "web").mkdir(parents=True)
        self.release = self.home / "releases" / "c2-ext"
        self.release.mkdir(parents=True)
        self.live(self.c2)
        self.enterContext(mock.patch.object(dp.paths, "tool_root", return_value=self.release))
        self.write(self.home / dp.STAGE, {"schema": 1, "pid": 0, "state": "done", "steps": [], "to": "c2-ext",
                                          "repos": {"core": str(self.repo), "ext": ""}, "soak_hours": 2,
                                          "web": {"kind": "hosted", "state": "", "release": "c2-ext"}})
        self.web_config = self.root / "web-workbench" / "web.json"
        self.web_config.parent.mkdir()
        self.web_config.write_text("{}")
        dp._GIT_CACHE.clear()
        dp._LAND_KEPT.clear()

    def commit(self, rel, text, message) -> str:
        (self.repo / rel).write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)
        return git(self.repo, "rev-parse", "HEAD")

    def live(self, core):
        (self.release / "RELEASE_MANIFEST").write_text(f"core {core}\nextension {'e' * 40} covey_internal\n")

    @staticmethod
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False))

    def peer(self, rev, stale=0, stale_at=0.0):
        self.write(self.state / "web" / dp.PEER, {"web_rev": rev, "web_build": 1796116736631, "stale_tabs": stale,
                                                  "contract": 91, "heard_at": time.time(), "stale_heard_at": stale_at})

    def deploy(self, **progress):
        self.write(self.web_config.parent / "page-deploy.json", {"app_id": "app_x", "progress": progress})

    def src(self, **kw):
        return dp.gather(self.state, home=self.home, web_config=str(self.web_config), **kw)

    def align(self):
        return dp.align(self.src())["state"]


class AlignTest(PipelineCase):
    def test_a_page_built_from_the_live_core_or_one_with_the_same_page_is_aligned(self):
        self.peer(self.c2)
        self.assertEqual(self.align(), dp.ALIGNED)
        self.peer(self.c1)  # c2 changed the Bridge only: the page of c1 is the page of c2.
        row = dp.align(self.src())
        self.assertEqual((row["state"], row["label"], row["bridge"], row["web"]), (dp.ALIGNED, "已对齐", self.c2[:12], self.c1[:12]))
        self.peer(self.c3)  # A page newer than the Bridge is not behind it.
        self.assertEqual(self.align(), dp.ALIGNED)

    def test_the_bridge_ahead_of_the_page_is_web_behind_and_says_why_when_the_installer_did(self):
        self.live(self.c3)
        self.peer(self.c1)
        self.assertEqual(self.align(), dp.WEB_BEHIND)
        stage = json.loads((self.home / dp.STAGE).read_text())
        stage.update(to="c2-ext", web={"kind": "hosted", "state": "failed", "release": "c2-ext", "why": "网页发布失败 /absolute/x/web.log"})
        self.write(self.home / dp.STAGE, stage)
        row = dp.align(self.src())
        self.assertEqual(row["state"], dp.WEB_BEHIND)
        self.assertNotIn("/absolute", row["detail"])

    def test_a_publish_under_way_is_publishing_and_one_whose_process_is_gone_is_not(self):
        self.live(self.c3)
        self.peer(self.c1)
        self.deploy(state="running", step="release", detail="网页发布中（publishing）", pid=os.getpid(), web_rev=self.c3,
                    updated_at=time.time())
        row = dp.align(self.src())
        self.assertEqual((row["state"], row["detail"]), (dp.PUBLISHING, "网页发布中（publishing）"))
        self.deploy(state="running", step="release", detail="x", pid=2 ** 22 + 12345, updated_at=time.time())
        self.assertEqual(self.align(), dp.WEB_BEHIND)
        stage = json.loads((self.home / dp.STAGE).read_text())
        stage.update(state="running", pid=os.getpid(), step="web")
        self.write(self.home / dp.STAGE, stage)
        self.assertEqual(self.align(), dp.PUBLISHING)

    def test_a_release_waiting_for_approval_says_so_with_its_address(self):
        self.live(self.c3)
        self.peer(self.c1)
        self.deploy(state="approval", step="release", detail="网页发布在等审批", pid=os.getpid(),
                    approval_url="https://approve.example.com/x", updated_at=time.time())
        row = dp.align(self.src())
        self.assertEqual((row["state"], row["label"], row["approval_url"]), (dp.APPROVAL, "发布待审批", "https://approve.example.com/x"))
        self.peer(self.c3)  # Approved and published since: aligned, whatever the old progress says.
        self.assertEqual(self.align(), dp.ALIGNED)

    def test_tabs_of_an_older_build_still_open_need_a_refresh_for_a_while(self):
        self.peer(self.c2, stale=2, stale_at=time.time())
        row = dp.align(self.src())
        self.assertEqual((row["state"], row["label"], row["stale_tabs"]), (dp.STALE_TABS, "需刷新旧标签页", 2))
        self.peer(self.c2, stale=2, stale_at=time.time() - dp.STALE_TAB_SECONDS - 1)
        self.assertEqual(self.align(), dp.ALIGNED)

    def test_a_page_the_deploy_script_kept_because_nothing_that_reaches_it_changed_is_aligned(self):
        # c4 changes a page test only: the hosting deploy script pushed nothing and says the page it kept is c3's.
        (self.repo / "web" / "page.test.mjs").write_text("t")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "page test")
        c4 = git(self.repo, "rev-parse", "HEAD")
        self.live(c4)
        self.peer(self.c3)
        self.assertEqual(self.align(), dp.WEB_BEHIND)  # Not said by the deploy script: the trees differ.
        self.deploy(state="done", step="done", detail="网页已发布", pid=1, web_rev=c4, page_rev=self.c3)
        self.assertEqual(self.align(), dp.ALIGNED)
        self.deploy(state="done", step="done", detail="网页已发布", pid=1, web_rev=c4, page_rev=self.c1)  # Another page.
        self.assertEqual(self.align(), dp.WEB_BEHIND)

    def test_no_word_from_the_page_is_unknown_and_no_web_page_is_none(self):
        self.assertEqual(self.align(), dp.UNKNOWN)
        stage = json.loads((self.home / dp.STAGE).read_text())
        stage["web"]["state"] = "current"  # The installer kept the page of the release it deployed.
        self.write(self.home / dp.STAGE, stage)
        self.assertEqual(self.align(), dp.ALIGNED)
        self.assertIsNone(dp.align(dp.gather(self.state, home=self.home, web_config="")))


class StageTest(PipelineCase):
    def land(self, *, queue=(), results=(), driver=None):
        folder = self.repo / ".git" / dp.LAND
        for sub in ("queue", "results"):
            (folder / sub).mkdir(parents=True, exist_ok=True)
        for row in queue:
            self.write(folder / "queue" / f"{row['name']}.json", row)
        for row in results:
            self.write(folder / "results" / f"{row['name']}.json", row)
        if driver:
            self.write(folder / "driver.json", driver)

    def stage(self, commit):
        src = self.src()
        return dp.commit_stage(src, dp.context(src), commit)

    def test_a_commit_the_live_release_has_is_live_with_the_page_when_the_page_has_it(self):
        self.peer(self.c2)
        self.assertEqual(self.stage(self.c1[:8]), {"stage": dp.LIVE, "words": "本机与网页已生效"})
        self.assertEqual(self.stage(self.c2)["stage"], dp.LIVE)

    def test_a_page_change_live_on_the_bridge_only_says_where_the_page_is(self):
        self.live(self.c3)
        self.peer(self.c1)
        self.assertEqual(self.stage(self.c3), {"stage": dp.BRIDGE_LIVE, "words": "本机 Bridge 已生效，网页还是旧的"})
        self.assertEqual(self.stage(self.c2)["stage"], dp.LIVE)  # Between the page and the Bridge, no page change: live.

    def test_a_change_the_page_never_gets_is_live_on_it_with_the_bridge(self):
        for folder in ("web/scripts", "web/server/selfhost", "web/deploy/host"):
            (self.repo / folder).mkdir(parents=True, exist_ok=True)
        tests_only = self.commit("web/scripts/page.test.mjs", "t", "page tests")
        self.commit("web/server/selfhost/serve.ts", "s", "self-hosted server")
        self.commit("web/tsconfig.selfhost.json", "{}", "self-hosted build")
        deploy = self.commit("web/deploy/host/deploy.py", "d", "deploy script")
        git(self.repo, "update-ref", "refs/remotes/origin/main", deploy)
        self.live(deploy)
        self.peer(self.c3)  # The deploy script skipped publishing each of them: the page stays the one of c3.
        self.assertEqual(self.stage(tests_only), {"stage": dp.LIVE, "words": "本机与网页已生效"})
        self.assertEqual(self.stage(deploy)["stage"], dp.LIVE)
        page = self.commit("web/page.ts", "4", "page once more")
        git(self.repo, "update-ref", "refs/remotes/origin/main", page)
        self.live(page)
        dp._GIT_CACHE.clear()
        self.assertEqual(self.stage(page)["stage"], dp.BRIDGE_LIVE)

    def test_what_the_page_is_never_given_is_named_as_its_deploy_script_names_it(self):
        script, = (Path(__file__).resolve().parents[1] / "web" / "deploy").glob("*/deploy.py")  # The hosting platform's.
        names = {node.targets[0].id: ast.literal_eval(node.value) for node in ast.parse(script.read_text()).body
                 if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                 and node.targets[0].id in ("OVERLAY_SKIP", "OVERLAY_EXCLUDE")}
        self.assertEqual(names, {"OVERLAY_SKIP": dp.OVERLAY_SKIP, "OVERLAY_EXCLUDE": dp.OVERLAY_EXCLUDE})

    def test_a_land_driver_that_died_is_not_kept_as_testing(self):
        (self.home / dp.AUTO).mkdir()
        driver = subprocess.Popen(["sleep", "30"])
        self.addCleanup(driver.kill)
        self.land(queue=[{"name": "topic-T1-x", "commit": self.h}],
                  driver={"pid": driver.pid, "batch": ["topic-T1-x"], "phase": "full suite"})
        self.assertEqual(self.stage(self.h)["stage"], dp.LANDING)
        driver.kill()
        driver.wait()  # land.py killed: driver.json stays as it was.
        self.assertEqual(self.stage(self.h), {"stage": dp.QUEUED_LAND, "words": "排队等合入"})

    def test_a_topic_commit_goes_through_the_land_queue_and_results(self):
        (self.home / dp.AUTO).mkdir()
        self.land(queue=[{"name": "topic-T1-x", "commit": self.h}])
        self.assertEqual(self.stage(self.h), {"stage": dp.QUEUED_LAND, "words": "排队等合入"})
        self.land(driver={"pid": os.getpid(), "batch": ["topic-T1-x"], "phase": "full suite"})
        self.assertEqual(self.stage(self.h), {"stage": dp.LANDING, "words": "合入整批测试中"})
        for path in (self.repo / ".git" / dp.LAND).rglob("*.json"):
            path.unlink()
        self.land(results=[{"name": "topic-T1-x", "handed_in": self.h, "commit": self.c3, "state": "merged"}])
        self.assertEqual(self.stage(self.h), {"stage": dp.LANDED, "words": "已合入主干，还没上线"})

    def test_landed_and_not_live_follows_the_automatic_release(self):
        auto = self.home / dp.AUTO
        auto.mkdir()
        self.write(auto / dp.CURRENT, {"state": "running", "pid": os.getpid(), "core": self.c3, "step": "test-ext",
                                       "steps": [{"key": "test-ext", "label": "扩展与插件测试", "state": "doing"}]})
        self.assertEqual(self.stage(self.c3), {"stage": dp.RELEASING, "words": "自动上线中：扩展与插件测试"})
        self.write(auto / dp.CURRENT, {"state": "failed", "core": self.c3, "step": "test-ext", "steps": [],
                                       "result": {"step": "测试", "reason": "dev/test.sh ext 没过"}})
        self.assertEqual(self.stage(self.c3), {"stage": dp.HELD, "words": "已合入，自动上线停在「测试」"})
        self.write(auto / dp.AGAIN, {"commit": self.c3, "queue": [{"commit": self.c3, "batch": "topic-T1-x"}]})
        self.assertEqual(self.stage(self.c3)["stage"], dp.QUEUED_RELEASE)
        self.write(auto / dp.PAUSED, {"reason": "部署后没通过"})
        self.assertEqual(self.stage(self.c3), {"stage": dp.HELD, "words": "已合入，自动上线已暂停"})

    def test_a_member_machine_waits_for_its_upgrade_and_unknown_commits_say_nothing(self):
        self.assertEqual(self.stage(self.c3), {"stage": dp.LANDED, "words": "已合入主干，等这台机器升级"})
        self.assertIsNone(self.stage("abcdef1234"))
        self.assertIsNone(self.stage(self.h))  # A topic commit nothing says landed.
        self.peer(self.c2)
        self.assertEqual(dp.card_stage(self.state, [self.c1, self.c1[:7]], home=self.home), "本机与网页已生效")
        self.assertEqual(dp.card_stage(self.state, ["abcdef1234"], home=self.home), "")
        self.assertEqual(dp.card_stage(self.state, [self.c1, self.c3], home=self.home),
                         f"{self.c1[:7]} 本机与网页已生效；{self.c3[:7]} 已合入主干，等这台机器升级")


class ViewTest(PipelineCase):
    def test_a_maintainer_sees_land_test_bridge_web_and_the_stable_soak(self):
        auto = self.home / dp.AUTO
        auto.mkdir()
        self.peer(self.c2)
        self.write(auto / dp.CURRENT, {
            "state": "running", "pid": os.getpid(), "core": self.c3, "step": "smoke",
            "steps": [{"key": "test-full", "label": "带扩展核心测试", "state": "done"},
                      {"key": "smoke", "label": "真实模型冒烟", "state": "doing", "detail": "只跑 claude"}],
            "scope": {"kind": "affected", "base": self.c2, "why": f"{self.c2[:8]} 以来的核心改动"},
            "skipped": [{"what": "codex 冒烟", "why": "这一批没动它，沿用上次的结果"}]})
        self.write(auto / dp.AGAIN, {"commit": self.c3, "queue": [{"commit": self.c3, "batch": "topic-T2-y", "at": "x"}]})
        view = dp.view(self.src())
        self.assertEqual([stage["key"] for stage in view["stages"]], ["land", "test", "bridge", "web", "soak"])
        test = view["stages"][1]
        self.assertEqual((test["state"], test["scope"], test["skipped"][0]["what"]), (dp.DOING, "按改动选测", "codex 冒烟"))
        self.assertIn("真实模型冒烟", test["detail"])
        self.assertIn("后面还有 1 批排队", test["detail"])
        soak = view["stages"][-1]
        self.assertEqual(soak["ends_at"] - soak["since"], 7200)
        self.assertEqual(view["align"]["state"], dp.ALIGNED)
        self.assertEqual(view["queue"], [{"commit": self.c3[:12], "batch": "topic-T2-y", "at": "x"}])
        self.assertNotIn(str(self.root), json.dumps(view, ensure_ascii=False))

    def test_a_member_sees_ready_bridge_and_web(self):
        status = {"live": "c2-ext", "latest": "c3-ext", "latest_version": "v0.3.2", "bridge": True,
                  "web": {"kind": "hosted", "current": True, "manual": False}}
        self.write(self.state / "upgrade" / "status.json", status)
        view = dp.view(self.src())
        self.assertEqual([stage["key"] for stage in view["stages"]], ["ready", "bridge", "web"])
        self.assertEqual((view["stages"][0]["state"], view["stages"][0]["detail"]), (dp.WAITING, "有新版本 v0.3.2"))
        self.assertNotIn("queue", view)
        # Up to date, whatever the names say (a core-only install says its latest by a short id, its release in full).
        self.write(self.state / "upgrade" / "status.json", {**status, "latest": self.c2[:8], "bridge": False})
        self.assertEqual(dp.view(self.src())["stages"][0]["state"], dp.DONE)
        self.write(self.state / "upgrade" / "status.json", {**status, "bridge": False, "web": {"current": False}})
        self.assertEqual(dp.view(self.src())["stages"][0]["state"], dp.WAITING)  # The page alone is behind.

    def test_the_view_fits_its_bound_by_leaving_out_the_oldest_rows(self):
        found = {"v": 1, "stages": [], "landed": [{"name": f"topic-T{n}-x" * 4, "handed": "a" * 12} for n in range(400)]}
        cut = dp.fit(found)
        self.assertLessEqual(len(json.dumps(cut, ensure_ascii=False, separators=(",", ":")).encode()), dp.MAX_BYTES)
        self.assertEqual(len(cut["landed"]) + cut["landed_more"], 400)
        self.assertEqual(cut["landed"][-1], found["landed"][-1])
        self.assertIsNone(dp.fit({"v": 1, "stages": [{"detail": "x" * (dp.MAX_BYTES + 1)}]}))

    def test_git_too_slow_to_answer_is_not_kept_as_an_answer(self):
        self.peer(self.c2)
        slow = mock.patch.object(dp.versions, "git_run", side_effect=lambda cmd, *args, **kw: subprocess.CompletedProcess(
            ["git", *args], 124, "", "timed out"))
        with slow:
            src = self.src()
            self.assertIsNone(dp.main_line(self.repo, self.c2))
            self.assertIsNone(dp.web_trees(str(self.repo), self.c2))
            self.assertIsNone(dp.landed_stage(src, dp.Context(line=None, align=None, page=""), self.c1))
        src = self.src()
        self.assertIsNotNone(dp.main_line(str(self.repo), self.c2))  # Asked again once git answers.
        self.assertEqual(dp.commit_stage(src, dp.context(src), self.c1)["stage"], dp.LIVE)

    def test_the_answer_card_does_not_wait_on_a_slow_look(self):
        with mock.patch.object(dp, "CARD_SECONDS", 0.2), \
                mock.patch.object(dp, "_card_words", side_effect=lambda *a: time.sleep(2) or "本机已生效"):
            started = time.monotonic()
            self.assertEqual(dp.card_stage(self.state, [self.c1], home=self.home), "")
            self.assertLess(time.monotonic() - started, 1.5)

    def test_nothing_goes_over_the_network(self):
        auto = self.home / dp.AUTO
        auto.mkdir()
        self.peer(self.c2)
        with mock.patch.object(socket, "socket", side_effect=AssertionError("no network")), \
                mock.patch.object(socket, "create_connection", side_effect=AssertionError("no network")):
            view = dp.view(self.src())
        self.assertEqual(view["role"], dp.MAINTAINER)

    def test_unchanged_files_give_an_unchanged_view_and_stamps_move_with_a_file(self):
        self.peer(self.c2)
        src = self.src()
        before = dp.stamps(src.watched)
        self.assertEqual(dp.view(src), dp.view(self.src()))
        self.deploy(state="done", step="done", detail="网页已发布", pid=1)
        self.assertNotEqual(dp.stamps(src.watched), before)
