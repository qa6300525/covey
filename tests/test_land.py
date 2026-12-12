"""scripts/land.py (批量合入) on throwaway repositories: a bare origin, a clone and its worktrees as the topics'.
The clone's scripts/test_map.py is a stand-in: a file breaks_<x> at the root or in web/ fails test_x, flaky_<x> fails it
in a full run only, a file STALE makes a full run refuse until `build` rewrote the map; a full run that passed puts its
fingerprint (the tracked files outside web/) in $BRIDGE_TEST_LEDGER and skips a tree with the same one, and
$FAKE_TEST_MAP_CALLS gets a line per call. npm is a stand-in for `npm ci` (a node_modules with the packages the web checks
want, or, with $FAKE_NPM_CI_FAIL, an error) and the real npm otherwise."""

import fcntl
import hashlib
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest import mock

from support import REPO, exec_tempdir

spec = importlib.util.spec_from_file_location("land", REPO / "scripts" / "land.py")
land = importlib.util.module_from_spec(spec)
spec.loader.exec_module(land)

FAKE_TEST_MAP = '''\
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

args = sys.argv[1:]
root = Path(".")
ledger = os.environ.get("BRIDGE_TEST_LEDGER")
if os.environ.get("FAKE_TEST_MAP_CALLS"):
    with open(os.environ["FAKE_TEST_MAP_CALLS"], "a") as calls:
        calls.write(json.dumps({"args": args, "ledger": ledger}) + "\\n")
rebuilt = "rebuilt" in (root / "tests" / "test_map.json").read_text()
if args[0] == "run" and "--full" in args and "--force" not in args and (root / "STALE").exists() and not rebuilt:
    print("refused: a full run on a stale map (test ids)", file=sys.stderr)
    sys.exit(2)
listed = subprocess.run(["git", "ls-tree", "-r", "HEAD"], capture_output=True, text=True, check=True).stdout
tree = hashlib.sha256("".join(line for line in listed.splitlines(keepends=True)
                              if not line.split("\\t")[1].startswith(("web/", "tests/test_map.json"))).encode()).hexdigest()
done = Path(ledger).read_text().split() if ledger and Path(ledger).exists() else []
if args[0] == "run" and "--full" in args and "--force" not in args and tree in done:
    print("skipped, this tree already passed: {} (--force runs anyway)")
    sys.exit(0)
if args[0] == "build":
    (root / "tests" / "test_map.json").write_text('{"rebuilt": true}\\n')
paths = [arg for arg in args[1:] if arg.startswith("tests/")]
breakers = sorted([*root.glob("breaks_*"), *root.glob("web/breaks_*")])
failed = [f"test_{path.name[len('breaks_'):]}" for path in breakers]
failed = [module for module in failed if not paths or f"tests/{module}.py" in paths]
if not paths:  # flaky_<x>: test_x fails in a full run only.
    failed += [f"test_{path.name[len('flaky_'):]}" for path in sorted(root.glob("flaky_*"))]
for module in failed:
    print(f"FAIL: test_y ({module}.C.test_y)", file=sys.stderr)
if not failed and ("--full" in args or args[0] == "build") and ledger:
    with open(ledger, "a") as log:
        log.write(tree + "\\n")
sys.exit(1 if failed else 0)
'''
FAKE_NPM = '''\
#!/bin/sh
if [ "$1" = ci ]; then
  echo "$PWD" >> "$FAKE_NPM_CI_LOG"
  if [ -n "$FAKE_NPM_CI_FAIL" ]; then echo "npm error network unreachable" >&2; exit 1; fi
  for pkg in postcss typescript fake-dep; do mkdir -p "node_modules/$pkg" && echo 1 > "node_modules/$pkg/ok"; done
  exit 0
fi
exec {real} "$@"
'''


def run(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class LandTest(unittest.TestCase):
    def setUp(self):
        # The hand-in checks here are stand-ins of a second or less (fake node and npm among them): one stuck on a slow disk
        # fails within this instead of the real checks' 300 and 900 s, which held the module past test_map.py's 600 s twice
        # (2026-12-09, 12-10) and only its retry got it through.
        for name in ("GATE_SECONDS", "WEB_SELFHOST_API_SECONDS"):
            patcher = mock.patch.object(land, name, 150)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.root = Path(tempfile.mkdtemp(prefix="land-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.root)])
        origin, self.clone = self.root / "origin.git", self.root / "clone"
        run("init", "-q", "--bare", "-b", "main", str(origin), cwd=self.root)
        run("init", "-q", "-b", "main", str(self.clone), cwd=self.root)
        for key, value in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            run("config", key, value, cwd=self.clone)
        (self.clone / "scripts").mkdir()
        (self.clone / "tests").mkdir()
        (self.clone / "scripts" / "test_map.py").write_text(FAKE_TEST_MAP)
        (self.clone / "tests" / "test_map.json").write_text("{}\n")
        (self.clone / "a.txt").write_text("one\ntwo\n")
        self.commit(self.clone, "start")
        run("remote", "add", "origin", str(origin), cwd=self.clone)
        run("push", "-q", "origin", "main", cwd=self.clone)
        run("fetch", "-q", "origin", cwd=self.clone)
        # The topic's own ledger, as the shell that hands in has one (the driver keeps another); never the real one.
        self.env({"BRIDGE_TEST_LEDGER": str(self.root / "topic-ledger.jsonl"),
                  "FAKE_TEST_MAP_CALLS": str(self.root / "test-map-calls.jsonl"),
                  "FAKE_NPM_CI_LOG": str(self.root / "npm-ci.log")})
        real_npm = shutil.which("npm")
        if real_npm:  # npm ci never reaches a registry here.
            bin_dir = exec_tempdir()
            self.addCleanup(bin_dir.cleanup)
            npm = Path(bin_dir.name) / "npm"
            npm.write_text(FAKE_NPM.replace("{real}", shlex.quote(real_npm)))
            npm.chmod(0o755)
            self.env({"PATH": f"{bin_dir.name}{os.pathsep}{os.environ['PATH']}"})

    def env(self, values):
        patcher = mock.patch.dict(os.environ, values)
        patcher.start()
        self.addCleanup(patcher.stop)

    def map_calls(self):
        """The stand-in test_map.py's calls so far: [(args without --why, the ledger it was given)]."""
        path = self.root / "test-map-calls.jsonl"
        calls = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [(call["args"][:call["args"].index("--why")], call["ledger"]) for call in calls]

    def commit(self, where, message, **files):
        for name, text in files.items():
            path = where / name.replace("__", "/")
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        run("add", "-A", cwd=where)
        run("commit", "-q", "-m", message, cwd=where)

    def topic(self, name, **files):
        """A worktree of the clone on branch topic/<name>, from origin/main, with one commit of ``files``."""
        where = self.root / name
        run("worktree", "add", "-q", "-b", f"topic/{name}", str(where), "origin/main", cwd=self.clone)
        if files:
            self.commit(where, f"{name}'s change", **files)
        return where

    def hand_in(self, where):
        self.assertEqual(land.submit("why", 0, cwd=where, spawn=False), 3)  # Queued, nobody drives yet.

    def main_log(self):
        run("fetch", "-q", "origin", cwd=self.clone)
        return run("log", "--format=%s", "origin/main", cwd=self.clone).split("\n")[:-1]

    def result(self, name):
        return land.read(land.home(self.clone) / "results" / f"topic-{name}.json")

    def test_branches_handed_in_land_in_one_batch_in_their_order(self):
        first, second = self.topic("a", **{"x.txt": "x\n"}), self.topic("b", **{"y.txt": "y\n"})
        self.hand_in(first)
        self.hand_in(second)
        self.assertEqual(land.drive(cwd=self.clone), 0)
        self.assertEqual(self.main_log(), ["b's change", "a's change", "start"])
        self.assertEqual((self.result("a")["state"], self.result("b")["state"]), ("merged", "merged"))
        self.assertEqual(self.result("b")["commit"], run("rev-parse", "origin/main", cwd=self.clone).strip())
        self.assertEqual(land.queued(land.home(self.clone)), [])
        self.assertEqual(run("for-each-ref", "refs/land", cwd=self.clone), "")

    def test_a_landed_batch_starts_the_configured_hook_once_and_none_without_one(self):
        self.hand_in(self.topic("a", **{"x.txt": "x\n"}))
        self.assertEqual(land.drive(cwd=self.clone), 0)
        self.assertFalse((land.home(self.clone) / "hook.log").exists())  # Unset: nothing runs.
        out = self.root / "hook.out"
        run("config", land.HOOK, f"sh -c 'echo {{commit}} {{batch}} {{tested}} >> {out}'", cwd=self.clone)
        self.hand_in(self.topic("b", **{"y.txt": "y\n"}))
        self.assertEqual(land.drive(cwd=self.clone), 0)
        head = run("rev-parse", "origin/main", cwd=self.clone).strip()
        for _ in range(100):
            if out.exists() and out.read_text().strip():
                break
            time.sleep(0.05)
        self.assertEqual(out.read_text().split(), [head, "topic-b", "1"])
        self.assertIn("hook.out", (land.home(self.clone) / "hook.log").read_text())

    def test_a_failing_hand_in_check_queues_nothing_and_says_which(self):
        where = self.topic("a", **{"x.txt": "x\n", "tests__test_glossary.py": (
            "import unittest\n\n\nclass G(unittest.TestCase):\n    def test_no_topic_numbers(self):\n"
            "        self.fail('T1234 in docs')\n")})
        with self.assertRaisesRegex(land.LandError, "hand-in checks failed.*test_glossary.*test_no_topic_numbers"):
            land.submit("why", 0, cwd=where, spawn=False)
        self.assertEqual(land.queued(land.home(self.clone)), [])
        self.commit(where, "fixed", **{"tests__test_glossary.py": "import unittest\n"})
        self.hand_in(where)

    def test_with_an_internal_word_list_the_gate_checks_what_the_branch_changed(self):
        # The real checker on main, with a word main already carries: only the branch's own files are its business.
        for rel in ("scripts/privacy_check.py", "covey/core/privacy_rules.py"):
            (self.clone / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / rel, self.clone / rel)
        self.commit(self.clone, "the checker", **{"covey____init__.py": "", "covey__core____init__.py": "",
                                                   "docs__old.md": "acmecorp, from before the list\n"})
        run("push", "-q", "origin", "main", cwd=self.clone)
        words = self.root / "words.txt"
        words.write_text("# the deployment's internal words\nacmecorp\n")
        where = self.topic("leak", **{"tests__test_sample.py": "SAMPLE = 'https://acmecorp.example.com/x'\n"})
        with mock.patch.dict(os.environ):
            os.environ.pop("COVEY_PRIVACY_DENYLIST", None)
            run("config", "covey.privacy-denylist", str(self.root / "moved.txt"), cwd=self.clone)
            with self.assertRaisesRegex(land.LandError, "moved.txt.*is not a file"):
                land.submit("why", 0, cwd=where, spawn=False)
            run("config", "covey.privacy-denylist", str(words), cwd=self.clone)
            with self.assertRaises(land.LandError) as caught:
                land.submit("why", 0, cwd=where, spawn=False)
            self.assertIn("privacy_check: tests/test_sample.py:1: 内部名词 acmecorp", str(caught.exception))
            self.assertIn("scripts/privacy_check.py --since origin/main", str(caught.exception))
            self.assertNotIn("docs/old.md", str(caught.exception))
            self.assertEqual(land.queued(land.home(self.clone)), [])
            self.commit(where, "a neutral sample", **{"tests__test_sample.py": "SAMPLE = 'https://example.com/x'\n"})
            self.hand_in(where)

    def test_a_hook_that_cannot_start_leaves_the_batch_landed(self):
        run("config", land.HOOK, "/nonexistent/hook {commit}", cwd=self.clone)
        self.hand_in(self.topic("a", **{"x.txt": "x\n"}))
        self.assertEqual(land.drive(cwd=self.clone), 0)
        self.assertEqual(self.result("a")["state"], "merged")

    def test_a_branch_that_conflicts_goes_back_and_the_others_land(self):
        first, second = self.topic("a", **{"a.txt": "one\nTWO\n"}), self.topic("b", **{"a.txt": "one\n2\n"})
        self.hand_in(first)
        self.hand_in(second)
        land.drive(cwd=self.clone)
        self.assertEqual(self.main_log(), ["a's change", "start"])
        kicked = self.result("b")
        self.assertEqual((kicked["state"], kicked["reason"], kicked["files"]), ("kicked", "conflict", ["a.txt"]))

    def test_the_branch_that_breaks_a_test_is_found_by_halves_and_sent_back(self):
        names = ("a", "b", "c")
        topics = [self.topic("a", **{"x.txt": "x\n"}), self.topic("b", breaks_foo=""), self.topic("c", **{"z.txt": "z\n"})]
        for where in topics:
            self.hand_in(where)
        land.drive(cwd=self.clone)
        self.assertEqual([self.result(name)["state"] for name in names], ["merged", "kicked", "merged"])
        self.assertEqual(self.result("b")["failed"], ["test_foo.C.test_y"])
        self.assertEqual(self.main_log(), ["c's change", "a's change", "start"])

    def test_what_fails_on_main_alone_does_not_hold_the_batch(self):
        self.commit(self.clone, "main breaks bar", breaks_bar="")
        run("push", "-q", "origin", "main", cwd=self.clone)
        self.hand_in(self.topic("a", **{"x.txt": "x\n"}))
        land.drive(cwd=self.clone)
        merged = self.result("a")
        self.assertEqual((merged["state"], merged["mains_own"]), ("merged", ["test_bar.C.test_y"]))
        self.assertEqual(self.main_log()[0], "a's change")

    def test_a_failure_that_does_not_come_back_on_the_branch_is_chance_and_the_batch_lands(self):
        self.hand_in(self.topic("a", flaky_baz=""))
        land.drive(cwd=self.clone)
        merged = self.result("a")
        self.assertEqual((merged["state"], merged["flaky"]), ("merged", ["test_baz.C.test_y"]))

    def moving_main(self, **files):
        """land.suite that, the first time, has someone else push ``files`` to main meanwhile -> (it, its calls)."""
        calls, real = [], land.suite

        def suite(batch, why, paths=(), diff=None, base=None):
            if not calls:
                other = self.topic("other")
                self.commit(other, "main moved", **files)
                run("push", "-q", "origin", "HEAD:main", cwd=other)
            calls.append(diff or paths)
            return real(batch, why, paths, diff, base)
        return suite, calls

    def test_main_moving_over_other_files_meanwhile_takes_the_batch_along_without_a_second_run(self):
        self.hand_in(self.topic("a", **{"x.txt": "x\n"}))
        suite, calls = self.moving_main(**{"y.txt": "y\n"})
        with mock.patch.object(land, "suite", suite):
            land.drive(cwd=self.clone)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.main_log(), ["a's change", "main moved", "start"])
        merged = self.result("a")
        self.assertEqual((merged["state"], merged["moved_onto_newer_main"]), ("merged", True))
        self.assertEqual(merged["commit"], run("rev-parse", "origin/main", cwd=self.clone).strip())

    def test_main_moving_over_the_batchs_files_meanwhile_runs_the_batchs_own_tests_on_it_before_the_push(self):
        lines = [f"{n}\n" for n in range(10)]
        self.commit(self.clone, "ten lines", **{"a.txt": "".join(lines)})
        run("push", "-q", "origin", "main", cwd=self.clone)
        self.hand_in(self.topic("a", **{"a.txt": "".join(lines[:9]) + "nine\n"}))
        suite, calls = self.moving_main(**{"a.txt": "zero\n" + "".join(lines[1:])})
        with mock.patch.object(land, "suite", suite):
            land.drive(cwd=self.clone)
        # Its file changed under it: what its changes select ran again on the new main (run --diff), not the full suite.
        self.assertEqual(calls[1], run("rev-parse", "origin/main~1", cwd=self.clone).strip())
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.main_log()[:2], ["a's change", "main moved"])
        self.assertTrue(self.result("a")["moved_onto_newer_main"])

    def test_main_moving_over_the_batchs_lines_meanwhile_starts_the_batch_again(self):
        self.hand_in(self.topic("a", **{"a.txt": "one\nTWO\n"}))
        suite, calls = self.moving_main(**{"a.txt": "one\n2\n"})
        with mock.patch.object(land, "suite", suite):
            land.drive(cwd=self.clone)
        kicked = self.result("a")  # Started again on the new main, where it conflicts.
        self.assertEqual((kicked["state"], kicked["reason"]), ("kicked", "conflict"))

    def test_map_only_commits_stay_out_and_a_stale_map_is_rebuilt_once_for_the_batch(self):
        self.commit(self.clone, "stale", STALE="")
        run("push", "-q", "origin", "main", cwd=self.clone)
        where = self.topic("a", **{"x.txt": "x\n"})
        self.commit(where, "Test map rebuilt for a", **{"tests__test_map.json": '{"a": 1}\n'})
        self.hand_in(where)
        land.drive(cwd=self.clone)
        self.assertEqual(self.main_log()[:2], ["Test map rebuilt for the batch of topic-a", "a's change"])
        self.assertEqual(run("show", "origin/main:tests/test_map.json", cwd=self.clone), '{"rebuilt": true}\n')

    def test_hand_in_refuses_uncommitted_changes_a_merge_and_an_empty_branch(self):
        where = self.topic("a", **{"x.txt": "x\n"})
        (where / "tests" / "test_map.json").write_text('{"local": 1}\n')  # A map built here is left out, not refused.
        (where / "x.txt").write_text("changed\n")
        with self.assertRaisesRegex(land.LandError, "uncommitted changes"):
            land.submit("why", 0, cwd=where, spawn=False)
        run("checkout", "-q", "--", "x.txt", cwd=where)
        empty = self.topic("e")
        with self.assertRaisesRegex(land.LandError, "nothing to land"):
            land.submit("why", 0, cwd=empty, spawn=False)
        other = self.topic("o", **{"o.txt": "o\n"})
        run("merge", "-q", "--no-ff", "-m", "merge", "topic/a", cwd=other)
        with self.assertRaisesRegex(land.LandError, "merge commits"):
            land.submit("why", 0, cwd=other, spawn=False)

    def test_a_second_driver_leaves_the_queue_to_the_one_that_runs(self):
        self.hand_in(self.topic("a", **{"x.txt": "x\n"}))
        state = land.home(self.clone)
        with open(state / "lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertTrue(land.driver_alive(state))
            self.assertEqual(land.drive(cwd=self.clone), 0)
        self.assertIsNone(self.result("a"))  # Still queued for the driver that holds the lock.
        self.assertFalse(land.driver_alive(state))
        self.assertEqual(land.wait("topic-a", 0, cwd=self.clone), 3)

    def test_gate_includes_test_copy_and_runs_code_taste_check_when_present(self):
        self.assertIn("test_copy", land.GATE)
        where = self.topic("taste", **{"scripts__code_taste_check.py": "import sys\nprint('TASTE001 bad')\nsys.exit(1)\n"})
        with self.assertRaises(land.LandError) as ctx:
            land.submit("why", 0, cwd=where, spawn=False)
        msg = str(ctx.exception)
        self.assertIn("code_taste_check", msg)
        self.assertIn("scripts/code_taste_check.py --base origin/main --strict", msg)
        self.assertNotIn("scripts/test_map.py run", msg)
        self.commit(where, "fix taste", **{"scripts__code_taste_check.py": "import sys\nsys.exit(0)\n"})
        self.hand_in(where)

    def test_drive_reruns_code_taste_check_and_bisects_offending_branch(self):
        # Put a taste checker on main that fails whenever BAD_TASTE file is present.
        self.commit(
            self.clone, "add taste checker",
            **{"scripts__code_taste_check.py": (
                "import sys\nfrom pathlib import Path\n"
                "if (Path('.') / 'BAD_TASTE').exists():\n"
                "    print('covey/x.py:1: [error] TASTE001 bad')\n"
                "    sys.exit(1)\n"
                "sys.exit(0)\n"
            )},
        )
        run("push", "-q", "origin", "main", cwd=self.clone)
        good = self.topic("good", **{"ok.txt": "ok\n"})
        bad = self.topic("bad", **{"BAD_TASTE": "1\n"})
        self.hand_in(good)
        # Simulate an older-baseline branch queued directly into covey-land/queue (bypassing submit gate).
        state = land.home(self.clone)
        bad_sha = run("rev-parse", "HEAD", cwd=bad).strip()
        run("update-ref", "refs/land/topic-bad", bad_sha, cwd=self.clone)
        land.write(state / "queue" / "topic-bad.json", {
            "name": "topic-bad", "branch": "topic/bad", "commit": bad_sha,
            "why": "bypassed", "at": land.now(), "worktree": str(bad),
        })
        self.assertEqual(land.drive(cwd=self.clone), 0)
        self.assertEqual(self.result("good")["state"], "merged")
        self.assertEqual((self.result("bad")["state"], self.result("bad")["reason"]), ("kicked", "code_taste"))
        self.assertFalse((self.clone / "BAD_TASTE").exists())

    def test_web_gate_reuses_shared_node_modules_and_refuses_silent_skip_when_missing(self):
        # Set up minimal web/ with a core test that requires a package inside web/node_modules.
        self.commit(
            self.clone, "add web skeleton",
            **{
                "web__package.json": '{"name":"w","type":"module","scripts":{"lint":"node -e \\"process.exit(0)\\""}}\n',
                "web__scripts__gen-look.mjs": "process.exit(0);\n",
                "web__scripts__sensitivity.test.mjs": (
                    "import test from 'node:test';\n"
                    "import assert from 'node:assert/strict';\n"
                    "import fs from 'node:fs';\n"
                    "test('has dep and flag', () => {\n"
                    "  assert.ok(fs.existsSync(new URL('../node_modules/fake-dep/ok', import.meta.url)));\n"
                    "  assert.ok(!fs.existsSync(new URL('../BREAK_WEB', import.meta.url)));\n"
                    "});\n"
                ),
            },
        )
        run("push", "-q", "origin", "main", cwd=self.clone)
        # 1. Missing node_modules must fail loudly with actionable npm ci instructions (never silent skip).
        wt = self.topic("web-ok", **{"web__src.txt": "hello\n"})
        with mock.patch.dict(land.os.environ, {"COVEY_WEB_NODE_MODULES": "", "COVEY_WEB_SELFHOST_DIR": ""}):
            with self.assertRaises(land.LandError) as ctx:
                land.submit("why", 0, cwd=wt, spawn=False)
        self.assertIn("web/node_modules not found", str(ctx.exception))
        self.assertIn("npm ci --no-audit --no-fund", str(ctx.exception))
        self.assertFalse((wt / "web" / "node_modules").exists())
        self.assertFalse((wt / "web" / "node_modules").is_symlink())

        # 2. Populate shared node_modules in main clone: worktree gate reuses it via temp symlink and cleans up.
        dep = self.clone / "web" / "node_modules" / "fake-dep"
        dep.mkdir(parents=True)
        (dep / "ok").write_text("1\n")
        self.hand_in(wt)
        self.assertFalse((wt / "web" / "node_modules").is_symlink())
        self.assertEqual(run("status", "--porcelain", cwd=wt).strip(), "")

        # 3. Also queue a branch that breaks web core tests (bypassing gate) and verify drive() bisects and kicks it.
        bad_web = self.topic("web-bad", **{"web__BREAK_WEB": "1\n"})
        state = land.home(self.clone)
        bad_sha = run("rev-parse", "HEAD", cwd=bad_web).strip()
        run("update-ref", "refs/land/topic-web-bad", bad_sha, cwd=self.clone)
        land.write(state / "queue" / "topic-web-bad.json", {
            "name": "topic-web-bad", "branch": "topic/web-bad", "commit": bad_sha,
            "why": "bypassed web", "at": land.now(), "worktree": str(bad_web),
        })
        self.assertEqual(land.drive(cwd=self.clone), 0)
        self.assertEqual(self.result("web-ok")["state"], "merged")
        self.assertEqual((self.result("web-bad")["state"], self.result("web-bad")["reason"]), ("kicked", "web"))
        self.assertIn("web_core_tests", self.result("web-bad")["failed"])

    def test_web_gate_validates_direct_lockfile_handles_dangling_symlink_and_wraps_repro_subshells(self):
        self.commit(
            self.clone, "add web with lockfile",
            **{
                "web__.gitignore": "node_modules/\n",
                "web__package.json": '{"name":"w","type":"module","scripts":{"lint":"node -e \\"process.exit(1)\\""}}\n',
                "web__package-lock.json": '{"name":"w","lockfileVersion":3,"v":1}\n',
                "web__scripts__gen-look.mjs": "process.exit(0);\n",
                "web__scripts__sensitivity.test.mjs": (
                    "import test from 'node:test';\n"
                    "import assert from 'node:assert/strict';\n"
                    "import fs from 'node:fs';\n"
                    "test('has deps', () => {\n"
                    "  assert.ok(fs.existsSync(new URL('../node_modules/postcss/ok', import.meta.url)));\n"
                    "  assert.ok(fs.existsSync(new URL('../node_modules/typescript/ok', import.meta.url)));\n"
                    "  assert.ok(!fs.existsSync(new URL('../FAIL_TEST', import.meta.url)));\n"
                    "});\n"
                ),
            },
        )
        run("push", "-q", "origin", "main", cwd=self.clone)
        for pkg in ("postcss", "typescript"):
            d = self.clone / "web" / "node_modules" / pkg
            d.mkdir(parents=True)
            (d / "ok").write_text("1\n")

        # 1. Changing package-lock.json must reject main clone's stale direct node_modules (and, the shared install
        # failing, say why).
        wt_lock = self.topic("web-lock", **{"web__package-lock.json": '{"name":"w","lockfileVersion":3,"v":2}\n'})
        with mock.patch.dict(land.os.environ, {"COVEY_WEB_NODE_MODULES": "", "COVEY_WEB_SELFHOST_DIR": "",
                                               "FAKE_NPM_CI_FAIL": "1"}):
            with self.assertRaises(land.LandError) as ctx_lock:
                land.submit("why", 0, cwd=wt_lock, spawn=False)
        self.assertIn("web/node_modules not found", str(ctx_lock.exception))
        self.assertIn("lockfile mismatch", str(ctx_lock.exception))
        self.assertIn("npm ci: npm error network unreachable", str(ctx_lock.exception))

        # 2. A dangling web/node_modules symlink in a worktree is temporarily replaced with the valid shared
        # node_modules (and restored afterward), and multi-check web repro commands are subshell-wrapped.
        wt_dangling = self.topic("web-dangling", **{"web__FAIL_TEST": "1\n"})
        dangling = wt_dangling / "web" / "node_modules"
        dangling.symlink_to(self.root / "nonexistent-node-modules")
        with mock.patch.dict(land.os.environ, {"COVEY_WEB_NODE_MODULES": "", "COVEY_WEB_SELFHOST_DIR": ""}):
            with self.assertRaises(land.LandError) as ctx_multi:
                land.gate(cwd=wt_dangling)
        msg = str(ctx_multi.exception)
        self.assertIn("web_core_tests", msg)
        self.assertIn("web_lint", msg)
        self.assertIn("(cd web && node ", msg)
        self.assertIn(" && (cd web && npm run lint)", msg)
        self.assertTrue(dangling.is_symlink())
        self.assertEqual(land.os.readlink(dangling), str(self.root / "nonexistent-node-modules"))

    def test_companion_extension_smoke_passes_skips_standalone_and_bisects_breakage(self):
        # Standalone clone without companion extension skips cleanly.
        with mock.patch.dict(land.os.environ, {"COVEY_EXTENSION_PATH": ""}, clear=False):
            land.os.environ.pop("COVEY_EXTENSIONS", None)
            summary, err, _ = land.run_extension_checks(self.clone)
        self.assertEqual((summary["status"], err), ("skipped", ""))

        # Install minimal core extension loader stubs in the throwaway repo and a companion sibling extension.
        for rel, body in (
            ("covey/__init__.py", ""),
            ("covey/core/__init__.py", ""),
            ("covey/core/contract.py", "KEEP = 'ok'\n"),
            ("covey/core/roster.py", "NAMES = ('demo',)\n"),
            ("covey/core/providers.py", "PROVIDERS = ()\n"),
            ("covey/app/__init__.py", ""),
            ("covey/app/unified.py", "class UnifiedBridgeApp:\n    pass\n"),
            ("covey/core/extensions.py", (
                "import importlib, os, sys\n"
                "from dataclasses import dataclass, field\n"
                "@dataclass\n"
                "class Extension:\n"
                "    package: str\n"
                "    harnesses: dict = field(default_factory=dict)\n"
                "    hooks: dict = field(default_factory=dict)\n"
                "def load():\n"
                "    for p in os.environ.get('COVEY_EXTENSION_PATH', '').split(os.pathsep):\n"
                "        if p and p not in sys.path: sys.path.insert(0, p)\n"
                "    out = []\n"
                "    for pkg in [x.strip() for x in os.environ.get('COVEY_EXTENSIONS', '').split(',') if x.strip()]:\n"
                "        m = importlib.import_module(pkg + '.manifest')\n"
                "        out.append(Extension(pkg, getattr(m, 'HARNESSES', {}), getattr(m, 'HOOKS', {})))\n"
                "    return out\n"
                "def import_problems(ext):\n"
                "    bad = []\n"
                "    for name, mod in ext.hooks.items():\n"
                "        try: importlib.import_module(mod)\n"
                "        except Exception as exc: bad.append(f'{name}: {type(exc).__name__}: {exc}')\n"
                "    return bad\n"
            )),
        ):
            dest = self.clone / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(body, encoding="utf-8")
        run("add", "-A", cwd=self.clone)
        run("commit", "-q", "-m", "add minimal core extension stubs", cwd=self.clone)
        run("push", "-q", "origin", "main", cwd=self.clone)
        ext_dir = self.root / "companion-ext"
        (ext_dir / "demo_ext").mkdir(parents=True)
        (ext_dir / "enabled").write_text("demo_ext\n", encoding="utf-8")
        (ext_dir / "demo_ext" / "__init__.py").write_text("", encoding="utf-8")
        (ext_dir / "demo_ext" / "manifest.py").write_text("HOOKS = {'deploy_check': 'demo_ext.hook'}\n", encoding="utf-8")
        (ext_dir / "demo_ext" / "hook.py").write_text("from covey.core.contract import KEEP\nassert KEEP == 'ok'\n", encoding="utf-8")

        good = self.topic("ext-good", **{"x.txt": "clean\n"})
        bad = self.topic("ext-bad", **{"covey__core__contract.py": "RENAMED = 'oops'\n"})
        clean_env = {k: v for k, v in land.os.environ.items() if k not in ("COVEY_EXTENSION_PATH", "COVEY_EXTENSIONS")}
        with mock.patch.dict(land.os.environ, clean_env, clear=True):
            # Queue good branch via submit (runs gate with extension smoke) and queue bad branch directly to test batch bisect.
            self.hand_in(good)
            # Queue bad branch bypassing gate to test drive()'s extension bisection.
            with mock.patch.object(land, "gate", return_value=None):
                self.hand_in(bad)
            self.assertEqual(land.drive(cwd=self.clone), 0)
        good_res = self.result("ext-good")
        bad_res = self.result("ext-bad")
        self.assertEqual(good_res["state"], "merged")
        self.assertEqual(good_res["ext_check"]["status"], "passed")
        self.assertEqual(good_res["ext_check"]["packages"], ["demo_ext"])
        self.assertEqual(bad_res["state"], "kicked")
        self.assertEqual(bad_res["reason"], "extension")

    def test_a_batch_that_touches_the_web_server_also_runs_the_self_hosted_api_test(self):
        """Two branches can each pass alone and still break a server query together: a batch that touches web/server or
        web/shared runs ``npm run test:selfhost-api`` (a fresh self-hosted build) as well; one that only touches the page does not."""
        self.commit(
            self.clone, "add web skeleton with a self-hosted api test",
            **{
                "web__package.json": (
                    '{"name":"w","type":"module","scripts":{'
                    '"lint":"node -e \\"process.exit(0)\\"",'
                    '"test:selfhost-api":"node -e \\"process.exit(require(\'fs\').existsSync(\'../BREAK_SELFHOST\')?1:0)\\""'
                    '}}\n'
                ),
                "web__scripts__gen-look.mjs": "process.exit(0);\n",
                "web__server__main.ts": "export const ok = 1;\n",
            },
        )
        run("push", "-q", "origin", "main", cwd=self.clone)
        (self.clone / "web" / "node_modules" / "fake-dep").mkdir(parents=True)
        page_only = self.topic("page-only", **{"web__client__page.ts": "export const page = 1;\n"})
        server_ok = self.topic("server-ok", **{"web__server__main.ts": "export const ok = 2;\n"})
        shared_bad = self.topic("shared-bad", **{"web__shared__api.ts": "export const v = 1;\n", "BREAK_SELFHOST": "1\n"})
        with mock.patch.dict(land.os.environ, {"COVEY_WEB_NODE_MODULES": "", "COVEY_WEB_SELFHOST_DIR": ""}):
            ran, failed, _, env_err, _, _ = land.run_web_checks(page_only, "origin/main")
            self.assertEqual((ran, failed, env_err), (["web_gen_look", "web_lint"], {}, ""))
            ran, failed, repro, env_err, _, _ = land.run_web_checks(server_ok, "origin/main")
            self.assertEqual((ran, failed, env_err), (["web_gen_look", "web_lint", "web_selfhost_api"], {}, ""))
            self.assertEqual(repro["web_selfhost_api"], "(cd web && npm run test:selfhost-api)")
            with self.assertRaises(land.LandError) as caught:
                land.gate(cwd=shared_bad)
            self.assertIn("web_selfhost_api", str(caught.exception))
            self.hand_in(server_ok)
            with mock.patch.object(land, "gate", return_value=None):
                self.hand_in(shared_bad)
            self.assertEqual(land.drive(cwd=self.clone), 0)
        self.assertEqual(self.result("server-ok")["state"], "merged")
        self.assertEqual((self.result("shared-bad")["state"], self.result("shared-bad")["failed"]), ("kicked", ["web_selfhost_api"]))

    def test_web_gate_discovers_non_build_package_tests_and_triggers_view_guards_on_backend_view_edits(self):
        for expected in (
            "covey/app/web/web_collect.py",
            "covey/app/web/web_ops.py",
            "covey/core/board_read.py",
            "covey/core/look.py",
            "covey/core/waiting.py",
        ):
            self.assertIn(expected, land.WEB_BRIDGE_GUARD_PATHS)
        self.commit(
            self.clone, "add web package tests and backend view modules",
            **{
                "covey__app__web__web_collect.py": "VIEW = 'ok'\n",
                "covey__app__web__web_ops.py": "OPS = 'ok'\n",
                "covey__core__board_read.py": "BOARD = 'ok'\n",
                "covey__core__look.py": "LOOK = 'ok'\n",
                "covey__core__waiting.py": "WAIT = 'ok'\n",
                "web__package.json": (
                    '{"name":"w","type":"module","scripts":{'
                    '"lint":"node -e \\"process.exit(0)\\"",'
                    '"test:consistency":"node --test scripts/cross-view-consistency.test.mjs",'
                    '"test:view-guard":"node --test scripts/view-raw-state-guard.test.mjs",'
                    '"test:extra":"node --test scripts/extra-new.test.mjs",'
                    '"test:selfhost-api":"npm run build:selfhost:server && node --test scripts/selfhost-api.test.mjs"'
                    '}}\n'
                ),
                "web__scripts__gen-look.mjs": "process.exit(0);\n",
                "web__scripts__cross-view-consistency.test.mjs": (
                    "import test from 'node:test';\nimport assert from 'node:assert/strict';\nimport fs from 'node:fs';\n"
                    "test('consistency', () => { assert.ok(!fs.existsSync(new URL('../../BREAK_CONSISTENCY', import.meta.url))); });\n"
                ),
                "web__scripts__view-raw-state-guard.test.mjs": (
                    "import test from 'node:test';\nimport assert from 'node:assert/strict';\nimport fs from 'node:fs';\n"
                    "test('guard', () => { assert.ok(!fs.existsSync(new URL('../../BREAK_GUARD', import.meta.url))); });\n"
                ),
                "web__scripts__extra-new.test.mjs": (
                    "import test from 'node:test';\nimport assert from 'node:assert/strict';\nimport fs from 'node:fs';\n"
                    "test('extra', () => { assert.ok(!fs.existsSync(new URL('../BREAK_EXTRA', import.meta.url))); });\n"
                ),
                "web__scripts__selfhost-api.test.mjs": "throw new Error('must skip build-dependent test');\n",
            },
        )
        run("push", "-q", "origin", "main", cwd=self.clone)
        dep = self.clone / "web" / "node_modules" / "fake-dep"
        dep.mkdir(parents=True)
        (dep / "ok").write_text("1\n")

        # 0. Positive path: editing web/ passes gen-look, all non-build test:* (skipping selfhost-api), and lint.
        wt_web_pass = self.topic("web-pass", **{"web__ok.txt": "clean\n"})
        with mock.patch.dict(land.os.environ, {"COVEY_WEB_NODE_MODULES": "", "COVEY_WEB_SELFHOST_DIR": ""}):
            ran, failed, _, env_err, _, _ = land.run_web_checks(wt_web_pass, "origin/main")
            self.assertEqual((ran, failed, env_err), (["web_gen_look", "web_core_tests", "web_lint"], {}, ""))
            self.hand_in(wt_web_pass)
            self.assertEqual(land.drive(cwd=self.clone), 0)
        self.assertEqual(self.result("web-pass")["state"], "merged")

        # 1. Editing web/ runs all non-build test:* scripts (including newly added test:extra) and skips selfhost-api.
        wt_extra = self.topic("web-extra", **{"web__BREAK_EXTRA": "1\n"})
        with mock.patch.dict(land.os.environ, {"COVEY_WEB_NODE_MODULES": "", "COVEY_WEB_SELFHOST_DIR": ""}):
            with self.assertRaises(land.LandError) as ctx_extra:
                land.gate(cwd=wt_extra)
        self.assertIn("web_core_tests", str(ctx_extra.exception))

        # 2. Editing only any backend view-contract file triggers web_view_guards (consistency + view guard).
        for tag, rel_key in (
            ("collect-bad", "covey__app__web__web_collect.py"),
            ("ops-bad", "covey__app__web__web_ops.py"),
            ("board-bad", "covey__core__board_read.py"),
            ("look-bad", "covey__core__look.py"),
        ):
            with self.subTest(tag=tag):
                wt_bad = self.topic(tag, **{rel_key: "CHANGED = 1\n", "BREAK_CONSISTENCY": "1\n"})
                with mock.patch.dict(land.os.environ, {"COVEY_WEB_NODE_MODULES": "", "COVEY_WEB_SELFHOST_DIR": ""}):
                    with self.assertRaises(land.LandError) as ctx_guard:
                        land.gate(cwd=wt_bad)
                self.assertIn("web_view_guards", str(ctx_guard.exception))

        # 3. Editing only covey/core/waiting.py or web_collect.py triggers web_view_guards and drive() bisects/kicks failures.
        wt_wait_ok = self.topic("wait-ok", **{"covey__core__waiting.py": "WAIT = 'ok2'\n"})
        wt_wait_bad = self.topic("wait-bad", **{
            "covey__app__web__web_collect.py": "VIEW = 'bad'\n",
            "BREAK_GUARD": "1\n",
        })
        with mock.patch.dict(land.os.environ, {"COVEY_WEB_NODE_MODULES": "", "COVEY_WEB_SELFHOST_DIR": ""}):
            self.hand_in(wt_wait_ok)
            with mock.patch.object(land, "gate", return_value=None):
                self.hand_in(wt_wait_bad)
            self.assertEqual(land.drive(cwd=self.clone), 0)
        self.assertEqual(self.result("wait-ok")["state"], "merged")
        self.assertEqual((self.result("wait-bad")["state"], self.result("wait-bad")["reason"]), ("kicked", "web"))
        self.assertEqual(self.result("wait-bad")["failed"], ["web_view_guards"])

    def test_start_driver_and_fire_hook_restore_sandbox_home(self):
        real_home = "/real/owner/home"
        sandbox = "/data/state/tmp/agy-home-0123456789abcdef"
        with mock.patch.object(land.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=real_home)):
            for prefix in ("agy-home-a1", "agy-scratch-b2", "agy-account-c3"):
                self.assertEqual(land.host_env({"HOME": f"/x/tmp/{prefix}"})["HOME"], real_home)
            self.assertEqual(land.host_env({"HOME": ""})["HOME"], real_home)
            self.assertEqual(land.host_env({"HOME": "/custom/home"})["HOME"], "/custom/home")

            state = land.home(self.clone)
            with mock.patch.dict(land.os.environ, {"HOME": sandbox}, clear=False), \
                    mock.patch.object(land, "driver_alive", return_value=False), \
                    mock.patch.object(land.subprocess, "Popen") as popen:
                land.start_driver(state, cwd=self.clone)
            popen.assert_called_once()
            self.assertEqual(popen.call_args.kwargs["env"]["HOME"], real_home)

            out = self.root / "hook-home.out"
            run("config", land.HOOK, f"sh -c 'printf %s \"$HOME\" > {out}'", cwd=self.clone)
            with mock.patch.dict(land.os.environ, {"HOME": sandbox}, clear=False):
                proc = land.fire_hook(state, "deadbeef", ["topic-a"], tested=True, cwd=self.clone)
            self.assertIsNotNone(proc)
            self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(out.read_text(), real_home)

    # --- what a batch skips, reuses and puts off ----------------------------------------------------------------------

    def web_skeleton(self, lock=None):
        """main with a web/ whose checks each add a line to $FAKE_WEB_RUNS (look, test, lint) and whose page test wants
        node_modules/fake-dep; with ``lock``, a package-lock.json of that text -> the runs file."""
        runs = self.root / "web-runs.log"
        append = "import fs from 'node:fs';\nfs.appendFileSync(process.env.FAKE_WEB_RUNS, '{}\\n');\n"
        files = {
            "web__.gitignore": "node_modules/\n",
            "web__package.json": '{"name":"w","type":"module","scripts":{"lint":"node scripts/lint.mjs"}}\n',
            "web__scripts__gen-look.mjs": append.format("look"),
            "web__scripts__lint.mjs": append.format("lint"),
            "web__scripts__sensitivity.test.mjs": (
                "import test from 'node:test';\nimport assert from 'node:assert/strict';\nimport fs from 'node:fs';\n"
                "test('has dep', () => {\n  fs.appendFileSync(process.env.FAKE_WEB_RUNS, 'test\\n');\n"
                "  assert.ok(fs.existsSync(new URL('../node_modules/fake-dep/ok', import.meta.url)));\n});\n"),
        }
        if lock:
            files["web__package-lock.json"] = lock
        self.commit(self.clone, "web skeleton", **files)
        run("push", "-q", "origin", "main", cwd=self.clone)
        self.env({"FAKE_WEB_RUNS": str(runs), "COVEY_WEB_NODE_MODULES": "", "COVEY_WEB_SELFHOST_DIR": ""})
        return runs

    def web_runs(self, runs):
        lines = runs.read_text().split() if runs.exists() else []
        return {name: lines.count(name) for name in ("look", "test", "lint")}

    def test_a_batch_skipped_as_tested_still_runs_the_modules_that_read_what_it_changed_outside_the_fingerprint(self):
        # The map: test_ui_rules reads the page, test_other a Python-side file.
        the_map = {"version": 2, "built_at": "then", "modules": {"test_ui_rules": 1, "test_other": 1},
                   "sets": [[0], [1]], "files": {"web/page.ts": {"<module>": 0}, "x.txt": {"<module>": 1}}}
        self.commit(self.clone, "a map", **{"tests__test_map.json": json.dumps(the_map) + "\n", "web__page.ts": "1\n",
                                             "tests__test_ui_rules.py": "", "tests__test_other.py": ""})
        run("push", "-q", "origin", "main", cwd=self.clone)
        self.hand_in(self.topic("a", **{"x.txt": "x\n"}))
        land.drive(cwd=self.clone)  # The Python side changed: a full run, in the driver's ledger.
        # Only the page changes, and breaks what reads it: the fingerprint is a tree that passed.
        self.hand_in(self.topic("b", **{"web__page.ts": "2\n", "web__breaks_ui_rules": ""}))
        land.drive(cwd=self.clone)
        kicked = self.result("b")
        self.assertEqual((kicked["state"], kicked["reason"], kicked["failed"]), ("kicked", "tests", ["test_ui_rules.C.test_y"]))
        self.assertIn((["run", "--force", "tests/test_ui_rules.py"], str(land.home(self.clone) / "test-ledger.jsonl")),
                      self.map_calls())
        # The page fixed: the same skip, the reader runs and passes, the batch lands without a second full run.
        fixed = self.topic("c", **{"web__page.ts": "3\n"})
        before = len(self.map_calls())
        self.hand_in(fixed)
        land.drive(cwd=self.clone)
        self.assertEqual(self.result("c")["state"], "merged")
        self.assertEqual([args for args, _ in self.map_calls()[before:]],
                         [["run", "--full"], ["run", "--force", "tests/test_ui_rules.py"]])

    def test_the_driver_keeps_its_own_ledger_whoever_handed_in(self):
        self.hand_in(self.topic("a", **{"x.txt": "x\n"}))
        self.env({"BRIDGE_TEST_LEDGER": str(self.root / "another-harness-ledger.jsonl")})  # The shell that starts it.
        self.hand_in(self.topic("b", **{"y.txt": "y\n"}))
        land.drive(cwd=self.clone)
        self.assertEqual({ledger for _, ledger in self.map_calls()}, {str(land.home(self.clone) / "test-ledger.jsonl")})
        self.assertFalse((self.root / "another-harness-ledger.jsonl").exists())

    def test_the_driver_does_not_run_again_the_web_checks_a_hand_in_passed_on_the_same_inputs(self):
        runs = self.web_skeleton()
        for package in ("fake-dep",):
            (self.clone / "web" / "node_modules" / package).mkdir(parents=True)
            (self.clone / "web" / "node_modules" / package / "ok").write_text("1\n")
        # 1. One branch on the current main: the batch's tree is the hand-in's, nothing in web/ runs again.
        self.hand_in(self.topic("page", **{"web__page.ts": "1\n"}))
        self.assertEqual(self.web_runs(runs), {"look": 1, "test": 1, "lint": 1})
        entry = land.queued(land.home(self.clone))[0]["web_checks"]
        self.assertEqual(entry["passed"], ["web_gen_look", "web_core_tests", "web_lint"])
        land.drive(cwd=self.clone)
        self.assertEqual(self.web_runs(runs), {"look": 1, "test": 1, "lint": 1})
        self.assertEqual(self.result("page")["web_reused"], ["web_gen_look", "web_core_tests", "web_lint"])
        # 2. With a branch that changes the bridge's side: web/ is the hand-in's, the whole tree is not. The checks
        # that read web/ only are reused; the page tests (which read the rest too) run again.
        self.hand_in(self.topic("page2", **{"web__page.ts": "2\n"}))
        self.hand_in(self.topic("bridge", **{"covey__x.py": "X = 1\n"}))
        land.drive(cwd=self.clone)
        self.assertEqual(self.web_runs(runs), {"look": 2, "test": 3, "lint": 2})
        self.assertEqual(self.result("page2")["web_reused"], ["web_gen_look", "web_lint"])

    def test_a_failing_quick_check_stops_the_hand_in_before_the_web_checks(self):
        runs = self.web_skeleton()
        (self.clone / "web" / "node_modules" / "fake-dep").mkdir(parents=True)
        where = self.topic("taste", **{"web__page.ts": "1\n",
                                       "scripts__code_taste_check.py": "import sys\nprint('TASTE001 bad')\nsys.exit(1)\n"})
        with self.assertRaisesRegex(land.LandError, "the web checks did not run yet.*code_taste_check"):
            land.submit("why", 0, cwd=where, spawn=False)
        self.assertEqual(self.web_runs(runs), {"look": 0, "test": 0, "lint": 0})

    def test_hand_ins_share_one_install_of_the_web_dependencies_per_lock_file_and_keep_one_older(self):
        if not shutil.which("npm"):
            self.skipTest("npm is not installed")
        self.web_skeleton(lock='{"v":1}\n')
        shared = land.home(self.clone) / "web-node-modules"
        installs = self.root / "npm-ci.log"

        def sha(text):
            return hashlib.sha256(text.encode()).hexdigest()

        # No node_modules anywhere: the first hand-in installs the shared one, the next uses it.
        self.hand_in(self.topic("a", **{"web__page.ts": "1\n"}))
        self.hand_in(self.topic("b", **{"web__page.ts": "2\n"}))
        self.assertEqual(len(installs.read_text().splitlines()), 1)
        self.assertEqual((shared / sha('{"v":1}\n') / "node_modules" / ".covey-lock.sha256").read_text().strip(), sha('{"v":1}\n'))
        self.assertFalse((self.root / "a" / "web" / "node_modules").exists())
        # New lock files: one install each, the latest older one kept.
        self.hand_in(self.topic("c", **{"web__package-lock.json": '{"v":2}\n'}))
        self.hand_in(self.topic("d", **{"web__package-lock.json": '{"v":3}\n'}))
        self.assertEqual(len(installs.read_text().splitlines()), 3)
        self.assertEqual(sorted(path.name for path in shared.iterdir() if not path.name.startswith(".") and path.is_dir()),
                         sorted([sha('{"v":2}\n'), sha('{"v":3}\n')]))
        # The registry out of reach: said, nothing queued.
        with mock.patch.dict(os.environ, {"FAKE_NPM_CI_FAIL": "1"}):
            with self.assertRaisesRegex(land.LandError, "web/node_modules not found.*npm ci: npm error network unreachable"):
                land.submit("why", 0, cwd=self.topic("e", **{"web__package-lock.json": '{"v":4}\n'}), spawn=False)

    def test_a_branch_handed_in_again_while_its_earlier_copy_is_in_the_batch_stays_queued(self):
        where = self.topic("a", **{"x.txt": "x\n"})
        self.hand_in(where)
        first = run("rev-parse", "HEAD", cwd=where).strip()
        real, again = land.assemble, []

        def assemble(state, entries, base, cwd):
            built = real(state, entries, base, cwd)
            if not again:  # The topic hands in a second change while the first is in the batch.
                again.append(True)
                self.commit(where, "a's second change", **{"y.txt": "y\n"})
                self.hand_in(where)
            return built
        with mock.patch.object(land, "assemble", assemble):
            land.drive(cwd=self.clone)
        self.assertEqual(self.main_log(), ["a's second change", "a's change", "start"])
        merged = self.result("a")
        self.assertEqual((merged["state"], merged["handed_in"]), ("merged", run("rev-parse", "HEAD", cwd=where).strip()))
        self.assertNotEqual(merged["handed_in"], first)
        self.assertEqual(run("for-each-ref", "refs/land", cwd=self.clone), "")

    def hook_lines(self, out, count):
        for _ in range(200):
            if out.exists() and len(out.read_text().splitlines()) >= count:
                break
            time.sleep(0.05)
        return out.read_text().splitlines() if out.exists() else []

    def test_with_branches_queued_meanwhile_the_hook_waits_for_the_last_batch_of_the_run(self):
        out = self.root / "hook.out"
        run("config", land.HOOK, f"sh -c 'echo {{commit}} {{batch}} {{tested}} >> {out}'", cwd=self.clone)
        real = land.assemble

        def queue_meanwhile(later):
            def assemble(state, entries, base, cwd):
                if later:  # Handed in while this batch runs.
                    self.hand_in(later.pop())
                return real(state, entries, base, cwd)
            return assemble

        self.hand_in(self.topic("a", **{"x.txt": "x\n"}))
        with mock.patch.object(land, "assemble", queue_meanwhile([self.topic("b", **{"y.txt": "y\n"})])):
            land.drive(cwd=self.clone)
        head = run("rev-parse", "origin/main", cwd=self.clone).strip()
        self.assertEqual(self.hook_lines(out, 1), [f"{head} topic-a,topic-b 1"])
        self.assertFalse((land.home(self.clone) / "hook-pending.json").exists())
        # Waited long enough: the next batch does not hold it back any more.
        self.hand_in(self.topic("c", **{"z.txt": "z\n"}))
        with mock.patch.object(land, "HOOK_DEFER_SECONDS", 0), \
                mock.patch.object(land, "assemble", queue_meanwhile([self.topic("d", **{"w.txt": "w\n"})])):
            land.drive(cwd=self.clone)
        lines = self.hook_lines(out, 3)
        self.assertEqual([line.split()[1] for line in lines], ["topic-a,topic-b", "topic-c", "topic-d"])


if __name__ == "__main__":
    unittest.main()
