"""Tests for scripts/review_preflight.py: baseline snapshot cache, conditional gating, and parallel preflight."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from support import REPO

_spec = importlib.util.spec_from_file_location("review_preflight_script", REPO / "scripts" / "review_preflight.py")
rp = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = rp
_spec.loader.exec_module(rp)


class CacheAndGatingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_baseline_cache_roundtrip_and_full_covers_selected(self):
        sha = "a" * 40
        self.assertIsNone(rp.load_baseline_cache(self.root, sha, "sel-123456789abc"))
        saved = rp.save_baseline_cache(self.root, sha, "full", {"ok": True, "wall_seconds": 42.5})
        self.assertTrue(saved.is_file())
        hit = rp.load_baseline_cache(self.root, sha, "sel-123456789abc")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["matched_scope"], "full")
        self.assertEqual(hit["wall_seconds"], 42.5)

    def test_scope_digest_never_returns_full_for_non_full_run(self):
        self.assertEqual(rp.scope_digest(True), "full")
        self.assertEqual(rp.scope_digest(True, ["test_a"]), "full")
        self.assertEqual(rp.scope_digest(False, None), "diff")
        self.assertEqual(rp.scope_digest(False, []), "diff")
        sel = rp.scope_digest(False, ["test_b", "test_a"])
        self.assertTrue(sel.startswith("sel-"))
        self.assertEqual(sel, rp.scope_digest(False, ["test_a", "test_b"]))

    def test_verify_baseline_without_full_never_pollutes_full_cache(self):
        sha = "d" * 40
        calls = []

        def fake_py(tree, **kw):
            calls.append(kw)
            return {"ok": True, "wall_seconds": 1.0, "failing_modules": []}

        @rp.contextlib.contextmanager
        def fake_wt(repo, ref, link_node_modules=True):
            yield repo

        # Empty diff-selected modules: must NOT write a "full" cache file.
        with (
            mock.patch.object(rp, "resolve_base", return_value=sha),
            mock.patch.object(rp, "changed_files", return_value=[]),
            mock.patch.object(rp, "select_modules_for_diff", return_value=[]),
            mock.patch.object(rp, "run_python_tests", side_effect=fake_py),
            mock.patch.object(rp, "temp_worktree", side_effect=fake_wt),
        ):
            report = rp.preflight(REPO, rp.PreflightOptions(base=sha, cache_dir=self.root, verify_baseline_on_miss=True))
        self.assertEqual(report["baseline"]["source"], "skipped_empty_scope")
        self.assertIsNone(rp.load_baseline_cache(self.root, sha, "full"))
        self.assertEqual(list(self.root.glob("*.json")), [])

        # Non-empty selected subset: writes sel-<hash> cache only, never "full".
        calls.clear()
        with (
            mock.patch.object(rp, "resolve_base", return_value=sha),
            mock.patch.object(rp, "changed_files", return_value=["covey/app/steward.py"]),
            mock.patch.object(rp, "select_modules_for_diff", return_value=["test_alpha"]),
            mock.patch.object(rp, "run_python_tests", side_effect=fake_py),
            mock.patch.object(rp, "temp_worktree", side_effect=fake_wt),
        ):
            report = rp.preflight(REPO, rp.PreflightOptions(base=sha, cache_dir=self.root, verify_baseline_on_miss=True))
        self.assertEqual(report["baseline"]["source"], "fresh_run")
        self.assertIsNone(rp.load_baseline_cache(self.root, sha, "full"))
        self.assertIsNotNone(rp.load_baseline_cache(self.root, sha, rp.scope_digest(False, ["test_alpha"])))
        self.assertEqual(calls[1]["modules"], ["test_alpha"])
        self.assertFalse(calls[1]["full"])

    def test_run_cross_release_invokes_run_and_compare_subcommands(self):
        seen_cmds = []

        def fake_run(cmd, **kw):
            seen_cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="all equal\n", stderr="")

        with (
            mock.patch.object(rp.Path, "is_dir", return_value=True),
            mock.patch.object(rp, "_cross_release_out_dir", return_value=self.root / "xrel-out"),
            mock.patch.object(rp.subprocess, "run", side_effect=fake_run),
        ):
            res = rp.run_cross_release(REPO, "origin/cmy/main", jobs=4)
        self.assertTrue(res["ok"])
        self.assertEqual(len(seen_cmds), 2)
        self.assertEqual(seen_cmds[0][3:6], ["run", "--old", "origin/cmy/main"])
        self.assertIn("--out", seen_cmds[0])
        self.assertIn("--jobs", seen_cmds[0])
        self.assertEqual(seen_cmds[1][3], "compare")

    def test_conditional_web_and_cross_release_gates(self):
        self.assertFalse(rp.needs_web(["covey/core/state.py", "tests/test_state.py"]))
        self.assertTrue(rp.needs_web(["web/client/src/cv/room.ts"]))
        self.assertFalse(rp.needs_cross_release(["covey/cards/ui.py"]))
        self.assertTrue(rp.needs_cross_release(["covey/core/run_dir.py"]))
        self.assertTrue(rp.needs_cross_release(["tests/golden/run_dir.json"]))

    def test_preflight_uses_cache_and_skips_unrelated_stages(self):
        sha = "b" * 40
        rp.save_baseline_cache(self.root, sha, "full", {"ok": True, "wall_seconds": 30.0})
        many_files = [f"covey/app/m{i}.py" for i in range(60)]
        with (
            mock.patch.object(rp, "resolve_base", return_value=sha),
            mock.patch.object(rp, "changed_files", return_value=many_files),
            mock.patch.object(rp, "select_modules_for_diff", return_value=["test_steward"]),
            mock.patch.object(rp, "run_python_tests", return_value={"ok": True, "wall_seconds": 4.2, "failing_modules": []}) as py_run,
            mock.patch.object(rp, "run_web_checks") as web_run,
            mock.patch.object(rp, "run_cross_release") as xrel_run,
        ):
            report = rp.preflight(REPO, rp.PreflightOptions(base=sha, cache_dir=self.root, live_release=self.root))
        self.assertTrue(report["ok"])
        self.assertEqual(report["baseline"]["source"], "cache")
        self.assertTrue(report["web"]["skipped"])
        self.assertTrue(report["cross_release"]["skipped"])
        self.assertTrue(report["changed_files_truncated"])
        self.assertIn("+10 more files truncated", report["changed_files"][-1])
        py_run.assert_called_once()
        web_run.assert_not_called()
        xrel_run.assert_not_called()

    def test_preflight_runs_targeted_baseline_only_for_failing_modules(self):
        sha = "c" * 40
        calls = []

        def fake_py(tree, **kw):
            calls.append(kw)
            return {"ok": False, "wall_seconds": 1.1, "failing_modules": ["test_alpha"]}

        @rp.contextlib.contextmanager
        def fake_wt(repo, ref, link_node_modules=True):
            yield repo

        with (
            mock.patch.object(rp, "resolve_base", return_value=sha),
            mock.patch.object(rp, "changed_files", return_value=["covey/app/steward.py", "web/scripts/a.test.mjs"]),
            mock.patch.object(rp, "select_modules_for_diff", return_value=["test_alpha"]),
            mock.patch.object(rp, "run_python_tests", side_effect=fake_py),
            mock.patch.object(rp, "run_web_checks", return_value={"ok": True, "wall_seconds": 0.8, "steps": []}) as web_run,
            mock.patch.object(rp, "temp_worktree", side_effect=fake_wt),
        ):
            report = rp.preflight(REPO, rp.PreflightOptions(base=sha, cache_dir=self.root))
        self.assertFalse(report["ok"])
        self.assertEqual(report["baseline"]["source"], "targeted_diff")
        self.assertEqual(report["baseline"]["modules"], ["test_alpha"])
        web_run.assert_called_once()
        self.assertEqual(len(calls), 2)

    def test_temp_worktree_creates_and_cleans_up(self):
        repo = self.root / "repo"
        repo.mkdir()
        (repo / "a.txt").write_text("v1\n")
        (repo / "web" / "client" / "node_modules").mkdir(parents=True)
        (repo / "web" / "client" / "a.txt").write_text("x\n")
        env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@localhost",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@localhost"}
        for cmd in (["init", "-q", "-b", "main"], ["add", "a.txt", "web/client/a.txt"], ["commit", "-q", "-m", "init"]):
            subprocess.run(["git", *cmd], cwd=repo, env=env, check=True, capture_output=True)
        with rp.temp_worktree(repo, "HEAD") as wt:
            self.assertTrue((wt / "a.txt").is_file())
            self.assertTrue((wt / "web" / "client" / "node_modules").is_symlink())
            seen_wt = wt
        self.assertFalse(seen_wt.exists())

    def test_run_python_tests_strips_closing_paren_from_module_level_errors(self):
        fake_output = "\n".join([
            "======================================================================",
            "ERROR: tearDownModule (test_harness_switch)",
            "----------------------------------------------------------------------",
            "ERROR: tearDownModule (test_launch)",
            "ERROR: setUpClass (test_alpha.AlphaTests)",
            "FAIL: test_one (test_beta.BetaTests.test_one)",
            "FAIL: test_two (tests.test_gamma.GammaTests.test_two)",
            "ERROR: test_crash (exit code 1)",
            "FAIL: test_dup (test_beta.BetaTests.test_dup)",
        ])
        fake_proc = subprocess.CompletedProcess(["python3"], 1, stdout=fake_output, stderr="")
        with mock.patch.object(rp.subprocess, "run", return_value=fake_proc):
            res = rp.run_python_tests(REPO)
        self.assertFalse(res["ok"])
        self.assertEqual(
            res["failing_modules"],
            ["test_harness_switch", "test_launch", "test_alpha", "test_beta", "test_gamma"],
        )

    def test_run_web_checks_caps_node_test_concurrency_by_web_test_jobs(self):
        tree = self.root / "web-multi"
        scripts_dir = tree / "web" / "scripts"
        scripts_dir.mkdir(parents=True)
        for name in ("a.test.mjs", "b.test.mjs", "c.test.mjs"):
            (scripts_dir / name).write_text("", encoding="utf-8")
        seen_cmds: list[list[str]] = []

        def fake_run(cmd, **kw):
            seen_cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

        with (
            mock.patch.object(rp, "WEB_TEST_JOBS", 2),
            mock.patch.object(rp.shutil, "which", side_effect=lambda name: "/usr/bin/node" if name == "node" else None),
            mock.patch.object(rp.subprocess, "run", side_effect=fake_run),
        ):
            res = rp.run_web_checks(tree)
        self.assertTrue(res["ok"])
        self.assertEqual(len(seen_cmds), 1)
        self.assertEqual(seen_cmds[0][:3], ["/usr/bin/node", "--test", "--test-concurrency=2"])
        self.assertEqual(res["steps"][0]["concurrency"], 2)

    def test_run_web_checks_respects_lower_jobs_arg_and_caps_higher_jobs_arg(self):
        tree = self.root / "web-jobs"
        scripts_dir = tree / "web" / "scripts"
        scripts_dir.mkdir(parents=True)
        for idx in range(5):
            (scripts_dir / f"t{idx}.test.mjs").write_text("", encoding="utf-8")
        seen_cmds: list[list[str]] = []

        def fake_run(cmd, **kw):
            seen_cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

        with (
            mock.patch.object(rp, "WEB_TEST_JOBS", 3),
            mock.patch.object(rp.shutil, "which", side_effect=lambda name: "/usr/bin/node" if name == "node" else None),
            mock.patch.object(rp.subprocess, "run", side_effect=fake_run),
        ):
            res_low = rp.run_web_checks(tree, jobs=2)
            res_high = rp.run_web_checks(tree, jobs=16)
        self.assertTrue(res_low["ok"])
        self.assertTrue(res_high["ok"])
        self.assertIn("--test-concurrency=2", seen_cmds[0])
        self.assertEqual(res_low["steps"][0]["concurrency"], 2)
        self.assertIn("--test-concurrency=3", seen_cmds[1])
        self.assertEqual(res_high["steps"][0]["concurrency"], 3)
        # Never exceeds file count even when cap is larger.
        self.assertEqual(rp.web_test_concurrency(2, jobs=None), min(rp.test_host.JOBS, 2))

    def test_run_web_checks_omits_concurrency_flag_for_single_file(self):
        tree = self.root / "web-single"
        scripts_dir = tree / "web" / "scripts"
        scripts_dir.mkdir(parents=True)
        (scripts_dir / "only.test.mjs").write_text("", encoding="utf-8")
        seen_cmds: list[list[str]] = []

        def fake_run(cmd, **kw):
            seen_cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

        self.assertIsNone(rp.web_test_concurrency(1, jobs=4))
        with (
            mock.patch.object(rp, "WEB_TEST_JOBS", 4),
            mock.patch.object(rp.shutil, "which", side_effect=lambda name: "/usr/bin/node" if name == "node" else None),
            mock.patch.object(rp.subprocess, "run", side_effect=fake_run),
        ):
            res = rp.run_web_checks(tree, jobs=4)
        self.assertTrue(res["ok"])
        self.assertEqual(len(seen_cmds), 1)
        self.assertFalse(any(arg.startswith("--test-concurrency=") for arg in seen_cmds[0]))
        self.assertNotIn("concurrency", res["steps"][0])

    def test_preflight_forwards_jobs_to_run_web_checks_and_preserves_core_invariants(self):
        sha = "e" * 40
        rp.save_baseline_cache(self.root, sha, "full", {"ok": True, "wall_seconds": 10.0})
        seen_py: list[dict] = []

        def fake_py(tree, **kw):
            seen_py.append(kw)
            return {"ok": True, "wall_seconds": 1.0, "failing_modules": []}

        with (
            mock.patch.object(rp, "resolve_base", return_value=sha),
            mock.patch.object(rp, "changed_files", return_value=["covey/core/statuses.py", "web/package.json"]),
            mock.patch.object(rp, "select_modules_for_diff", return_value=["test_statuses"]),
            mock.patch.object(rp, "run_python_tests", side_effect=fake_py),
            mock.patch.object(rp, "run_web_checks", return_value={"ok": True, "wall_seconds": 0.5, "steps": []}) as web_run,
        ):
            report = rp.preflight(REPO, rp.PreflightOptions(base=sha, cache_dir=self.root, jobs=2))
        self.assertTrue(report["ok"])
        self.assertTrue(report["core_invariants"]["triggered"])
        self.assertEqual(report["core_invariants"]["modules"], ["test_core_invariants"])
        self.assertIn("test_core_invariants", seen_py[0]["modules"])
        self.assertIn("test_statuses", seen_py[0]["modules"])
        web_run.assert_called_once_with(REPO, (), jobs=2)


if __name__ == "__main__":
    unittest.main()
