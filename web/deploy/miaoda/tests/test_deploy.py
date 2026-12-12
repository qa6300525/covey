"""deploy.py 的测试：用假 lark-cli（tests/fake_lark_cli.py）和本机的裸 git 仓库，不连飞书。

跑法（在 covey 仓库根目录）：python3 -B -m unittest discover -s web/deploy/miaoda/tests
临时文件放在 TMPDIR 下，跑完删掉。
"""
from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import deploy  # noqa: E402

OWNER = "ou_" + "0" * 30 + "aa"


class DeployTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="covey-deploy-test-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        wrapper = bin_dir / "lark-cli"
        wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {HERE / 'fake_lark_cli.py'} \"$@\"\n")
        wrapper.chmod(0o755)
        npm = bin_dir / "npm"  # 部署前会看 npm 的大版本（npm 12 起妙搭的初始化拉不了模板）
        npm.write_text("#!/bin/sh\necho \"${FAKE_NPM_VERSION:-10.9.0}\"\n")
        npm.chmod(0o755)
        self.out = self.tmp / "out"
        self.env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_LARK_STATE": str(self.tmp / "fake.json"), "FAKE_OWNER": OWNER}
        self.saved_env = {k: os.environ.get(k) for k in ("PATH", "FAKE_LARK_STATE", "FAKE_OWNER", "FAKE_FAIL", "FAKE_RELEASE",
                                                         "FAKE_MULTIENV", "FAKE_NPM_VERSION", "FAKE_OLD_CLI", "FAKE_GIT_URL", "FAKE_APP_TYPE",
                                                         "FAKE_TABLES", "FAKE_KEYS_INFOS", "FAKE_PUBLISHING", "FAKE_PUBLISHING_ID", "FAKE_PENDING_ID")}
        os.environ.update(self.env)
        for k in ("FAKE_FAIL", "FAKE_RELEASE", "FAKE_MULTIENV", "FAKE_NPM_VERSION", "FAKE_OLD_CLI", "FAKE_GIT_URL", "FAKE_APP_TYPE",
                  "FAKE_TABLES", "FAKE_KEYS_INFOS", "FAKE_PUBLISHING", "FAKE_PUBLISHING_ID", "FAKE_PENDING_ID"):
            os.environ.pop(k, None)
        self.addCleanup(self.restore_env)

    def restore_env(self):
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def run_deploy(self, *extra: str) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = deploy.main(["--out-dir", str(self.out), "--owner-open-id", OWNER, "--poll-seconds", "0", *extra])
        return code, buf.getvalue()

    def fake(self) -> dict:
        path = Path(os.environ["FAKE_LARK_STATE"])
        return json.loads(path.read_text()) if path.exists() else {"calls": []}

    def writes(self) -> list[str]:
        names = ("+create", "+feature-enable", "+init", "+db-execute", "+db-env-migrate", "+env-set",
                 "+openapi-key-create", "+openapi-key-update", "+release-create", "+access-scope-set")
        return [c for c in self.fake()["calls"] if "--help" not in c and any(f" {n} " in f" {c} " for n in names)]

    def test_dry_run_writes_nothing(self):
        code, text = self.run_deploy("--dry-run")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.writes(), [])
        self.assertFalse((self.out / "miaoda-deploy.json").exists())
        self.assertIn("[不执行]", text)

    def assert_nothing_written(self):
        calls = self.fake()["calls"]
        self.assertEqual(self.writes(), [])
        self.assertFalse([c for c in calls if c.startswith("apps +release-create") and "--help" not in c])
        self.assertFalse((self.out / "miaoda-deploy.json").exists())
        self.assertFalse((self.tmp / "remote.git").exists())  # 应用的代码仓库一次也没拉过、没推过

    def test_old_lark_cli_that_cannot_be_updated_stops_before_any_write_and_says_how_to_fix_it(self):
        # 测试的假 lark-cli 不是 npm 全局装的那份：真的 lark_cli_upgrade.update 只说为什么不动它，不运行 lark-cli update
        os.environ["FAKE_OLD_CLI"] = "1"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 2, text)
        self.assertIn("[lark-cli]", text)
        self.assertIn("不是 npm 全局装的那份", text)
        self.assertIn("本机 lark-cli（版本 1.0.50）的发布命令不支持 --apply-reason，自动更新没成", text)
        self.assertIn("npm i -g @larksuite/cli@latest", text)
        self.assertNotIn("update", [c.split(" ")[0] for c in self.fake()["calls"]])
        self.assert_nothing_written()

    def test_old_lark_cli_is_updated_first_and_the_deploy_goes_on(self):
        from unittest import mock
        seen = []

        def update(data, env, say, **kw):
            seen.append(kw)
            os.environ.pop("FAKE_OLD_CLI")  # 假装 npm 全局那份升到了认 --apply-reason 的版本
            return deploy.lark_cli_upgrade.DONE

        os.environ["FAKE_OLD_CLI"] = "1"
        with mock.patch.object(deploy.lark_cli_upgrade, "update", side_effect=update):
            code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        [kw] = seen
        self.assertIn("1.0.50", kw["needed"])
        self.assertIn("--apply-reason", kw["needed"])
        self.assertIn("lark-cli 更新到 1.0.120，发布命令认 --apply-reason 了，接着部署", text)
        calls = self.fake()["calls"]
        self.assertEqual(calls.count("apps +release-create --help"), 2)  # 更新前查一次、更新后再查一次
        self.assertTrue([c for c in calls if c.startswith("apps +release-create") and "--apply-reason" in c])

    def test_old_lark_cli_whose_update_fails_or_breaks_it_stops_before_any_write(self):
        from unittest import mock
        for outcome, words in (("failed", "自动更新没成"), ("skipped", "自动更新没成"), ("current", "自动更新没成"),
                               ("broken", "更新后跑不起来了")):
            with self.subTest(outcome=outcome):
                os.environ["FAKE_OLD_CLI"] = "1"
                with mock.patch.object(deploy.lark_cli_upgrade, "update", return_value=outcome):
                    code, text = self.run_deploy("--yes")
                self.assertEqual(code, 2, text)
                self.assertIn(words, text)
                self.assert_nothing_written()

    def test_without_the_core_module_an_old_lark_cli_is_only_told_how_to_fix(self):
        from unittest import mock
        os.environ["FAKE_OLD_CLI"] = "1"
        with mock.patch.object(deploy, "lark_cli_upgrade", None):
            code, text = self.run_deploy("--yes")
        self.assertEqual(code, 2, text)
        self.assertIn("本机 lark-cli（版本 1.0.50）的发布命令不支持 --apply-reason，没法自动更新", text)
        self.assertIn("lark-cli update", text)
        self.assert_nothing_written()

    def test_dry_run_with_an_old_lark_cli_only_says_it_will_be_updated(self):
        from unittest import mock
        os.environ["FAKE_OLD_CLI"] = "1"
        with mock.patch.object(deploy.lark_cli_upgrade, "update") as update:
            code, text = self.run_deploy("--dry-run")
        self.assertEqual(code, 0, text)
        update.assert_not_called()
        self.assertIn("本机 lark-cli（版本 1.0.50）的发布命令不支持 --apply-reason：真做时先运行 lark-cli update", text)
        self.assertEqual(self.writes(), [])

    def test_a_lark_cli_that_does_not_answer_is_not_called_old(self):
        from unittest import mock
        with mock.patch.object(deploy, "lark_cli_output", return_value=None):
            code, text = self.run_deploy("--dry-run")
        self.assertEqual(code, 2, text)
        self.assertIn("30 秒内没回答", text)
        self.assertNotIn("不支持 --apply-reason", text)
        self.assertEqual(self.writes(), [])

    def test_a_lark_cli_with_the_flag_passes_the_probe_and_release_still_sends_it(self):
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        calls = self.fake()["calls"]
        self.assertEqual(calls.index("apps +release-create --help") < calls.index(self.writes()[0]), True)
        self.assertTrue([c for c in calls if c.startswith("apps +release-create") and "--apply-reason" in c])

    def test_only_chat_tab_does_not_probe_because_it_does_not_release(self):
        os.environ["FAKE_OLD_CLI"] = "1"
        self.run_deploy("--only-chat-tab", "--dry-run")
        self.assertFalse([c for c in self.fake()["calls"] if "--help" in c])

    def test_without_yes_refuses(self):
        code, text = self.run_deploy()
        self.assertEqual(code, 2)
        self.assertIn("--yes", text)
        self.assertEqual(self.fake()["calls"], [])

    def test_full_run_then_rerun(self):
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        state = json.loads((self.out / "miaoda-deploy.json").read_text())
        self.assertEqual(state["app_id"], "app_demo01")
        self.assertEqual(state["release"]["status"], "finished")
        for k in ("database", "schema", "env", "key", "scope"):
            self.assertTrue(state.get(k), k)
        self.assertNotIn("fake-secret", json.dumps(state))
        self.assertNotIn("fake-secret", text)
        key = Path(state["key_file"])
        self.assertEqual(key.read_text().strip(), "fake-secret-abcd")
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        cfg = json.loads((self.out / "web.json").read_text())
        self.assertEqual(cfg["base_url"], "https://fake.example.com/app/app_demo01/openapi")
        self.assertEqual(cfg["key_file"], str(key))
        self.assertEqual(cfg["page_url"], "https://fake.example.com/app/app_demo01")  # 飞书卡片的「打开网页」靠它
        f = self.fake()
        sql = f["sql"]
        self.assertTrue(sql.startswith("BEGIN;"))
        self.assertTrue(sql.rstrip().endswith("COMMIT;"))
        self.assertNotIn("<OWNER_UID>", sql)
        self.assertFalse([line for line in sql.splitlines() if line.lstrip().startswith("--")])
        self.assertEqual(sql.count("100000000042"), 8 + 4 * 2)  # 8 条只读策略各 1 处，4 条读写策略 USING 和 WITH CHECK 各 1 处
        self.assertEqual(sorted(f["tables"]), sorted(deploy.TABLES))
        self.assertEqual(f["env"], {"dev:COVEY_OWNER_USER_ID": "100000000042", "online:COVEY_OWNER_USER_ID": "100000000042"})
        self.assertEqual(f["scope"], {"scope": "specific", "targets": [{"type": "user", "id": OWNER}]})
        self.assertTrue(f["keys"][0]["scope_all"])
        order = [c.split()[1] for c in self.writes()]
        self.assertEqual(order, ["+create", "+feature-enable", "+init", "+db-execute", "+env-set", "+env-set",
                                 "+openapi-key-create", "+release-create", "+access-scope-set"])
        # 推上去的代码：web/ 覆盖进去，平台文件留着，三个代码目录里的模板残留删掉，部署脚本不进应用
        repo = self.tmp / "check"
        subprocess.run(["git", "clone", "-q", "-b", "sprint/default", str(self.tmp / "remote.git"), str(repo)], check=True)
        self.assertTrue((repo / ".spark" / "meta.json").is_file())
        self.assertEqual((repo / "README.md").read_text(), "模板自带的说明\n")
        self.assertTrue((repo / "client" / "src" / "cv" / "Shell.tsx").is_file())
        self.assertFalse((repo / "client" / "src" / "components" / "business-ui").exists())
        self.assertFalse((repo / "server" / "modules" / "hello").exists())
        self.assertFalse((repo / "deploy").exists())
        self.assertEqual((repo / "scripts" / "build.sh").read_bytes(), (deploy.WEB / "scripts" / "build.sh").read_bytes())
        self.assertIn('"name": "covey-web"', (repo / "package.json").read_text())
        # 自托管的代码、页面、配置和网页单测不推（T1165）；妙搭构建要的照推
        for gone in ("server/selfhost", "client/src/selfhost", "client/selfhost", "vite.selfhost.config.ts", "nest-cli.selfhost.json"):
            self.assertFalse((repo / gone).exists(), gone)
        self.assertEqual(sorted((repo / "scripts").glob("*.test.mjs")), [])
        for kept in ("client/src/index.tsx", "client/src/mountApp.tsx", "client/src/app.tsx", "server/main.ts", "vite.config.ts", "vite-vendor-chunks.ts", "scripts/alias.mjs"):
            self.assertTrue((repo / kept).is_file(), kept)

        # 再跑一遍：什么都不重复做
        before = len(self.fake()["calls"])
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        again = self.fake()["calls"][before:]
        self.assertFalse([c for c in again if "--help" not in c and any(n in c for n in ("+create", "+db-execute", "+openapi-key-create", "+release-create", "+access-scope-set", "+env-set"))], again)
        self.assertIn("已发布过", text)

    def test_overlay_leaves_out_selfhost_and_tests_and_removes_what_older_deploys_pushed(self):
        src, repo = self.tmp / "web", self.tmp / "app"
        def put(root: Path, rel: str, text: str = "x") -> None:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        for rel in ("client/src/cv/Settings.tsx", "client/src/selfhost/SessionsPanel.tsx", "client/selfhost/index.html", "server/main.ts",
                    "server/selfhost/main.ts", "shared/api.interface.ts", "scripts/build.sh", "scripts/alias.mjs", "scripts/room.test.mjs",
                    "vite.config.ts", "vite.selfhost.config.ts", "package.json", ".env.example"):
            put(src, rel, "new")
        # 应用仓库：平台的文件，加上以前的部署推上去的自托管文件和单测
        for rel in (".spark/meta.json", "scripts/platform.sh", "client/src/selfhost/old.tsx", "server/selfhost/main.ts", "client/selfhost/index.html",
                    "vite.selfhost.config.ts", "tailwind.selfhost.config.ts", "scripts/old.test.mjs"):
            put(repo, rel, "old")
        deploy.overlay(src, repo)
        files = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*") if p.is_file())
        self.assertEqual(files, [".env", ".spark/meta.json", "client/src/cv/Settings.tsx", "package.json", "scripts/alias.mjs", "scripts/build.sh",
                                 "scripts/platform.sh", "server/main.ts", "shared/api.interface.ts", "vite.config.ts"])
        self.assertFalse((repo / "client" / "src" / "selfhost").exists())  # 镜像删空的目录也收掉

    def test_existing_app_needs_adopt_flag(self):
        code, text = self.run_deploy("--yes", "--app-id", "app_other01")
        self.assertEqual(code, 2)
        self.assertIn("--adopt-existing", text)
        self.assertEqual(self.writes(), [])

    def test_no_miaoda_points_to_selfhost(self):
        os.environ["FAKE_FAIL"] = "create"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 1)
        self.assertIn("自托管", text)

    def test_release_waiting_for_approval(self):
        os.environ["FAKE_RELEASE"] = "pending"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 3)
        self.assertIn("审批", text)
        state = json.loads((self.out / "miaoda-deploy.json").read_text())
        self.assertEqual(state["release"]["status"], "pending_approval")
        # Covey 的交付进度读 progress：在等审批、审批入口和是哪一次发布
        progress = state["progress"]
        self.assertEqual((progress["state"], progress["step"], progress["release_id"], progress["approval_url"]),
                         ("approval", "release", "rel1", "https://approve.example.com/x"))

    def test_waiting_for_approval_keeps_the_address_the_page_is_still_at(self):
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        url = json.loads((self.out / "miaoda-deploy.json").read_text())["release"]["online_url"]
        self.assertTrue(url.startswith("https://"), url)
        state = json.loads((self.out / "miaoda-deploy.json").read_text())
        state["release"]["commit"] = "an older push"  # The next push goes up for approval.
        (self.out / "miaoda-deploy.json").write_text(json.dumps(state))
        os.environ["FAKE_RELEASE"] = "pending"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 3, text)
        release = json.loads((self.out / "miaoda-deploy.json").read_text())["release"]
        self.assertEqual((release["status"], release.get("online_url")), ("pending_approval", url))
        os.environ["FAKE_RELEASE"] = "no_url"  # Approved; this time +release-get gives no address: the app's stays.
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        release = json.loads((self.out / "miaoda-deploy.json").read_text())["release"]
        self.assertEqual((release["status"], release["online_url"]), ("finished", url))

    def test_the_release_is_polled_every_three_seconds_and_a_rate_limit_backs_off(self):
        os.environ["FAKE_RELEASE"] = "throttled"
        slept = []
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), mock.patch.object(deploy.time, "sleep", slept.append):
            code = deploy.main(["--out-dir", str(self.out), "--owner-open-id", OWNER, "--yes"])
        self.assertEqual(code, 0, buf.getvalue())
        self.assertEqual(slept[0], 3)  # The poll's own wait.
        self.assertIn("被限流", buf.getvalue())
        self.assertEqual(json.loads((self.out / "miaoda-deploy.json").read_text())["release"]["status"], "finished")

    def test_the_bridge_is_told_once_the_migrations_are_done_and_not_before(self):
        signal = self.tmp / "restart"
        os.environ["FAKE_MULTIENV"] = "1"
        os.environ["FAKE_FAIL"] = "db_migrate"
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "web-key.txt").write_text("existing-key\n", encoding="utf-8")
        (self.out / "miaoda-deploy.json").write_text(json.dumps({
            "app_id": "app_demo01", "adopted": True, "database": True, "schema": True, "env": True, "scope": True,
            "migrations_applied": [p.name for p in deploy.migration_files()][:-1]}), encoding="utf-8")
        code, text = self.run_deploy("--yes", "--after-migrations", str(signal))
        self.assertEqual(code, 1, text)  # The migration did not go through: the Bridge is not told.
        self.assertFalse(signal.exists())
        os.environ["FAKE_FAIL"] = "release_create"
        code, text = self.run_deploy("--yes", "--after-migrations", str(signal))
        self.assertEqual(code, 1, text)  # Stopped at the release, after the migrations: told by then.
        self.assertTrue(signal.exists())

    def test_two_deploys_of_one_out_dir_take_turns_and_never_share_a_temp_file(self):
        self.out.mkdir(parents=True)
        holder = open(self.out / "miaoda-deploy.lock", "a+")
        self.addCleanup(holder.close)
        fcntl.flock(holder, fcntl.LOCK_EX)
        holder.write("pid 1 开始于 早些时候\n")
        holder.flush()
        signal = self.tmp / "restart"
        code, text = self.run_deploy("--yes", "--release-wait", "1", "--after-migrations", str(signal))
        self.assertEqual(code, 1, text)
        self.assertIn("另一个部署正在用", text)
        self.assertEqual(self.writes(), [])
        self.assertTrue(signal.exists())  # The installer's Bridge does not wait for the other deploy.
        holder.close()
        ctx = deploy.Ctx(args=deploy.argparse.Namespace(dry_run=False), out_dir=self.out, state_path=self.out / "miaoda-deploy.json")

        def write(n):
            for i in range(20):
                ctx.state = {"writer": n, "i": i}
                ctx.save()
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(write, range(6)))
        self.assertIn("writer", json.loads(ctx.state_path.read_text()))
        self.assertEqual(sorted(p.name for p in self.out.iterdir() if p.name.endswith(".tmp")), [])

    def remote_head(self) -> str:
        return subprocess.run(["git", "-C", str(self.tmp / "remote.git"), "rev-parse", "sprint/default"], text=True,
                              capture_output=True, check=True).stdout.strip()

    def remote_file(self, rel: str) -> str:
        return subprocess.run(["git", "-C", str(self.tmp / "remote.git"), "show", f"sprint/default:{rel}"], text=True,
                              capture_output=True, check=True).stdout

    def core_repo(self) -> tuple[Path, str, str]:
        """一个核心检出：old 之后是 new"""
        core = self.tmp / "core"
        core.mkdir()
        for argv in (["init", "-q"], ["config", "user.name", "t"], ["config", "user.email", "t@example.com"],
                     ["commit", "-q", "--allow-empty", "-m", "old"]):
            subprocess.run(["git", "-C", str(core), *argv], check=True, capture_output=True)
        old = subprocess.run(["git", "-C", str(core), "rev-parse", "HEAD"], text=True, capture_output=True, check=True).stdout.strip()
        subprocess.run(["git", "-C", str(core), "commit", "-q", "--allow-empty", "-m", "new"], check=True, capture_output=True)
        new = subprocess.run(["git", "-C", str(core), "rev-parse", "HEAD"], text=True, capture_output=True, check=True).stdout.strip()
        return core, old, new

    def test_the_build_commit_goes_with_the_code_and_a_new_commit_alone_pushes_nothing(self):
        rev = "c0ffee" + "0" * 34
        with mock.patch.object(deploy, "web_commit", return_value=rev):
            code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        self.assertEqual(json.loads(self.remote_file(deploy.BUILD_META)), {"web_rev": rev})
        state = json.loads((self.out / "miaoda-deploy.json").read_text())
        self.assertEqual((state["progress"]["state"], state["progress"]["step"], state["progress"]["web_rev"]), ("done", "done", rev))
        self.assertEqual((state["progress"]["pid"], state["progress"]["page_rev"]), (os.getpid(), rev))
        head = self.remote_head()
        # 核心前进了、网页一字没变：不为构建提交推一版、发一次（应用里那份照旧是上次的）
        before = len(self.fake()["calls"])
        with mock.patch.object(deploy, "web_commit", return_value="beef" + "1" * 36):
            code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.remote_head(), head)
        self.assertFalse([c for c in self.fake()["calls"][before:] if "+release-create" in c and "--help" not in c])
        self.assertIn("已发布过", text)
        # Covey 认这是同一个网页：这次为的是新提交，应用里留着的是上次构建的那一版
        progress = json.loads((self.out / "miaoda-deploy.json").read_text())["progress"]
        self.assertEqual((progress["web_rev"], progress["page_rev"]), ("beef" + "1" * 36, rev))
        # 应用里还没有构建提交（这个功能之前部署的）：网页没变也推一次、发一次，之后页面才报得出自己是哪一版
        app = self.out / "repo" / "app_demo01"
        for argv in (["rm", "-q", deploy.BUILD_META], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "旧部署"],
                     ["push", "-q", "origin", "HEAD:sprint/default"]):
            subprocess.run(["git", "-C", str(app), *argv], check=True, capture_output=True)
        before = len(self.fake()["calls"])
        with mock.patch.object(deploy, "web_commit", return_value=rev):
            self.assertEqual(self.run_deploy("--yes")[0], 0)
        self.assertEqual(json.loads(self.remote_file(deploy.BUILD_META)), {"web_rev": rev})
        self.assertTrue([c for c in self.fake()["calls"][before:] if "+release-create" in c and "--help" not in c])

    def test_an_app_that_has_a_newer_page_is_neither_pushed_nor_published(self):
        core, old, new = self.core_repo()
        with mock.patch.object(deploy, "web_commit", return_value=new):
            self.assertEqual(self.run_deploy("--yes")[0], 0)
        head = self.remote_head()
        before = len(self.fake()["calls"])
        with mock.patch.object(deploy, "web_commit", return_value=old):
            code, text = self.run_deploy("--yes", "--core-repo", str(core))
        self.assertEqual(code, 0, text)
        self.assertIn("已是更新的网页", text)
        self.assertEqual(self.remote_head(), head)
        self.assertFalse([c for c in self.fake()["calls"][before:] if "+release-create" in c and "--help" not in c])
        progress = json.loads((self.out / "miaoda-deploy.json").read_text())["progress"]
        self.assertEqual(progress["state"], "skipped")
        # 核心检出里没有那个提交（看不出谁新）：不算被盖，照旧往下做（网页一字没变，只是构建提交不同，所以没推新版）
        with mock.patch.object(deploy, "web_commit", return_value="feed" + "2" * 36):
            code, text = self.run_deploy("--yes", "--core-repo", str(core))
        self.assertEqual(code, 0, text)
        self.assertNotIn("已是更新的网页", text)
        self.assertEqual(json.loads((self.out / "miaoda-deploy.json").read_text())["progress"]["state"], "done")

    def test_a_release_already_publishing_is_waited_for_before_ours(self):
        os.environ["FAKE_PUBLISHING"] = "2"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        self.assertIn("另一次发布（rel0）还在跑", text)
        calls = self.fake()["calls"]
        self.assertEqual(len([c for c in calls if "+release-create" in c and "--help" not in c]), 1)
        self.assertLess(max(i for i, c in enumerate(calls) if "+release-list" in c),
                        next(i for i, c in enumerate(calls) if "+release-create" in c and "--help" not in c))

    def test_a_create_refused_because_another_is_publishing_waits_and_creates_once_more(self):
        os.environ["FAKE_RELEASE"] = "busy"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        self.assertEqual(len([c for c in self.fake()["calls"] if "+release-create" in c and "--help" not in c]), 2)
        self.assertEqual(json.loads((self.out / "miaoda-deploy.json").read_text())["release"]["status"], "finished")

    def test_our_own_release_left_publishing_is_followed_not_made_again(self):
        os.environ["FAKE_RELEASE"] = "pending"
        self.assertEqual(self.run_deploy("--yes")[0], 3)
        os.environ.pop("FAKE_RELEASE")
        os.environ.update(FAKE_PUBLISHING="1", FAKE_PUBLISHING_ID="rel1")  # 批了，那次还在发
        before = len(self.fake()["calls"])
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        again = self.fake()["calls"][before:]
        self.assertFalse([c for c in again if "+release-create" in c and "--help" not in c], again)
        self.assertIn("接着等上次的发布 rel1", text)
        self.assertEqual(json.loads((self.out / "miaoda-deploy.json").read_text())["release"]["status"], "finished")

    def test_our_last_release_of_older_code_is_waited_for_and_the_new_code_released(self):
        os.environ["FAKE_RELEASE"] = "pending"
        self.assertEqual(self.run_deploy("--yes")[0], 3)
        os.environ.pop("FAKE_RELEASE")
        path = self.out / "miaoda-deploy.json"
        state = json.loads(path.read_text())
        state["progress"]["release_commit"] = "0" * 40  # 那次发的是更早的代码，期间应用仓库推了新的
        path.write_text(json.dumps(state))
        os.environ.update(FAKE_PUBLISHING="1", FAKE_PUBLISHING_ID="rel1")
        before = len(self.fake()["calls"])
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        self.assertNotIn("接着等上次的发布", text)
        self.assertEqual(len([c for c in self.fake()["calls"][before:] if "+release-create" in c and "--help" not in c]), 1)

    def test_another_release_waiting_for_approval_is_not_waited_out(self):
        os.environ.update(FAKE_PUBLISHING="5", FAKE_PUBLISHING_ID="rel9", FAKE_PENDING_ID="rel9")
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 3, text)
        self.assertIn("另一次发布 rel9 在等审批", text)
        self.assertFalse([c for c in self.fake()["calls"] if "+release-create" in c and "--help" not in c])
        self.assertEqual(json.loads((self.out / "miaoda-deploy.json").read_text())["progress"]["state"], "approval")

    def test_multi_env_publishes_schema_to_online(self):
        os.environ["FAKE_MULTIENV"] = "1"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.fake()["migrated"], 25)
        self.assertIn("发布到 online", text)

    def test_owner_must_be_the_logged_in_user(self):
        os.environ["FAKE_OWNER"] = "ou_" + "1" * 32
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 2)
        self.assertIn("不是 Covey 的主人", text)
        self.assertEqual(self.writes(), [])

    def test_lost_key_file_is_not_silently_replaced(self):
        code, _ = self.run_deploy("--yes")
        self.assertEqual(code, 0)
        state = json.loads((self.out / "miaoda-deploy.json").read_text())
        Path(state["key_file"]).unlink()
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 1)
        self.assertIn("重置", text)
        self.assertEqual(len(self.fake()["keys"]), 1)

    def test_npm_12_stops_before_init_and_resumes(self):
        os.environ["FAKE_NPM_VERSION"] = "12.2.1"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 2)
        self.assertIn("npm 11", text)
        self.assertNotIn("+init", " ".join(self.writes()))
        state = json.loads((self.out / "miaoda-deploy.json").read_text())
        self.assertTrue(state["app_id"])
        os.environ["FAKE_NPM_VERSION"] = "11.6.0"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        self.assertEqual([c.split()[1] for c in self.writes()].count("+create"), 1)

    def _seed_remote_repo(self, *, with_spark_meta: bool = True) -> Path:
        seed = self.tmp / f"seed-{'meta' if with_spark_meta else 'nometa'}"
        remote = self.tmp / f"remote-{'meta' if with_spark_meta else 'nometa'}.git"
        seed.mkdir(exist_ok=True)
        (seed / "README.md").write_text("existing\n", encoding="utf-8")
        if with_spark_meta:
            (seed / ".spark").mkdir(exist_ok=True)
            (seed / ".spark" / "meta.json").write_text(json.dumps({"app_id": "app_demo01"}), encoding="utf-8")
        git_env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        subprocess.run(["git", "init", "-q", "-b", "sprint/default"], cwd=seed, env=git_env, check=True)
        subprocess.run(["git", "add", "-A"], cwd=seed, env=git_env, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=seed, env=git_env, check=True)
        subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(remote)], env=git_env, check=True)
        return remote

    def test_reuses_existing_web_key_txt_and_incrementally_merges_web_json(self):
        self.out.mkdir(parents=True, exist_ok=True)
        key_path = self.out / "web-key.txt"
        key_path.write_text("prod-secret-keep-intact\n", encoding="utf-8")
        key_path.chmod(0o600)
        web_json = self.out / "web.json"
        web_json.write_text(json.dumps({
            "base_url": "https://old.example.com/app/app_demo01/openapi",
            "key_file": str(key_path),
            "push_seconds": 1,
            "poll_seconds": 0.5,
            "direct": True,
            "custom_note": "keep",
        }), encoding="utf-8")
        web_json.chmod(0o600)
        (self.out / "miaoda-deploy.json").write_text(json.dumps({
            "app_id": "app_demo01", "adopted": True, "database": True, "schema": True, "env": True, "scope": True,
        }), encoding="utf-8")
        # Even without --key-file and without state["key"], existing web-key.txt is reused and web.json fields stay intact.
        code, text = self.run_deploy("--yes", "--web-config", str(web_json))
        self.assertEqual(code, 0, text)
        self.assertEqual(self.fake()["keys"], [])
        self.assertNotIn("+openapi-key-create", " ".join(self.writes()))
        self.assertNotIn("prod-secret-keep-intact", text)
        self.assertEqual(key_path.read_text(encoding="utf-8").strip(), "prod-secret-keep-intact")
        merged = json.loads(web_json.read_text(encoding="utf-8"))
        self.assertEqual(merged["direct"], True)
        self.assertEqual(merged["poll_seconds"], 0.5)
        self.assertEqual(merged["push_seconds"], 1)
        self.assertEqual(merged["custom_note"], "keep")
        self.assertEqual(merged["key_file"], str(key_path))
        self.assertEqual(merged["base_url"], "https://fake.example.com/app/app_demo01/openapi")
        self.assertEqual(merged["page_url"], "https://fake.example.com/app/app_demo01")
        self.assertEqual(stat.S_IMODE(web_json.stat().st_mode), 0o600)
        # 已有 schema=True 但尚未登记 migrations_applied 的老部署，会自动按序执行全部幂等迁移并补齐 authenticated 读策略
        sql_calls = self.fake()["sql_calls"]
        self.assertEqual(len(sql_calls), len(deploy.migration_files()))
        self.assertIn('CREATE POLICY "只有主人能看" ON sync_tombstones', sql_calls[-3])
        self.assertIn('CREATE POLICY "只有主人能读写" ON room_read_state', sql_calls[-2])
        self.assertIn("100000000042", sql_calls[-2])
        self.assertNotIn("<OWNER_UID>", sql_calls[-2])
        self.assertIn("idx_turns_room_at_col", sql_calls[-1])

    def test_existing_web_key_with_restricted_scope_is_upgraded_to_scope_all_without_rotation(self):
        os.environ["FAKE_KEYS_INFOS"] = "1"
        self.out.mkdir(parents=True, exist_ok=True)
        key_path = self.out / "web-key.txt"
        key_path.write_text("existing-secret-oby4\n", encoding="utf-8")
        key_path.chmod(0o600)
        web_json = self.out / "web.json"
        web_json.write_text(json.dumps({
            "base_url": "https://fake.example.com/app/app_demo01/openapi",
            "key_file": str(key_path),
            "direct": True,
        }), encoding="utf-8")
        (self.out / "miaoda-deploy.json").write_text(json.dumps({
            "app_id": "app_demo01", "adopted": True, "database": True, "schema": True, "env": True, "scope": True,
            "migrations_applied": [p.name for p in deploy.migration_files()],
        }), encoding="utf-8")
        Path(os.environ["FAKE_LARK_STATE"]).write_text(json.dumps({
            "calls": [], "tables": list(deploy.TABLES), "db": True, "env": {}, "polls": 0, "sql_calls": [],
            "keys": [
                {
                    "api_key_id": "1882108931318868",
                    "name": "covey-live",
                    "key_preview": "****oby4",
                    "status": 1,
                    "config": {"request_scope": {"allow_all": False, "http_infos": [{"http_method": "POST", "http_path": "/openapi/sync/image"}]}},
                },
                {
                    "api_key_id": "1882087151440995",
                    "name": "covey-spike",
                    "key_preview": "****Hjwo",
                    "status": 0,
                    "config": {"request_scope": {"allow_all": True}},
                },
            ],
        }), encoding="utf-8")

        # 1) --dry-run inspects infos and prints the planned +openapi-key-update without executing it.
        code, dry_text = self.run_deploy("--dry-run", "--web-config", str(web_json))
        self.assertEqual(code, 0, dry_text)
        self.assertIn("+openapi-key-update", dry_text)
        self.assertNotIn("existing-secret-oby4", dry_text)
        self.assertEqual(self.writes(), [])

        # 2) --yes upgrades the matched active key to --scope-all in place without creating a new key or touching web-key.txt.
        code, text = self.run_deploy("--yes", "--web-config", str(web_json))
        self.assertEqual(code, 0, text)
        self.assertIn("补齐全部 /openapi/** 路由放行", text)
        self.assertNotIn("existing-secret-oby4", text)
        self.assertEqual(key_path.read_text(encoding="utf-8").strip(), "existing-secret-oby4")
        updates = [c for c in self.writes() if "+openapi-key-update" in c]
        self.assertEqual(len(updates), 1, updates)
        self.assertIn("--key-id 1882108931318868", updates[0])
        self.assertIn("--scope-all", updates[0])
        self.assertEqual([c for c in self.writes() if "+openapi-key-create" in c], [])
        self.assertTrue(self.fake()["keys"][0]["config"]["request_scope"]["allow_all"])

        # 3) Running again when allow_all is already true does not call +openapi-key-update again.
        before = len(self.fake()["calls"])
        code, text2 = self.run_deploy("--yes", "--web-config", str(web_json))
        self.assertEqual(code, 0, text2)
        again = self.fake()["calls"][before:]
        self.assertFalse([c for c in again if "+openapi-key-update" in c], again)

    def test_existing_app_runs_pending_migrations_in_order_and_reapply_schema_works(self):
        os.environ["FAKE_MULTIENV"] = "1"
        self.out.mkdir(parents=True, exist_ok=True)
        key_path = self.out / "web-key.txt"
        key_path.write_text("existing-prod-secret\n", encoding="utf-8")
        key_path.chmod(0o600)
        web_json = self.out / "web.json"
        web_json.write_text(json.dumps({
            "base_url": "https://fake.example.com/app/app_demo01/openapi",
            "key_file": str(key_path),
            "direct": True,
            "poll_seconds": 0.5,
        }), encoding="utf-8")
        (self.out / "miaoda-deploy.json").write_text(json.dumps({
            "app_id": "app_demo01", "adopted": True, "database": True, "schema": True, "env": True, "scope": True,
            "migrations_applied": ["20261127-t876-blobs.sql", "20261201-sensitivity-indexes.sql"],
        }), encoding="utf-8")

        # 1. 仅按顺序补跑未执行过的后续迁移，并发布到 online，不覆盖密钥与直连配置
        code, text = self.run_deploy("--yes", "--web-config", str(web_json))
        self.assertEqual(code, 0, text)
        sql_calls = self.fake()["sql_calls"]
        self.assertEqual(len(sql_calls), 4)
        self.assertIn("idx_topics_number", sql_calls[0])
        self.assertIn("CREATE TABLE IF NOT EXISTS sync_tombstones", sql_calls[1])
        self.assertIn("FOR SELECT TO authenticated", sql_calls[1])
        self.assertIn("100000000042", sql_calls[1])
        self.assertIn("CREATE TABLE IF NOT EXISTS room_read_state", sql_calls[2])
        self.assertIn("idx_turns_feed_scopes", sql_calls[2])
        self.assertIn("idx_turns_room_at", sql_calls[2])
        self.assertIn("FOR ALL TO authenticated", sql_calls[2])
        self.assertIn("100000000042", sql_calls[2])
        self.assertIn("idx_turns_room_at_col", sql_calls[3])
        self.assertEqual(self.fake()["migrated"], 25)
        state = json.loads((self.out / "miaoda-deploy.json").read_text(encoding="utf-8"))
        self.assertEqual(state["migrations_applied"], [p.name for p in deploy.migration_files()])
        self.assertEqual(json.loads(web_json.read_text(encoding="utf-8"))["direct"], True)

        # 2. 再次重跑不再重复执行 +db-execute
        before = len(self.fake()["sql_calls"])
        code, text = self.run_deploy("--yes", "--web-config", str(web_json))
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.fake()["sql_calls"]), before)
        self.assertIn("迁移已是最新", text)

        # 3. 即使 schema=True，显式传 --reapply-schema 仍会重套完整 schema.sql 并发布到 online
        code, text = self.run_deploy("--yes", "--reapply-schema", "--web-config", str(web_json))
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.fake()["sql_calls"]), before + 1)
        self.assertEqual(self.fake()["sql_calls"][-1].count("CREATE TABLE IF NOT EXISTS"), len(deploy.TABLES))
        self.assertIn("重套", text)

    def test_step_schema_runs_pending_migrations_and_reapply_directly(self):
        """直接驱动 step_schema 验证已有应用按序补迁移、重跑幂等跳过、--reapply-schema 生效与全表接管不跳过迁移。"""
        import types
        os.environ["FAKE_MULTIENV"] = "1"
        self.out.mkdir(parents=True, exist_ok=True)
        args = types.SimpleNamespace(dry_run=False, yes=True, profile=None, reapply_schema=False)
        ctx = deploy.Ctx(
            args=args,
            out_dir=self.out,
            state_path=self.out / "miaoda-deploy.json",
            state={
                "app_id": "app_demo01",
                "adopted": True,
                "schema": True,
                "migrations_applied": ["20261127-t876-blobs.sql", "20261201-sensitivity-indexes.sql"],
            },
        )
        with contextlib.redirect_stdout(io.StringIO()):
            deploy.step_schema(ctx, "100000000042")
        sql_calls = self.fake()["sql_calls"]
        self.assertEqual(len(sql_calls), 4)
        self.assertIn("idx_topics_number", sql_calls[0])
        self.assertIn('CREATE POLICY "只有主人能看" ON sync_tombstones', sql_calls[1])
        self.assertIn('CREATE POLICY "只有主人能读写" ON room_read_state', sql_calls[2])
        self.assertIn("100000000042", sql_calls[2])
        self.assertNotIn("<OWNER_UID>", sql_calls[2])
        self.assertIn("idx_turns_room_at_col", sql_calls[3])
        self.assertEqual(self.fake()["migrated"], 25)
        self.assertEqual(ctx.state["migrations_applied"], [p.name for p in deploy.migration_files()])

        # 再跑一次不重复发 +db-execute
        with contextlib.redirect_stdout(io.StringIO()):
            deploy.step_schema(ctx, "100000000042")
        self.assertEqual(len(self.fake()["sql_calls"]), 4)

        # --reapply-schema 在 schema=True 时仍重套完整 schema.sql
        ctx.args.reapply_schema = True
        with contextlib.redirect_stdout(io.StringIO()):
            deploy.step_schema(ctx, "100000000042")
        self.assertEqual(len(self.fake()["sql_calls"]), 5)
        self.assertEqual(self.fake()["sql_calls"][-1].count("CREATE TABLE IF NOT EXISTS"), len(deploy.TABLES))

        # 已有全部表但无 schema 标记时，同样按序执行全部迁移而不跳过
        os.environ["FAKE_TABLES"] = ",".join(deploy.TABLES)
        Path(os.environ["FAKE_LARK_STATE"]).unlink(missing_ok=True)
        ctx2 = deploy.Ctx(
            args=types.SimpleNamespace(dry_run=False, yes=True, profile=None, reapply_schema=False),
            out_dir=self.out,
            state_path=self.out / "miaoda-deploy-2.json",
            state={"app_id": "app_demo01", "adopted": True},
        )
        with contextlib.redirect_stdout(io.StringIO()):
            deploy.step_schema(ctx2, "100000000042")
        self.assertEqual(len(self.fake()["sql_calls"]), len(deploy.migration_files()))
        self.assertTrue(ctx2.state["schema"])
        self.assertEqual(ctx2.state["migrations_applied"], [p.name for p in deploy.migration_files()])

    def test_existing_app_with_all_tables_still_runs_migrations_when_state_has_no_schema_flag(self):
        os.environ["FAKE_MULTIENV"] = "1"
        os.environ["FAKE_TABLES"] = ",".join(deploy.TABLES)
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "web-key.txt").write_text("existing-key\n", encoding="utf-8")
        (self.out / "miaoda-deploy.json").write_text(json.dumps({
            "app_id": "app_demo01", "adopted": True, "database": True, "env": True, "scope": True,
        }), encoding="utf-8")
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.fake()["sql_calls"]), len(deploy.migration_files()))
        self.assertIn('CREATE POLICY "只有主人能读写" ON room_read_state', self.fake()["sql_calls"][-2])
        self.assertIn("idx_turns_room_at_col", self.fake()["sql_calls"][-1])
        self.assertEqual(self.fake()["migrated"], 25)

    def test_pending_migration_not_marked_applied_when_online_publish_fails_and_retries_cleanly(self):
        os.environ["FAKE_MULTIENV"] = "1"
        os.environ["FAKE_FAIL"] = "db_migrate"
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "web-key.txt").write_text("existing-key\n", encoding="utf-8")
        initial = [p.name for p in deploy.migration_files()][:-1]
        (self.out / "miaoda-deploy.json").write_text(json.dumps({
            "app_id": "app_demo01", "adopted": True, "database": True, "schema": True, "env": True, "scope": True,
            "migrations_applied": initial,
        }), encoding="utf-8")
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 1, text)
        self.assertIn("online schema publish timed out", text)
        state = json.loads((self.out / "miaoda-deploy.json").read_text(encoding="utf-8"))
        # 发布到 online 失败时不得提前写入 migrations_applied，避免下次重跑永久跳过 online 迁库
        self.assertEqual(state["migrations_applied"], initial)
        self.assertEqual(self.fake().get("migrated", 0), 0)

        # 恢复后再跑：幂等重跑未发布迁移并完成 +db-env-migrate，且先迁库到 online 再 +release-create
        os.environ.pop("FAKE_FAIL", None)
        before_writes = len(self.writes())
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        state = json.loads((self.out / "miaoda-deploy.json").read_text(encoding="utf-8"))
        self.assertEqual(state["migrations_applied"], [p.name for p in deploy.migration_files()])
        self.assertEqual(self.fake()["migrated"], 25)
        second_writes = [c.split()[1] for c in self.writes()[before_writes:]]
        self.assertLess(second_writes.index("+db-execute"), second_writes.index("+db-env-migrate"))
        self.assertLess(second_writes.index("+db-env-migrate"), second_writes.index("+release-create"))

    def test_dry_run_for_pending_migrations_and_reapply_schema_writes_nothing(self):
        self.out.mkdir(parents=True, exist_ok=True)
        initial = [p.name for p in deploy.migration_files()][:-1]
        state_file = self.out / "miaoda-deploy.json"
        original_state = json.dumps({
            "app_id": "app_demo01", "adopted": True, "database": True, "schema": True, "env": True, "scope": True,
            "migrations_applied": initial,
        })
        state_file.write_text(original_state, encoding="utf-8")
        code, text = self.run_deploy("--dry-run")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.writes(), [])
        self.assertEqual(state_file.read_text(encoding="utf-8"), original_state)
        self.assertIn("4. 建表：[不执行]", text)
        self.assertIn(deploy.migration_files()[-1].name, text)

        code, text = self.run_deploy("--dry-run", "--reapply-schema")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.writes(), [])
        self.assertEqual(state_file.read_text(encoding="utf-8"), original_state)
        self.assertIn("4. 建表：[不执行] 将按 schema.sql 重套", text)

    def test_discovers_web_key_txt_in_out_dir_and_rejects_empty_key_or_corrupt_web_json(self):
        self.out.mkdir(parents=True, exist_ok=True)
        key_path = self.out / "web-key.txt"
        key_path.write_text("existing-key-in-outdir\n", encoding="utf-8")
        key_path.chmod(0o600)
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.fake()["keys"], [])
        self.assertEqual(json.loads((self.out / "web.json").read_text(encoding="utf-8"))["key_file"], str(key_path))

        # Corrupt web.json must fail cleanly with exit 2 and never be overwritten.
        (self.out / "web.json").write_text("{corrupt", encoding="utf-8")
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 2, text)
        self.assertIn("无法解析", text)
        self.assertEqual((self.out / "web.json").read_text(encoding="utf-8"), "{corrupt")

    def test_migrated_existing_repo_and_git_url_bypass_npm_12_init(self):
        os.environ["FAKE_NPM_VERSION"] = "12.2.1"
        remote = self._seed_remote_repo(with_spark_meta=False)
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "web-key.txt").write_text("existing-key\n", encoding="utf-8")
        (self.out / "miaoda-deploy.json").write_text(json.dumps({
            "app_id": "app_demo01", "adopted": True, "database": True, "schema": True, "env": True, "scope": True,
        }), encoding="utf-8")
        repo_dir = self.out / "repo" / "app_demo01"
        repo_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", "-b", "sprint/default", str(remote), str(repo_dir)], check=True)
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        self.assertNotIn("+init", " ".join(self.writes()))
        self.assertIn("推上去了", text)

        # Clone from git_url returned by apps +get when local repo does not exist yet (still under npm 12).
        subprocess.run(["rm", "-rf", str(repo_dir)], check=True)
        os.environ["FAKE_GIT_URL"] = str(remote)
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        self.assertNotIn("+init", " ".join(self.writes()))
        self.assertTrue((repo_dir / ".git").exists())

    def test_release_failure_canceled_unpushed_commit_and_corrupt_state_behave_safely(self):
        os.environ["FAKE_RELEASE"] = "failed"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 1, text)
        self.assertIn("发布失败", text)
        self.assertIn("vite build failed", text)
        self.assertFalse((self.out / "web.json").exists())

        # Canceled release terminates immediately with exit 1 instead of polling to timeout.
        os.environ["FAKE_RELEASE"] = "canceled"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 1, text)
        self.assertIn("canceled", text)

        # Release-create API error returns exit 1.
        os.environ.pop("FAKE_RELEASE", None)
        os.environ["FAKE_FAIL"] = "release_create"
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 1, text)

        # Unpushed local commit (ahead of origin/sprint/default) is pushed on retry even when working tree is clean.
        os.environ.pop("FAKE_FAIL", None)
        repo_dir = self.out / "repo" / "app_demo01"
        git_env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "--allow-empty", "-m", "pending local"], env=git_env, check=True)
        local_head = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], text=True, capture_output=True, check=True).stdout.strip()
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 0, text)
        remote_head = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "origin/sprint/default"], text=True, capture_output=True, check=True).stdout.strip()
        self.assertEqual(remote_head, local_head)

        # Corrupt miaoda-deploy.json returns exit 2 cleanly.
        (self.out / "miaoda-deploy.json").write_text("[]", encoding="utf-8")
        code, text = self.run_deploy("--yes")
        self.assertEqual(code, 2, text)
        self.assertIn("不是 JSON 对象", text)

    # ---- 私聊顶栏的「工作台」标签 ----

    CHAT = "oc_fake0000000000000000000000000001"
    PAGE = "https://fake.example.com/app/app_demo01"

    def covey_state(self, *, chat=True, profile="bot-prof", app_id="cli_fake"):
        state = self.tmp / "covey-state"
        state.mkdir(exist_ok=True)
        (state / "bot-identity.json").write_text(json.dumps({"app_id": app_id, "owner": OWNER, "profile": profile}))
        if chat:
            (state / "owner-chat.json").write_text(json.dumps({"owner": OWNER, "chat_id": self.CHAT}))
        return str(state)

    def tab_calls(self) -> list[str]:
        return self.fake().get("tab_calls", [])

    def workbench_tabs(self) -> list[dict]:
        return [t for t in self.fake().get("tabs", []) if t.get("tab_name") == "工作台"]

    def test_full_run_makes_the_built_in_tab_as_the_bot_and_rerun_changes_nothing(self):
        code, text = self.run_deploy("--yes", "--covey-state", self.covey_state())
        self.assertEqual(code, 0, text)
        self.assertEqual(self.tab_calls(), ["GET chat_tabs/list_tabs", "POST chat_tabs", "POST chat_tabs/sort_tabs"])
        self.assertIn("桌面端主页", text)  # 固定到主导航要手工开网页应用能力：只提示，不调接口
        self.assertIn(self.PAGE, text.split("桌面端主页")[1])
        tabs = self.workbench_tabs()
        self.assertEqual(len(tabs), 1)
        self.assertEqual(tabs[0]["tab_type"], "url")
        self.assertEqual(tabs[0]["tab_content"], {"url": self.PAGE})
        self.assertEqual([t["tab_id"] for t in self.fake()["tabs"]], ["1", tabs[0]["tab_id"], "2", "3"])  # 消息、工作台、其余原顺序
        self.assertIs(tabs[0]["tab_config"]["is_built_in"], True)  # 飞书内嵌打开，不跳外部浏览器
        api = [c for c in self.fake()["calls"] if c.startswith("api ")]
        self.assertTrue(all(" bot " in c and "--profile bot-prof" in c for c in api), api)  # 机器人身份和机器人的 profile，不是部署用的
        state = json.loads((self.out / "miaoda-deploy.json").read_text())
        self.assertEqual(state["chat_tab"]["tab_id"], tabs[0]["tab_id"])
        self.assertNotIn("_bot_profile", state)
        web_before = (self.out / "web.json").read_text()
        code, text = self.run_deploy("--yes", "--covey-state", self.covey_state())
        self.assertEqual(code, 0, text)
        self.assertEqual(self.tab_calls(), ["GET chat_tabs/list_tabs", "POST chat_tabs", "POST chat_tabs/sort_tabs", "GET chat_tabs/list_tabs"])  # 第二次只读，已在第 2 位不再排
        self.assertEqual(len(self.workbench_tabs()), 1)
        self.assertIn("没动", text)
        self.assertEqual((self.out / "web.json").read_text(), web_before)

    def test_changed_url_updates_in_place(self):
        covey = self.covey_state()
        self.run_deploy("--yes", "--covey-state", covey)
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", covey, "--page-url", "https://other.example.com/x")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.tab_calls()[-1], "POST chat_tabs/update_tabs")
        tabs = self.workbench_tabs()
        self.assertEqual(len(tabs), 1)
        self.assertEqual(tabs[0]["tab_content"]["url"], "https://other.example.com/x")
        self.assertIs(tabs[0]["tab_config"]["is_built_in"], True)

    def test_an_old_tab_without_is_built_in_is_updated_not_duplicated(self):
        os.environ["FAKE_TABS_SEED"] = "1"
        self.addCleanup(os.environ.pop, "FAKE_TABS_SEED", None)
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", self.covey_state(), "--page-url", self.PAGE)
        self.assertEqual(code, 0, text)
        self.assertEqual(self.tab_calls(), ["GET chat_tabs/list_tabs", "POST chat_tabs/update_tabs", "POST chat_tabs/sort_tabs"])
        tabs = self.workbench_tabs()
        self.assertEqual([(t["tab_id"], t["tab_content"]["url"], t["tab_config"]["is_built_in"]) for t in tabs], [("77", self.PAGE, True)])

    def test_dry_run_names_the_plan_and_calls_no_tab_api(self):
        code, text = self.run_deploy("--dry-run", "--covey-state", self.covey_state())
        self.assertEqual(code, 0, text)
        self.assertEqual(self.tab_calls(), [])
        self.assertFalse([c for c in self.fake()["calls"] if c.startswith("api ")])
        self.assertIn("is_built_in=true", text)
        self.assertIn("update_tabs", text)
        code, text = self.run_deploy("--only-chat-tab", "--dry-run", "--covey-state", self.covey_state(), "--page-url", self.PAGE)
        self.assertEqual(code, 0, text)
        self.assertEqual(self.tab_calls(), [])

    def test_no_owner_chat_yet_does_not_block_and_says_how_to_redo(self):
        code, text = self.run_deploy("--yes", "--covey-state", self.covey_state(chat=False))
        self.assertEqual(code, 0, text)
        self.assertIn("还没和机器人私聊过", text)
        self.assertIn("--only-chat-tab --yes", text)
        self.assertEqual(self.tab_calls(), [])
        self.assertTrue((self.out / "web.json").is_file())
        self.assertIn("全部做完", text)

    def test_missing_scope_does_not_block_and_names_it(self):
        os.environ["FAKE_TABS_WRITE"] = "deny"
        self.addCleanup(os.environ.pop, "FAKE_TABS_WRITE", None)
        code, text = self.run_deploy("--yes", "--covey-state", self.covey_state())
        self.assertEqual(code, 0, text)
        self.assertIn("im:chat.tabs:write_only", text)
        self.assertIn("--only-chat-tab --yes", text)
        self.assertIn("--covey-state", text)
        self.assertEqual(self.workbench_tabs(), [])
        state = json.loads((self.out / "miaoda-deploy.json").read_text())
        self.assertNotIn("chat_tab", state)
        self.assertEqual(json.loads((self.out / "web.json").read_text())["page_url"], self.PAGE)

    def test_other_api_errors_do_not_block_either(self):
        os.environ["FAKE_TABS_WRITE"] = "error"
        self.addCleanup(os.environ.pop, "FAKE_TABS_WRITE", None)
        code, text = self.run_deploy("--yes", "--covey-state", self.covey_state())
        self.assertEqual(code, 0, text)
        self.assertIn("invalid chat_id", text)
        self.assertNotIn("缺 im:chat.tabs:write_only", text)

    def test_unreadable_tabs_fall_back_to_the_recorded_tab_id(self):
        covey = self.covey_state()
        self.run_deploy("--yes", "--covey-state", covey)  # 先建好并记下 tab_id
        os.environ["FAKE_TABS_READ"] = "deny"
        self.addCleanup(os.environ.pop, "FAKE_TABS_READ", None)
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", covey, "--page-url", "https://other.example.com/y")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.tab_calls()[-2:], ["GET chat_tabs/list_tabs", "POST chat_tabs/update_tabs"])
        self.assertEqual([t["tab_content"]["url"] for t in self.workbench_tabs()], ["https://other.example.com/y"])

    def test_unreadable_tabs_with_tab_id_given_never_create_a_second(self):
        os.environ["FAKE_TABS_READ"] = "deny"
        os.environ["FAKE_TABS_SEED"] = "1"
        self.addCleanup(os.environ.pop, "FAKE_TABS_READ", None)
        self.addCleanup(os.environ.pop, "FAKE_TABS_SEED", None)
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", self.covey_state(), "--page-url", self.PAGE, "--tab-id", "77")
        self.assertEqual(code, 0, text)
        self.assertNotIn("POST chat_tabs", self.tab_calls())
        self.assertEqual(len(self.workbench_tabs()), 1)

    def test_a_profile_of_another_app_is_not_used(self):
        os.environ["FAKE_APP_ID"] = "cli_someone_else"
        self.addCleanup(os.environ.pop, "FAKE_APP_ID", None)
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", self.covey_state(), "--page-url", self.PAGE)
        self.assertEqual(code, 0, text)
        self.assertIn("不是同一个", text)
        self.assertEqual(self.tab_calls(), [])

    def test_no_known_bot_profile_asks_for_one(self):
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", self.covey_state(profile=""), "--page-url", self.PAGE)
        self.assertEqual(code, 0, text)
        self.assertIn("--bot-profile", text)
        self.assertEqual(self.tab_calls(), [])
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", self.covey_state(profile=""), "--page-url", self.PAGE,
                                     "--bot-profile", "given")
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.workbench_tabs()), 1)
        self.assertTrue(any("--profile given" in c for c in self.fake()["calls"] if c.startswith("api ")))

    def test_only_chat_tab_touches_nothing_else_and_reads_page_url_from_web_json(self):
        self.out.mkdir()
        (self.out / "web.json").write_text(json.dumps({"base_url": "https://x.example.com/openapi", "page_url": self.PAGE}))
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", self.covey_state())
        self.assertEqual(code, 0, text)
        self.assertEqual(self.writes(), [])
        self.assertFalse([c for c in self.fake()["calls"] if c.startswith("apps ")])
        self.assertEqual([t["tab_content"]["url"] for t in self.workbench_tabs()], [self.PAGE])

    def test_skip_chat_tab(self):
        code, text = self.run_deploy("--yes", "--covey-state", self.covey_state(), "--skip-chat-tab")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.tab_calls(), [])

    def test_sort_moves_only_the_workbench_next_to_the_message_tab(self):
        os.environ["FAKE_TABS_SEED"] = "1"  # 旧的「工作台」排在最后：消息、Pin、文件、工作台
        self.addCleanup(os.environ.pop, "FAKE_TABS_SEED", None)
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", self.covey_state(), "--page-url", self.PAGE)
        self.assertEqual(code, 0, text)
        self.assertEqual([t["tab_id"] for t in self.fake()["tabs"]], ["1", "77", "2", "3"])
        self.assertIn("第 2 位", text)
        calls = self.fake()["calls"]
        sort = [c for c in calls if "sort_tabs" in c][0]
        self.assertIn('"tab_ids": ["1", "77", "2", "3"]', sort)  # 全部标签的 ID，消息在内

    def test_already_second_means_no_sort_call_and_only_chat_tab_sorts_too(self):
        covey = self.covey_state()
        self.run_deploy("--only-chat-tab", "--yes", "--covey-state", covey, "--page-url", self.PAGE)
        before = len(self.tab_calls())
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", covey, "--page-url", self.PAGE)
        self.assertEqual(code, 0, text)
        self.assertEqual(self.tab_calls()[before:], ["GET chat_tabs/list_tabs"])
        self.assertIn("已经在第 2 位", text)

    def test_keep_tab_order_skips_sorting(self):
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", self.covey_state(), "--page-url", self.PAGE, "--keep-tab-order")
        self.assertEqual(code, 0, text)
        self.assertNotIn("POST chat_tabs/sort_tabs", self.tab_calls())

    def test_no_tab_list_in_the_response_skips_sorting_and_says_how_to_redo(self):
        os.environ["FAKE_TABS_NOLIST"] = "1"
        self.addCleanup(os.environ.pop, "FAKE_TABS_NOLIST", None)
        code, text = self.run_deploy("--only-chat-tab", "--yes", "--covey-state", self.covey_state(), "--page-url", self.PAGE)
        self.assertEqual(code, 0, text)
        self.assertNotIn("POST chat_tabs/sort_tabs", self.tab_calls())
        self.assertIn("没排", text)
        self.assertIn("--only-chat-tab --yes", text)

    def test_a_sort_error_does_not_block(self):
        os.environ["FAKE_TABS_SORT"] = "error"
        self.addCleanup(os.environ.pop, "FAKE_TABS_SORT", None)
        code, text = self.run_deploy("--yes", "--covey-state", self.covey_state())
        self.assertEqual(code, 0, text)
        self.assertIn("sort failed", text)
        self.assertIn("全部做完", text)
        self.assertEqual(len(self.workbench_tabs()), 1)

    def test_render_schema(self):
        sql = deploy.render_schema("100000000042")
        self.assertTrue(sql.startswith("BEGIN;"))
        self.assertTrue(sql.rstrip().endswith("COMMIT;"))
        self.assertEqual(sql.count("CREATE TABLE IF NOT EXISTS"), 12)
        self.assertEqual(sql.count("CREATE POLICY"), 24)
        self.assertNotIn("anon", sql)
        # 新建库一步到位，带上所有同步、统计、删除墓碑与分房水位索引
        for name in ("idx_turns_topic_seq", "idx_projects_touched", "idx_turns_relayed", "idx_turns_ended_at",
                     "idx_turns_feed_scopes", "idx_turns_room_at", "idx_turns_room_at_col", "idx_turns_room_at_null",
                     "idx_topics_touched", "idx_turns_touched", "idx_topics_number", "idx_topics_latest_summary_null",
                     "idx_outbox_topic_seq", "idx_questions_topic_created",
                     "idx_sync_tombstones_deleted_at", "idx_sync_tombstones_topic",
                     "idx_room_read_state_touched"):
            self.assertIn(f"CREATE INDEX IF NOT EXISTS {name} ", sql)
        with self.assertRaises(deploy.StepFailed):
            deploy.render_schema("1' OR '1'='1")


class MigrationTest(unittest.TestCase):
    """migrations/*.sql：老库升级用的迁移。和 schema.sql 不能漂移（迁移里建的索引 schema.sql 里要有一模一样的一句）。"""

    MIGRATIONS = HERE.parent / "migrations"

    @staticmethod
    def statements(path: Path) -> list[str]:
        lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.lstrip().startswith("--")]
        return lines

    def test_every_migration_is_one_transaction(self):
        files = sorted(self.MIGRATIONS.glob("*.sql"))
        self.assertTrue(files)
        for f in files:
            lines = self.statements(f)
            self.assertEqual(lines[0], "BEGIN;", f.name)
            self.assertEqual(lines[-1], "COMMIT;", f.name)
            self.assertNotIn("CONCURRENTLY", "\n".join(lines), f"{f.name}：事务里不能 CREATE INDEX CONCURRENTLY")

    def test_indexes_in_migrations_are_in_schema(self):
        schema = {ln.strip() for ln in deploy.SCHEMA.read_text(encoding="utf-8").splitlines()}
        for f in sorted(self.MIGRATIONS.glob("*.sql")):
            for ln in self.statements(f):
                if ln.startswith("CREATE INDEX"):
                    self.assertIn(ln, schema, f"{f.name} 建的索引 schema.sql 里没有：{ln}")

    def test_sensitivity_indexes(self):
        lines = self.statements(self.MIGRATIONS / "20261201-sensitivity-indexes.sql")
        body = lines[1:-1]
        self.assertEqual(len(body), 3)
        self.assertTrue(all(ln.startswith("CREATE INDEX IF NOT EXISTS ") for ln in body), body)
        joined = "\n".join(body)
        for name in ("idx_turns_topic_seq", "idx_projects_touched", "idx_turns_relayed"):
            self.assertIn(f" {name} ", joined)
        for bad in ("DROP", "ALTER", "DELETE", "UPDATE"):
            self.assertIsNone(re.search(rf"\b{bad}\b", joined, re.IGNORECASE), bad)
        # 部分索引的条件要和服务端查询写的一样，planner 才用得上
        wb_dir = deploy.WEB / "server" / "modules" / "workbench"
        query = (wb_dir / "workbench.room.ts").read_text(encoding="utf-8") + "\n" + (wb_dir / "workbench.room-read.ts").read_text(encoding="utf-8")
        self.assertIn("jsonb_typeof(u.data->'relayed_at') = 'number'", query)
        self.assertIn("WHERE jsonb_typeof(data->'relayed_at') = 'number'", joined)

    def test_selfhost_schema_has_the_same_indexes(self):
        selfhost = (deploy.WEB / "server" / "selfhost" / "schema.ts").read_text(encoding="utf-8")
        for name in ("idx_topics_touched", "idx_turns_touched", "idx_projects_touched", "idx_turns_relayed", "idx_turns_ended_at",
                     "idx_turns_feed_scopes", "idx_turns_room_at", "idx_turns_room_at_col", "idx_turns_room_at_null",
                     "idx_collabs_touched", "idx_topics_number", "idx_topics_latest_summary_null",
                     "idx_outbox_topic_seq", "idx_questions_topic_created",
                     "idx_sync_tombstones_deleted_at", "idx_sync_tombstones_topic",
                     "idx_room_read_state_touched"):
            self.assertIn(f"CREATE INDEX IF NOT EXISTS {name} ", selfhost)
        self.assertIn("CREATE TABLE IF NOT EXISTS room_read_state", selfhost)
        for tbl in ("projects", "topics", "turns", "questions", "collabs"):
            self.assertIn(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS ver bigint NOT NULL DEFAULT 0", selfhost)

    def test_ended_at_index_matches_stats_query(self):
        mig = "\n".join(self.statements(self.MIGRATIONS / "20261206-sync-ver-tombstones-ended-at.sql"))
        stats = (deploy.WEB / "server" / "modules" / "workbench" / "workbench.stats.ts").read_text(encoding="utf-8")
        self.assertIn("WHERE jsonb_typeof(data->'ended_at') = 'number'", mig)
        self.assertIn("jsonb_typeof(u.data->'ended_at') = 'number'", stats)
        self.assertIn("(u.data->>'ended_at')::double precision >", stats)

    def test_v76_migration_has_authenticated_rls_matching_schema(self):
        mig_lines = set(self.statements(self.MIGRATIONS / "20261206-sync-ver-tombstones-ended-at.sql"))
        schema_lines = {ln.strip() for ln in deploy.SCHEMA.read_text(encoding="utf-8").splitlines()}
        policy = "CREATE POLICY \"只有主人能看\" ON sync_tombstones AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');"
        self.assertIn('DROP POLICY IF EXISTS "只有主人能看" ON sync_tombstones;', mig_lines)
        self.assertIn(policy, mig_lines)
        self.assertIn(policy, schema_lines)
        rendered = deploy.render_migration(self.MIGRATIONS / "20261206-sync-ver-tombstones-ended-at.sql", "100000000042")
        self.assertIn("100000000042", rendered)
        self.assertNotIn("<OWNER_UID>", rendered)

    def test_v83_room_split_migration_has_authenticated_rls_and_indexes_matching_schema(self):
        mig = self.MIGRATIONS / "20261208-t1661-room-split.sql"
        mig_lines = set(self.statements(mig))
        schema_lines = {ln.strip() for ln in deploy.SCHEMA.read_text(encoding="utf-8").splitlines()}
        policy = (
            "CREATE POLICY \"只有主人能读写\" ON room_read_state AS PERMISSIVE FOR ALL TO authenticated "
            "USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>') "
            "WITH CHECK (current_setting('app.user_id', TRUE) = '<OWNER_UID>');"
        )
        self.assertIn('DROP POLICY IF EXISTS "只有主人能读写" ON room_read_state;', mig_lines)
        self.assertIn(policy, mig_lines)
        self.assertIn(policy, schema_lines)
        for idx in (
            "CREATE INDEX IF NOT EXISTS idx_turns_feed_scopes ON turns USING GIN ((data->'feed_scopes')) WHERE jsonb_typeof(data->'feed_scopes') = 'array';",
            "CREATE INDEX IF NOT EXISTS idx_turns_room_at ON turns(((data->>'room_at')::double precision) DESC) WHERE jsonb_typeof(data->'room_at') = 'number';",
            "CREATE INDEX IF NOT EXISTS idx_room_read_state_touched ON room_read_state(_updated_at);",
        ):
            self.assertIn(idx, mig_lines)
            self.assertIn(idx, schema_lines)
        rendered = deploy.render_migration(mig, "100000000042")
        self.assertEqual(rendered.count("100000000042"), 2)
        self.assertNotIn("<OWNER_UID>", rendered)


class WebRevisionTest(unittest.TestCase):
    """web_revision() 优先读取 release 根的 RELEASE_MANIFEST，绝不跨目录向上拾取父仓库 git 提交号。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="covey-webrev-test-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])

    def init_git(self, repo: Path) -> str:
        repo.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
        (repo / "marker.txt").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "add", "marker.txt"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=repo, text=True, capture_output=True, check=True).stdout.strip()

    def test_prefers_release_manifest_over_parent_git_repo(self):
        from unittest import mock
        parent_sha = self.init_git(self.tmp)
        release = self.tmp / "releases" / "130648c3-6607c8fe"
        web_dir = release / "web"
        web_dir.mkdir(parents=True)
        (release / "RELEASE_MANIFEST").write_text(
            "core 130648c3c1b10075572b048c6fe785540328a0d8\nextension 6607c8feeaa907ade4d485ce109bd47c21826403 covey_internal\n",
            encoding="utf-8",
        )
        with mock.patch.object(deploy, "WEB", web_dir):
            rev = deploy.web_revision()
        self.assertEqual(rev, "130648c3")
        self.assertNotEqual(rev, parent_sha)

    def test_does_not_climb_into_parent_git_repo_when_manifest_missing(self):
        from unittest import mock
        parent_sha = self.init_git(self.tmp)
        web_dir = self.tmp / "releases" / "plain" / "web"
        web_dir.mkdir(parents=True)
        with mock.patch.object(deploy, "WEB", web_dir):
            rev = deploy.web_revision()
        self.assertEqual(rev, "本地")
        self.assertNotEqual(rev, parent_sha)

    def test_reads_git_head_for_normal_repo_checkout(self):
        from unittest import mock
        checkout = self.tmp / "covey"
        sha = self.init_git(checkout)
        web_dir = checkout / "web"
        web_dir.mkdir()
        with mock.patch.object(deploy, "WEB", web_dir):
            self.assertEqual(deploy.web_revision(), sha)


if __name__ == "__main__":
    unittest.main()
