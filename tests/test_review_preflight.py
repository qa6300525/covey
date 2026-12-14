"""Tests for scripts/review_preflight.py: baseline snapshot cache, conditional gating, and parallel preflight."""
from __future__ import annotations

import importlib.util
import json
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

    def test_conditional_web_and_cross_release_gates(self):
        self.assertFalse(rp.needs_web(["covey/core/state.py", "tests/test_state.py"]))
        self.assertTrue(rp.needs_web(["web/client/src/cv/room.ts"]))
        self.assertFalse(rp.needs_cross_release(["covey/cards/ui.py"]))
        self.assertTrue(rp.needs_cross_release(["covey/core/run_dir.py"]))
        self.assertTrue(rp.needs_cross_release(["tests/golden/run_dir.json"]))

    def test_preflight_uses_cache_and_skips_unrelated_stages(self):
        sha = "b" * 40
        rp.save_baseline_cache(self.root, sha, "full", {"ok": True, "wall_seconds": 30.0})
        with (
            mock.patch.object(rp, "resolve_base", return_value=sha),
            mock.patch.object(rp, "changed_files", return_value=["covey/app/steward.py"]),
            mock.patch.object(rp, "run_python_tests", return_value={"ok": True, "wall_seconds": 4.2, "failing_modules": []}) as py_run,
            mock.patch.object(rp, "run_web_checks") as web_run,
            mock.patch.object(rp, "run_cross_release") as xrel_run,
        ):
            report = rp.preflight(REPO, base=sha, cache_dir=self.root, live_release=self.root)
        self.assertTrue(report["ok"])
        self.assertEqual(report["baseline"]["source"], "cache")
        self.assertTrue(report["web"]["skipped"])
        self.assertTrue(report["cross_release"]["skipped"])
        py_run.assert_called_once()
        web_run.assert_not_called()
        xrel_run.assert_not_called()

    def test_preflight_runs_targeted_baseline_only_for_failing_modules(self):
        sha = "c" * 40
        calls = []

        def fake_py(tree, **kw):
            calls.append(kw)
            if kw.get("modules"):
                return {"ok": False, "wall_seconds": 1.1, "failing_modules": ["test_alpha"]}
            return {"ok": False, "wall_seconds": 3.2, "failing_modules": ["test_alpha"]}

        @rp.contextlib.contextmanager
        def fake_wt(repo, ref, **kw):
            yield repo

        with (
            mock.patch.object(rp, "resolve_base", return_value=sha),
            mock.patch.object(rp, "changed_files", return_value=["covey/app/steward.py", "web/scripts/a.test.mjs"]),
            mock.patch.object(rp, "run_python_tests", side_effect=fake_py),
            mock.patch.object(rp, "run_web_checks", return_value={"ok": True, "wall_seconds": 0.8, "steps": []}) as web_run,
            mock.patch.object(rp, "temp_worktree", side_effect=fake_wt),
        ):
            report = rp.preflight(REPO, base=sha, cache_dir=self.root)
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


if __name__ == "__main__":
    unittest.main()
