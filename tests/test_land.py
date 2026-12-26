"""Tests for scripts/land.py: first-run failure detail preservation across retries, bisection, and ledger."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from support import REPO

_spec = importlib.util.spec_from_file_location("land_script", REPO / "scripts" / "land.py")
land = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = land
_spec.loader.exec_module(land)


FAKE_TEST_MAP = '''#!/usr/bin/env python3
"""Minimal test_map.py stand-in for testing scripts/land.py first-run failure preservation."""
import sys
from pathlib import Path

root = Path.cwd()
args = sys.argv[1:]
paths = [a for a in args if a.startswith("tests/") and a.endswith(".py")]
is_full = "--full" in args or (args and args[0] == "build")

retried = [f"test_{p.name[len('retry_pass_'):]}" for p in sorted(root.glob("retry_pass_*"))]
retried = [m for m in retried if not paths or f"tests/{m}.py" in paths]
for module in retried:
    print("=" * 70, file=sys.stderr)
    print(f"FAIL: test_y ({module}.C.test_y)", file=sys.stderr)
    print("-" * 70, file=sys.stderr)
    print("Traceback (most recent call last):", file=sys.stderr)
    for frame in range(34):
        print(f'  File "tests/{module}.py", line {frame + 1}, in frame_{frame}', file=sys.stderr)
    print(f"AssertionError: first-run timeout in {module}", file=sys.stderr)
if retried:
    print(f"retrying the failed module{'s' * (len(retried) > 1)} once (isolated): {' '.join(retried)}", file=sys.stderr)
    ids = ", ".join(f"{module}.C.test_y" for module in retried)
    print(f"passed the second time: {' '.join(retried)} (failed the first time: {ids})", file=sys.stderr)

flaky_full = []
if is_full and not paths:
    flaky_full = [f"test_{p.name[len('flaky_full_'):]}" for p in sorted(root.glob("flaky_full_*"))]
for module in flaky_full:
    print("=" * 70, file=sys.stderr)
    print(f"FAIL: test_z ({module}.C.test_z)", file=sys.stderr)
    print("-" * 70, file=sys.stderr)
    print("Traceback (most recent call last):", file=sys.stderr)
    for frame in range(34):
        print(f'  File "tests/{module}.py", line {frame + 1}, in frame_{frame}', file=sys.stderr)
    print(f"AssertionError: full-run contention in {module}", file=sys.stderr)

sys.exit(1 if flaky_full else 0)
'''


def _git_env() -> dict[str, str]:
    return {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "tester",
        "GIT_AUTHOR_EMAIL": "tester@localhost",
        "GIT_COMMITTER_NAME": "tester",
        "GIT_COMMITTER_EMAIL": "tester@localhost",
    }


def _git(*args: str, cwd: Path) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, env=_git_env(), capture_output=True, text=True, check=True)
    return done.stdout


class LandFirstRunDetailTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="covey-test-land-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def _make_repo(self) -> tuple[Path, Path]:
        origin = self.root / "origin.git"
        _git("init", "--bare", "-q", "-b", "main", str(origin), cwd=self.root)
        clone = self.root / "clone"
        _git("clone", "-q", str(origin), str(clone), cwd=self.root)
        scripts_dir = clone / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "test_map.py").write_text(FAKE_TEST_MAP, encoding="utf-8")
        (clone / "README.md").write_text("seed\n", encoding="utf-8")
        _git("add", "-A", cwd=clone)
        _git("commit", "-q", "-m", "seed repo", cwd=clone)
        _git("push", "-q", "-u", "origin", "main", cwd=clone)
        return origin, clone

    def _make_topic(self, clone: Path, name: str, files: dict[str, str]) -> Path:
        wt = self.root / f"wt-{name}"
        _git("worktree", "add", "-q", "-b", name, str(wt), "origin/main", cwd=clone)
        for rel, content in files.items():
            path = wt / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        _git("add", "-A", cwd=wt)
        _git("commit", "-q", "-m", f"topic {name}", cwd=wt)
        return wt

    def test_clip_text_and_format_flaky_item(self):
        self.assertEqual(land.clip_text("  a   b\nc  ", limit=20), "a b c")
        self.assertEqual(land.clip_text("x" * 20, limit=10), "x" * 9 + "…")
        self.assertEqual(
            land.format_flaky_item({"check": "tests", "file": "tests/test_a.py", "test": "test_a.C.test_1"}),
            "test_a.C.test_1",
        )
        self.assertEqual(
            land.format_flaky_item({"check": "web_core_tests", "file": "scripts/x.test.mjs", "test": "case 1"}),
            "web_core_tests: scripts/x.test.mjs :: case 1",
        )

    def test_suite_preserves_first_run_error_marker_beyond_30_line_tail(self):
        long_frames = "\n".join(f'  File "tests/test_gamma.py", line {i}, in f_{i}' for i in range(1, 36))
        fake_stderr = (
            f"{'=' * 70}\n"
            "FAIL: test_y (test_gamma.C.test_y)\n"
            f"{'-' * 70}\n"
            "Traceback (most recent call last):\n"
            f"{long_frames}\n"
            "AssertionError: first-run timeout in test_gamma\n"
            "retrying the failed module once (isolated): test_gamma\n"
            "passed the second time: test_gamma (failed the first time: test_gamma.C.test_y)\n"
        )
        fake_done = subprocess.CompletedProcess(["python3"], 0, stdout="", stderr=fake_stderr)
        with mock.patch.object(land.subprocess, "run", return_value=fake_done):
            passed, failed, tail = land.suite(self.root, "test")
        self.assertTrue(passed)
        self.assertEqual(failed, set())
        self.assertIn("# first-run failure: test_gamma.C.test_y | AssertionError: first-run timeout in test_gamma", tail)
        names, details = land.parse_python_retried(tail)
        self.assertEqual(names, ["test_gamma.C.test_y"])
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["file"], "tests/test_gamma.py")
        self.assertEqual(details[0]["error"], "AssertionError: first-run timeout in test_gamma")

    def test_suite_preserves_first_run_error_for_both_retried_and_still_failing(self):
        long_frames_a = "\n".join(f'  File "tests/test_alpha.py", line {i}, in fa_{i}' for i in range(1, 20))
        long_frames_b = "\n".join(f'  File "tests/test_beta.py", line {i}, in fb_{i}' for i in range(1, 35))
        fake_stderr = (
            f"{'=' * 70}\n"
            "FAIL: test_a (test_alpha.C.test_a)\n"
            f"{'-' * 70}\n"
            "Traceback (most recent call last):\n"
            f"{long_frames_a}\n"
            "AssertionError: alpha transient stall\n"
            f"{'=' * 70}\n"
            "FAIL: test_b (test_beta.C.test_b)\n"
            f"{'-' * 70}\n"
            "Traceback (most recent call last):\n"
            f"{long_frames_b}\n"
            "AssertionError: beta real regression\n"
            "retrying the failed modules once (isolated): test_alpha test_beta\n"
            f"{'=' * 70}\n"
            "FAIL: test_b (test_beta.C.test_b)\n"
            f"{'-' * 70}\n"
            "Traceback (most recent call last):\n"
            f"{long_frames_b}\n"
            "AssertionError: beta real regression\n"
            "passed the second time: test_alpha (failed the first time: test_alpha.C.test_a)\n"
        )
        fake_done = subprocess.CompletedProcess(["python3"], 1, stdout="", stderr=fake_stderr)
        with mock.patch.object(land.subprocess, "run", return_value=fake_done):
            passed, failed, tail = land.suite(self.root, "test")
        self.assertFalse(passed)
        self.assertEqual(failed, {"test_beta.C.test_b"})
        self.assertIn("# first-run failure: test_alpha.C.test_a | AssertionError: alpha transient stall", tail)
        self.assertIn("# first-run failure: test_beta.C.test_b | AssertionError: beta real regression", tail)
        retried_names, retried_details = land.parse_python_retried(tail)
        self.assertEqual(retried_names, ["test_alpha.C.test_a"])
        self.assertEqual(retried_details[0]["error"], "AssertionError: alpha transient stall")
        beta_details = land.python_failure_details(tail, ["test_beta.C.test_b"])
        self.assertEqual(beta_details[0]["error"], "AssertionError: beta real regression")

    def test_drive_records_internal_retry_flaky_details_in_result_summary_and_ledger(self):
        _, clone = self._make_repo()
        wt = self._make_topic(clone, "retry-flaky", {"retry_pass_gamma": "1\n"})
        with mock.patch.dict(os.environ, _git_env(), clear=True):
            with mock.patch.object(land, "gate", return_value=None), mock.patch.object(land, "wait", return_value=0):
                self.assertEqual(land.submit("retry detail test", 1, cwd=wt, spawn=False), 0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(land.drive(cwd=clone), 0)
        out = buf.getvalue()
        self.assertIn("flaky test passed on retry (test_gamma.C.test_y): AssertionError: first-run timeout in test_gamma", out)

        state = land.home(clone)
        merged = json.loads((state / "results" / "retry-flaky.json").read_text(encoding="utf-8"))
        self.assertEqual(merged["state"], "merged")
        self.assertEqual(merged["flaky"], ["test_gamma.C.test_y"])
        self.assertEqual(len(merged["flaky_details"]), 1)
        detail = merged["flaky_details"][0]
        self.assertEqual((detail["check"], detail["file"], detail["test"]),
                         ("tests", "tests/test_gamma.py", "test_gamma.C.test_y"))
        self.assertIn("first-run timeout in test_gamma", detail["error"])

        ledger_path = state / land.LEDGER
        rows = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["command"], "suite_retry")
        self.assertEqual(rows[0]["flaky"], ["test_gamma.C.test_y"])
        self.assertIn("first-run timeout in test_gamma", rows[0]["flaky_details"][0]["error"])

        # Real scripts/test_map.py flaky reads the recorded ledger entry, and covers() never treats it as covering a run.
        tm_spec = importlib.util.spec_from_file_location("test_map_flaky_verify", REPO / "scripts" / "test_map.py")
        tm_mod = importlib.util.module_from_spec(tm_spec)
        tm_spec.loader.exec_module(tm_mod)
        self.assertFalse(tm_mod.covers(rows[0], {"command": "run", "scope": ["test_gamma"], "slow": False, "tree": "abc"}))
        with mock.patch.object(tm_mod, "FORBIDDEN", ()), contextlib.redirect_stdout(io.StringIO()) as flaky_out:
            self.assertEqual(tm_mod.flaky(SimpleNamespace(ledger=str(ledger_path))), 0)
        self.assertIn("test_gamma.C.test_y", flaky_out.getvalue())

    def test_drive_records_bisect_flaky_first_run_details_in_result_summary_and_ledger(self):
        _, clone = self._make_repo()
        wt = self._make_topic(clone, "bisect-flaky", {"flaky_full_beta": "1\n"})
        with mock.patch.dict(os.environ, _git_env(), clear=True):
            with mock.patch.object(land, "gate", return_value=None), mock.patch.object(land, "wait", return_value=0):
                self.assertEqual(land.submit("bisect detail test", 1, cwd=wt, spawn=False), 0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(land.drive(cwd=clone), 0)
        out = buf.getvalue()
        self.assertIn("flaky test passed on bisect rerun (test_beta.C.test_z): AssertionError: full-run contention in test_beta", out)

        state = land.home(clone)
        merged = json.loads((state / "results" / "bisect-flaky.json").read_text(encoding="utf-8"))
        self.assertEqual(merged["state"], "merged")
        self.assertEqual(merged["flaky"], ["test_beta.C.test_z"])
        self.assertEqual(len(merged["flaky_details"]), 1)
        detail = merged["flaky_details"][0]
        self.assertEqual((detail["check"], detail["file"], detail["test"]),
                         ("tests", "tests/test_beta.py", "test_beta.C.test_z"))
        self.assertIn("full-run contention in test_beta", detail["error"])

        ledger_path = state / land.LEDGER
        rows = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["command"], "suite_bisect")
        self.assertEqual(rows[0]["flaky"], ["test_beta.C.test_z"])
        self.assertIn("full-run contention in test_beta", rows[0]["flaky_details"][0]["error"])


if __name__ == "__main__":
    unittest.main()
