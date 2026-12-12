"""scripts/deploy_bridge.sh --ext-repo --check-only on the fake state directory of tests/support/deploy.py: the release
id, the commits in the result, core.lock and the environment pre-checks, a personal extension under the data home. Each
check packs this checkout's core into a release, so these were the slowest half of tests/test_tooling_scripts.py: a module
of their own, run beside it."""

import subprocess
import unittest
from pathlib import Path

from covey.service.manager import runtime_environment
from support import REPO
from support.deploy import EXT_FILES, DeployFixture, make_repo


class DeployExtensionTests(DeployFixture):
    """deploy_bridge.sh --ext-repo: release id, commits in the result, core.lock and environment pre-checks
    (--check-only on the fake state directory of DeployScriptTests; the core is this checkout)."""

    def setUp(self):
        super().setUp()
        self.head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip()
        self.ext = self.root / "ext"
        self.ext_sha = make_repo(self.ext, {**EXT_FILES, "core.lock": f"# c\n{self.head[:8]}\n"})
        self.base = ["--check-only", "--workdir", str(self.workdir), "--profile", "bot", "--"]
        self.tail = ["--sandbox", "danger-full-access"]

    def check(self, *extra, env=None):
        return self.deploy(*self.base[:-1], *extra, "--", *self.tail, env=env)

    def test_without_an_extension_the_result_has_no_extension_fields(self):
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertNotIn("release_id", out)
        self.assertNotIn("ext_commits", out)
        self.assertNotIn("core_lock_mismatch", out["pre"])
        self.assertEqual(out["release"], str(self.data / "releases" / self.head))

    def test_an_extension_names_the_release_after_both_commits_and_keeps_the_core_commit(self):
        code, out = self.check("--ext-repo", str(self.ext))
        self.assertEqual(code, 0, out)
        self.assertEqual((out["commit"], out["ext_commits"], out["release_id"]),
                         (self.head, [self.ext_sha], f"{self.head[:8]}-{self.ext_sha[:8]}"))
        self.assertEqual(out["release"], str(self.data / "releases" / out["release_id"]))
        self.assertFalse((self.data / "releases").exists())
        second = self.root / "ext2"
        sha2 = make_repo(second, {**EXT_FILES, "core.lock": f"{self.head[:8]}\n"})
        code, out = self.check("--ext-repo", str(self.ext), "--ext-commit", "HEAD", "--ext-repo", str(second))
        self.assertEqual(out["release_id"], f"{self.head[:8]}-{self.ext_sha[:8]}-{sha2[:8]}")

    def test_the_extensions_own_checks_run_in_the_release_and_block_unless_allowed(self):
        code, out = self.check("--ext-repo", str(self.ext))
        self.assertEqual((code, out["pre"]["extension_checks"], out["pre"]["extension_notes"]), (0, [], []), out)
        checked = self.root / "checked"
        make_repo(checked, {**EXT_FILES, "core.lock": f"{self.head[:8]}\n",
                            "acme_ext/manifest.py": 'HARNESSES = {}\nHOOKS = {"deploy_check": "acme_ext.check"}\n',
                            "acme_ext/check.py": "import os\n"
                            "def check(config):\n"
                            "    return {'problems': ['wrong revision'], 'notes': [f'{config} {os.getcwd()}']}\n"})
        code, out = self.check("--ext-repo", str(checked))
        self.assertEqual((code, out["ok"]), (1, False), out)
        self.assertIn("extension_checks", out["error"])
        self.assertEqual(out["pre"]["extension_checks"], ["acme_ext: wrong revision"])
        config, where = out["pre"]["extension_notes"][0].removeprefix("acme_ext: ").split()
        self.assertEqual(config, str(self.data / "harnesses.json"))
        self.assertTrue(where.startswith(out["run_dir"]), where)  # Assembled in the run dir, not under releases/,
        self.assertFalse(Path(where).exists())  # and removed after.
        self.assertFalse((self.data / "releases").exists())
        code, out = self.check("--ext-repo", str(checked), "--allow-extension-checks")
        self.assertEqual((code, out["ok"]), (0, True), out)

    def test_a_core_lock_naming_another_commit_blocks_unless_allowed(self):
        other = self.root / "other"
        make_repo(other, {**EXT_FILES, "core.lock": "deadbeef\n"})
        code, out = self.check("--ext-repo", str(other))
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertEqual(len(out["pre"]["core_lock_mismatch"]), 1)
        self.assertIn("core_lock_mismatch", out["error"])
        code, out = self.check("--ext-repo", str(other), "--allow-core-mismatch")
        self.assertEqual((code, out["ok"]), (0, True), out)
        self.assertTrue(out["pre"]["core_lock_mismatch"])

    def test_the_extension_variables_in_the_manifest_or_the_shell_block(self):
        for what, kept, shell in (("manifest", {"LARK_BRIDGE_EXTENSION_PATH": "/x"}, {}),
                                  ("shell", {}, {"COVEY_EXTENSIONS": ""})):
            with self.subTest(what):
                env = {**self.env, **shell}
                self.manifest({**runtime_environment(env), **kept}, self.args)
                code, out = self.check("--ext-repo", str(self.ext), env=env)
                self.assertEqual((code, out["ok"]), (1, False), out)
                self.assertIn("extension_env", out["error"])
                self.assertIn("EXTENSION", " ".join(out["pre"]["extension_env"]))

    def personal(self, name="mine", files=None):
        """A personal extension checkout under the data home's extensions/ (covey/service/personal_extensions.py)."""
        path = self.data / "extensions" / name
        sha = make_repo(path, files or {"covey_mine/manifest.py": "HARNESSES = {}\n", "covey_mine/__init__.py": ""})
        for each in (path, path / ".git"):
            each.chmod(0o755)
        return path, sha

    def test_a_personal_extension_under_the_data_home_is_packed_after_the_extensions(self):
        (self.data / "extensions").mkdir(parents=True)
        (self.data / "extensions" / "enabled").write_text("-other\n")  # covey_plugins.py's choices: not a checkout.
        loose = self.data / "extensions" / "loose"
        (loose / "covey_loose").mkdir(parents=True)
        (loose / "covey_loose" / "manifest.py").write_text("HARNESSES = {}\n")
        mine, sha = self.personal()
        (mine / "notes.txt").write_text("not committed\n")
        code, out = self.check("--ext-repo", str(self.ext))
        self.assertEqual(code, 0, out)
        self.assertEqual((out["ext_commits"], out["release_id"]),
                         ([self.ext_sha], f"{self.head[:8]}-{self.ext_sha[:8]}-{sha[:8]}"))
        self.assertEqual(out["personal_extensions"], [{"path": str(mine), "commit": sha, "packages": ["covey_mine"]}])
        self.assertEqual(out["pre"]["extension_checks"], [])  # Assembled with it and imported.
        self.assertEqual(out["pre"]["personal_problems"], [])
        notes = " ".join(out["pre"]["personal_notes"])
        self.assertIn(f"{loose}: not a git checkout", notes)
        (mine / "covey_mine" / "manifest.py").write_text("HARNESSES = {'x': 1}\n")
        code, out = self.check("--ext-repo", str(self.ext))
        self.assertIn("changes not committed are not packed", " ".join(out["pre"]["personal_notes"]))
        # A core-only deploy packs it too; the same checkout given as --ext-repo is not packed twice.
        code, out = self.check()
        self.assertEqual((code, out["release_id"], out["ext_commits"]), (0, f"{self.head[:8]}-{sha[:8]}", []), out)
        code, out = self.check("--ext-repo", str(mine))
        self.assertEqual((code, out["release_id"]), (0, f"{self.head[:8]}-{sha[:8]}"), out)
        self.assertNotIn("personal_extensions", out)
        # A checkout others can write stops the deploy.
        mine.chmod(0o775)
        code, out = self.check()
        self.assertEqual((code, out["ok"]), (1, False), out)
        self.assertIn("personal_problems", out["error"])
        self.assertIn("chmod go-w", out["pre"]["personal_problems"][0])

    def test_a_broken_personal_extension_stops_the_check_and_is_named_with_the_command_that_turns_it_off(self):
        _, sha = self.personal(files={"covey_mine/manifest.py": "HOOKS = {'claude_turn': 'covey_mine.turn'}\n",
                                      "covey_mine/__init__.py": "",
                                      "covey_mine/turn.py": "from covey.core.extensions import no_such_name\n"})
        code, out = self.check()
        self.assertEqual((code, out["ok"]), (1, False), out)
        self.assertIn("extension_checks", out["error"])
        [problem] = out["pre"]["extension_checks"]
        self.assertTrue(problem.startswith("covey_mine: cannot import hook claude_turn (covey_mine.turn): ImportError"), problem)
        command = out["pre"]["extension_disable"]["covey_mine"]
        self.assertTrue(command.endswith("bin/covey_plugins.py disable covey_mine"), command)
        done = subprocess.run(["bash", "-c", command], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        code, out = self.check()  # Turned off for this deployment: packed, not imported, the deploy goes on.
        self.assertEqual((code, out["ok"], out["release_id"]), (0, True, f"{self.head[:8]}-{sha[:8]}"), out)
        self.assertNotIn("extension_disable", out["pre"])

    def test_nested_extensions_layout_is_recognized_as_ext_repo_package(self):
        nested_ext = self.root / "nested-ext-repo"
        make_repo(nested_ext, {
            "core.lock": self.head + "\n",
            "extensions/enabled": "covey_nested\n",
            "extensions/covey_nested/__init__.py": "",
            "extensions/covey_nested/manifest.py": "HOOKS = {'claude_turn': 'covey_nested.turn'}\n",
            "extensions/covey_nested/turn.py": "from covey.core.extensions import no_such_symbol\n",
        })
        self.personal(files={
            "covey_mine/manifest.py": "HOOKS = {'claude_turn': 'covey_mine.turn'}\n",
            "covey_mine/__init__.py": "",
            "covey_mine/turn.py": "from covey.core.extensions import no_such_symbol\n",
        })
        code, out = self.check("--ext-repo", str(nested_ext))
        self.assertEqual((code, out["ok"]), (1, False), out)
        self.assertIn("extension_checks", out["error"])
        # Official nested --ext-repo package must not be misclassified as a personal extension in extension_disable.
        self.assertNotIn("covey_nested", out["pre"].get("extension_disable", {}))
        self.assertIn("covey_mine", out["pre"].get("extension_disable", {}))

    def test_bash_env_in_the_shell_is_said(self):
        startup = self.root / "bashrc"
        startup.write_text('export PATH="/absolute/login/bin:$PATH"\n')
        code, out = self.check(env={**self.env, "BASH_ENV": str(startup)})
        self.assertEqual((code, out["ok"]), (1, False), out)
        self.assertEqual(out["pre"]["env_value_diff"], ["PATH"])
        self.assertEqual(out["pre"]["shell_startup_env"], ["BASH_ENV"])
        self.assertIn("env -u BASH_ENV -u ENV", out["pre"]["shell_startup_note"])
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertNotIn("shell_startup_env", out["pre"])

    def test_check_only_does_not_report_retired_switches_on(self):
        code, out = self.check("--allow-rollback")
        self.assertEqual(code, 0, out)
        self.assertNotIn("switches_on", out["pre"])

    def test_a_missing_checkout_or_commit_or_an_orphan_ext_commit_is_a_usage_error(self):
        code, out = self.check("--ext-repo", str(self.root / "nowhere"))
        self.assertEqual(code, 2)
        self.assertIn("not a git checkout", out["error"])
        code, out = self.check("--ext-repo", str(self.ext), "--ext-commit", "nosuchrev")
        self.assertEqual(code, 2)
        self.assertIn("not a commit", out["error"])
        code, out = self.check("--ext-commit", "HEAD")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
