"""Local runtime locks protect cloud records without locking their filesystem."""
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from support import REPO
from covey.core import locks, logs, session_state


# How long a fresh interpreter may take to import from the checkout and finish. Only a wait until: on NFS an
# open of a source file can stick in the kernel in steps of about 10 s, which no CPU margin predicts (6 loops of
# 4 children at load ~440, 2026-11-05: 20 of 1,022 rounds over 20 s, the longest 32 s; 47 s in a build). Four
# tests wait this long, so a hang shared by every child ends at test_map's MODULE_TIMEOUT, as one module error.
CHILD_DEADLINE = 240


CHILD = """
import fcntl, sys
from pathlib import Path
from covey.core.file_lock import file_lock
try:
    with file_lock(Path(sys.argv[1]), operation=fcntl.LOCK_EX | fcntl.LOCK_NB):
        print("held", flush=True)
        input()
except BlockingIOError:
    print("busy", flush=True)
"""


class RuntimeLockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.cloud = self.home / "cloud"
        self.cloud.mkdir()
        self.runtime = self.home / "runtime"
        patch = mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(self.runtime)})
        patch.start()
        self.addCleanup(patch.stop)

    def child(self, path, code=CHILD):
        child = subprocess.Popen([sys.executable, "-B", "-c", code, str(path)], cwd=REPO,
                                 env=os.environ.copy(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        def stop():
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=10)
        self.addCleanup(stop)
        return child

    def line(self, child):
        ready, _, _ = select.select([child.stdout], [], [], CHILD_DEADLINE)
        self.assertTrue(ready, "child did not report lock acquisition")
        line = child.stdout.readline().strip()
        if not line:
            self.fail(child.communicate(timeout=10)[1])
        return line

    def mapped(self, path):
        return self.runtime / (hashlib.sha256(os.fsencode(path.resolve())).hexdigest() + ".lock")

    def local_only(self, calls):
        """A stand-in for fcntl.flock that fails the test when a descriptor it locks is not a file in COVEY_LOCK_ROOT."""
        flock = fcntl.flock
        def lock(fd, operation):
            number = fd if isinstance(fd, int) else fd.fileno()
            opened = os.fstat(number)
            identities = {(p.stat().st_dev, p.stat().st_ino) for p in self.runtime.glob("*.lock")}
            self.assertIn((opened.st_dev, opened.st_ino), identities, "flock reached cloud")
            calls.append(operation)
            return flock(fd, operation)
        return lock

    def test_shared_lock_uses_runtime_file_and_never_unlinks_it(self):
        record = self.cloud / "record.json"
        lock = locks.shared_file_lock(record)
        target = self.mapped(lock.path)
        with lock:
            self.assertTrue(target.is_file())
            self.assertFalse(lock.path.exists())
            self.assertFalse(locks.remove_unused_lock(record))
        inode = target.stat().st_ino
        locks.remove_unused_lock(record)
        self.assertEqual(target.stat().st_ino, inode)
        self.assertIsNone(lock.fd)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.runtime.stat().st_mode & 0o777, 0o700)

    def test_canonical_aliases_share_reentrant_lock(self):
        alias = self.home / "alias"
        alias.symlink_to(self.cloud, target_is_directory=True)
        first = locks.shared_file_lock(self.cloud / "r")
        second = locks.shared_file_lock(alias / "r")
        self.assertIs(first, second)
        with first, second:
            self.assertEqual(first.depth, 2)

    def test_crossprocess_contention_release_and_sigkill(self):
        from covey.core.file_lock import file_lock
        path = self.cloud / "shared.lock"
        with file_lock(path):
            contender = self.child(path)
            self.assertEqual(self.line(contender), "busy")
            self.assertEqual(contender.wait(timeout=10), 0)
        holder = self.child(path)
        self.assertEqual(self.line(holder), "held")
        with self.assertRaises(BlockingIOError):
            with file_lock(path, operation=fcntl.LOCK_EX | fcntl.LOCK_NB):
                self.fail("second holder")
        holder.send_signal(signal.SIGKILL)
        self.assertEqual(holder.wait(timeout=10), -signal.SIGKILL)
        with file_lock(path, operation=fcntl.LOCK_EX | fcntl.LOCK_NB):
            pass
        holder = self.child(path)
        self.assertEqual(self.line(holder), "held")
        holder.communicate("\n", timeout=10)
        self.assertEqual(holder.returncode, 0)
        with file_lock(path, operation=fcntl.LOCK_EX | fcntl.LOCK_NB):
            pass

    def test_multiple_processes_serialize_durable_updates(self):
        record = self.cloud / "count"
        record.write_text("0")
        code = """
import sys
from pathlib import Path
from covey.core.locks import shared_file_lock
record = Path(sys.argv[1])
for _ in range(20):
    with shared_file_lock(record):
        record.write_text(str(int(record.read_text()) + 1))
"""
        children = [self.child(record, code) for _ in range(4)]
        for child in children:
            _, error = child.communicate(timeout=CHILD_DEADLINE)
            self.assertEqual(child.returncode, 0, error)
        self.assertEqual(record.read_text(), "80")
        self.assertEqual(list(self.cloud.iterdir()), [record])
        self.assertEqual(len(list(self.runtime.iterdir())), 1)

    def test_all_lock_sites_avoid_flock_on_cloud_files(self):
        # An extension's own lock sites (MASO's session lease) are its tests' (test_ext_locks.py there).
        from covey.core.saved_results import _locked_results
        from covey.core.session_guard import _locked_guard
        from covey.feishu.web_service import locked
        from covey.service.manager import config_lock
        calls = []
        with mock.patch.object(fcntl, "flock", self.local_only(calls)):
            with locks.shared_file_lock(self.cloud / "job"):
                pass
            with session_state._locked_session_state(self.cloud / "session"):
                pass
            with _locked_guard(self.cloud / "guards" / "id"):
                pass
            ctx = SimpleNamespace(state_dir=self.cloud)
            with _locked_results(ctx, "job", create=True):
                pass
            with _locked_results(ctx, "job"):
                pass
            with config_lock(self.cloud / "manager"):
                pass
            with locked(self.cloud, wait=0):
                pass
            log = self.cloud / "bridge.log"
            log.write_text("durable log\n")
            self.assertTrue(logs.rotate_live(log, max_bytes=1))
            self.assertEqual(log.with_name("bridge.log.1").read_text(), "durable log\n")
        self.assertGreaterEqual(len(calls), 10)
        self.assertFalse(list(self.cloud.rglob("*.lock")))

    def test_repo_command_and_state_lock_sites_avoid_flock_on_cloud_files(self):
        """``covey repo use`` (a topic's worktree and the read worktrees, the task's repos.json), the home switch, a
        device's reap and the history index locked their files in place: on a cloud disk whose flock fails (ENOSYS) every
        ``covey repo use --write`` failed though the services had COVEY_LOCK_ROOT (T1128)."""
        from covey.core import device_reap, history_index, home_switch, repomap, topic_repos
        calls = []
        task = self.cloud / "runs" / "task"
        with mock.patch.object(fcntl, "flock", self.local_only(calls)):
            with repomap._tree_locked(self.cloud / "worktrees" / "T7-abcdef12" / ".core.lock", "建不了"):
                pass
            with repomap._tree_locked(self.cloud / "worktrees" / "_read" / "core" / ".lock", "建不了"):
                pass
            topic_repos.add_request(task, {"name": "core", "mode": "write"})
            topic_repos.add_edit(task, {"op": "add", "path": "/absolute/repo"})
            with home_switch.locked(self.cloud):
                pass
            with device_reap._locked(self.cloud, "box"):
                pass
            with history_index._build_lock(self.cloud):
                pass
        self.assertGreaterEqual(len(calls), 7)
        self.assertFalse(list(self.cloud.rglob("*.lock")))
        self.assertEqual(([row["name"] for row in topic_repos.requests(task)], len(topic_repos.edits(task))), (["core"], 1))

    def test_a_task_runners_run_lock_is_held_and_looked_at_in_the_runtime_directory(self):
        """runs/<key>/runner.lock (core/run_dir.py): the runner holds it, and the Bridge's look (run_lock_held) and a second
        runner of the job see it held, all in COVEY_LOCK_ROOT, nothing on the cloud disk; a SIGKILL lets go of it. No test
        held a runner's lock with COVEY_LOCK_ROOT set though every task runner takes it (T1136's audit)."""
        from covey.core import run_dir
        runner = """
import sys
from pathlib import Path
from covey.core import run_dir
print(run_dir.hold_run_lock(Path(sys.argv[1]), wait=0), flush=True)
input()
"""
        directory = self.cloud / "runs" / "m7"
        directory.mkdir(parents=True)
        self.addCleanup(run_dir.release_run_lock, directory)
        calls = []
        holder = self.child(directory, runner)
        self.assertEqual(self.line(holder), "True")
        with mock.patch.object(fcntl, "flock", self.local_only(calls)):
            self.assertTrue(run_dir.run_lock_held(directory))
            self.assertTrue(run_dir.runner_here(directory, patient=False))  # No runner.json or wake.json: the lock says.
            self.assertIs(run_dir.hold_run_lock(directory, wait=0), False)
        holder.send_signal(signal.SIGKILL)
        self.assertEqual(holder.wait(timeout=10), -signal.SIGKILL)
        with mock.patch.object(fcntl, "flock", self.local_only(calls)):
            self.assertFalse(run_dir.run_lock_held(directory))
            self.assertIs(run_dir.hold_run_lock(directory, wait=0), True)
        run_dir.release_run_lock(directory)
        self.assertGreaterEqual(len(calls), 4)
        self.assertEqual(list(directory.iterdir()), [])
        self.assertTrue(self.mapped(directory / run_dir.RUN_LOCK).is_file())

    def test_repo_command_without_a_lock_root_says_what_to_set(self):
        """Without COVEY_LOCK_ROOT the repo command locks the file in place, as before; where flock fails it says so in
        words (not a traceback), and not as something the next turn's sandbox would fix."""
        from covey.core import repomap
        lock = self.cloud / "worktrees" / ".core.lock"
        lock.parent.mkdir(parents=True)
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            with repomap._tree_locked(lock, "建不了"):
                self.assertTrue(lock.is_file())
            with mock.patch("fcntl.flock", side_effect=OSError(errno.ENOSYS, "Function not implemented")):
                with self.assertRaises(repomap.RepoError) as raised:
                    with repomap._tree_locked(lock, "建不了 worktree 目录 x"):
                        pass
        self.assertIn("COVEY_LOCK_ROOT", str(raised.exception))
        self.assertFalse(raised.exception.later)
        # Only what a sandbox refuses is one for the next turn (Neon's review of 20c1da1c): not an I/O error.
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            for number, later in ((errno.EACCES, True), (errno.EROFS, True), (errno.EIO, False)):
                with mock.patch("fcntl.flock", side_effect=OSError(number, os.strerror(number))), \
                        self.assertRaises(repomap.RepoError) as raised:
                    with repomap._tree_locked(lock, "建不了"):
                        pass
                self.assertEqual(raised.exception.later, later, number)
        # The task's repos.json the same way (Neon's review of 20c1da1c): its lock is beside it, under topic_repos.
        from covey.core import topic_repos
        task = self.cloud / "runs" / "task"
        task.mkdir(parents=True)
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            with mock.patch("fcntl.flock", side_effect=OSError(errno.ENOSYS, "Function not implemented")):
                with self.assertRaisesRegex(repomap.RepoError, "repos.json.*COVEY_LOCK_ROOT"):
                    repomap._noted(topic_repos.add_request, task, {"name": "core"})
                with self.assertRaisesRegex(repomap.RepoError, "COVEY_LOCK_ROOT"):
                    repomap._noted(topic_repos.add_edit, task, {"op": "add", "path": "/absolute/repo"})
            with mock.patch("fcntl.flock", side_effect=OSError(errno.EIO, "I/O error")), self.assertRaises(OSError):
                repomap._noted(topic_repos.add_request, task, {"name": "core"})  # Not a lock it lacks: as it is.
        self.assertFalse(self.runtime.exists())

    def test_a_lock_directory_refused_here_is_said_in_words_not_a_traceback(self):
        """In Codex's sandbox (a user namespace) the parents of COVEY_LOCK_ROOT show as nobody's, file_lock refuses them
        (ValueError), and covey repo and the history index ended in a traceback (T1136's audit): words now, not one for a
        later turn; any other ValueError of a command without COVEY_LOCK_ROOT stays as it is."""
        from covey.core import history_index, repomap, topic_repos
        shared = self.home / "shared"
        shared.mkdir()
        shared.chmod(0o777)  # As unsafe an ancestor as one whose owner cannot be told.
        self.addCleanup(shared.chmod, 0o700)
        task = self.cloud / "runs" / "task"
        task.mkdir(parents=True)
        with mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(shared / "locks")}):
            with self.assertRaises(repomap.RepoError) as raised:
                with repomap._tree_locked(self.cloud / "worktrees" / ".core.lock", "建不了"):
                    pass
            self.assertIn("COVEY_LOCK_ROOT", str(raised.exception))
            self.assertFalse(raised.exception.later)
            with self.assertRaisesRegex(repomap.RepoError, "repos.json.*COVEY_LOCK_ROOT"):
                repomap._noted(topic_repos.add_request, task, {"name": "core"})
            with self.assertRaisesRegex(history_index.Busy, "COVEY_LOCK_ROOT"):
                with history_index._build_lock(self.cloud):
                    pass
        with mock.patch.dict(os.environ), self.assertRaisesRegex(ValueError, "other"):
            del os.environ["COVEY_LOCK_ROOT"]
            repomap._noted(mock.Mock(side_effect=ValueError("other")), task, {"name": "core"})
        self.assertFalse((shared / "locks").exists())

    def test_the_history_index_says_it_has_no_locks_not_that_another_builds(self):
        from covey.core import history_index
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            with mock.patch("fcntl.flock", side_effect=OSError(errno.ENOSYS, "Function not implemented")), \
                    self.assertRaisesRegex(history_index.Busy, "COVEY_LOCK_ROOT"):
                with history_index._build_lock(self.cloud):
                    pass
            with mock.patch("fcntl.flock", side_effect=BlockingIOError(errno.EAGAIN, "busy")), \
                    self.assertRaisesRegex(history_index.Busy, "正在建"):
                with history_index._build_lock(self.cloud):
                    pass

    def test_the_agy_budget_hook_counts_under_a_runtime_lock(self):
        """agy's tool-budget hook flocked its count in the agy home under the state directory: on a cloud disk without
        flock it failed and passed every call, the budget gone (Neon's review of 20c1da1c). With COVEY_LOCK_ROOT the
        home names the count's lock there and the hook locks that; without, the count itself, as before."""
        from covey.app import prompts
        from covey.backends.agy import budget_hook, home as agy_home
        budget = {"calls": 2, "text": prompts.BUDGET_TEXT.replace("{calls}", "2")}
        (self.cloud / "home" / ".gemini").mkdir(parents=True)
        call = {"toolCall": {"name": "run_command"}, "conversationId": "c"}
        with agy_home.PrivateHome(self.cloud / "state", self.cloud / "home", None, {}, budget=budget) as home:
            state = home / agy_home.BUDGET_STATE
            self.assertTrue(str(json.loads(state.read_text())["lock"]).startswith(str(self.runtime)))
            with mock.patch.object(fcntl, "flock", self.local_only([])):
                calls = [budget_hook.decide(state, call) for _ in range(3)]
        self.assertEqual([answer.get("decision") for answer in calls], ["ask", "ask", "deny"])
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            with agy_home.PrivateHome(self.cloud / "state2", self.cloud / "home", None, {}, budget=budget) as home:
                state = home / agy_home.BUDGET_STATE
                self.assertNotIn("lock", json.loads(state.read_text()))
                calls = [budget_hook.decide(state, call) for _ in range(3)]
        self.assertEqual([answer.get("decision") for answer in calls], ["ask", "ask", "deny"])

    def test_every_flock_locks_a_file_from_file_lock(self):
        """Each ``fcntl.flock`` in the package locks a descriptor core/file_lock.py opened (``open_lock``, ``file_lock``),
        so COVEY_LOCK_ROOT moves it off a cloud disk; the few that do not are listed here with why. A new lock site that
        opens its file itself fails this, as covey repo's did (T1128)."""
        import ast
        known = {
            ("covey/core/locks.py", "__exit__"): "unlocks the descriptor _open_locked took",
            ("covey/core/locks.py", "remove_unused_lock"): "returns before it without COVEY_LOCK_ROOT",
            ("covey/core/file_lock.py", "file_lock"): "the lock itself",
            ("covey/core/process.py", "instance_lock"): "macOS AF_UNIX single-instance lock under /tmp/covey-<uid>, never on the cloud disk",
            ("covey/core/node_agent.py", "take_lock"): "a device's daemon, its home on the device's own disk",
            ("covey/core/node_agent.py", "running"): "the same lock, only looked at",
            ("covey/service/manager.py", "deploy_lock"): "shared with scripts/deploy_bridge.sh, which locks it in place",
            ("covey/service/browser_host.py", "take_profile"): "the browser profile's lock, shared with an extension's "
                                                              "one-shot browser commands, which lock it in place",
            ("covey/service/browser_host.py", "locked"): "the browser service's single instance, the same file for one "
                                                        "started by the Manager and one started by hand",
            ("covey/backends/agy/budget_hook.py", "decide"): "agy's hook, the standard library only: it locks the "
                                                            "file in COVEY_LOCK_ROOT home.py names (runtime_path)",
            ("covey/backends/agy/account_homes.py", "prepare"): "an agy account directory",
        }
        found, unchecked = set(), set()
        for path in sorted((Path(REPO) / "covey").rglob("*.py")):
            name = path.relative_to(REPO).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"))
            in_functions = set()
            for function in ast.walk(tree):
                if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                opened = any(isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", ""))
                             in ("open_lock", "file_lock") for node in ast.walk(function))
                for node in ast.walk(function):
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "flock"
                            and getattr(node.func.value, "id", "") == "fcntl"):
                        in_functions.add(node)
                        if not opened:
                            found.add((name, function.name))
            # What the walk above cannot see (T1136's audit): a flock outside any function, one imported by name or
            # under another name, and fcntl's other locks (lockf, F_SETLK, F_OFD_SETLK), which this check would miss.
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "fcntl":
                    unchecked.add((name, "from fcntl import " + ", ".join(alias.name for alias in node.names)))
                elif isinstance(node, ast.Import):
                    unchecked |= {(name, "import fcntl as " + alias.asname) for alias in node.names
                                  if alias.name == "fcntl" and alias.asname}
                elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "flock"
                        and getattr(node.func.value, "id", "") == "fcntl" and node not in in_functions):
                    unchecked.add((name, f"fcntl.flock outside a function, line {node.lineno}"))
                elif (isinstance(node, ast.Attribute) and getattr(node.value, "id", "") == "fcntl"
                        and (node.attr == "lockf" or node.attr.startswith(("F_SETLK", "F_OFD_SETLK")))):
                    unchecked.add((name, f"fcntl.{node.attr}, line {node.lineno}"))
        self.assertEqual(unchecked, set(), "a lock this check cannot follow: flock a descriptor of core/file_lock.py")
        self.assertEqual(found - set(known), set(), "flock on a file opened in place: use core/file_lock.py")
        self.assertEqual(set(known) - found - {("covey/core/file_lock.py", "file_lock"), ("covey/core/locks.py", "__exit__")},
                         set(), "listed here but gone: take it out")

    def test_default_uses_original_flock_and_propagates_enosys(self):
        path = self.cloud / "original.lock"
        probe = """
import fcntl, sys
with open(sys.argv[1], "r+") as handle:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("held", flush=True)
    except BlockingIOError:
        print("busy", flush=True)
"""
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            with locks.SharedFileLock(path) as lock:
                self.assertEqual(os.fstat(lock.fd).st_ino, path.stat().st_ino)
                child = self.child(path, probe)
                self.assertEqual(self.line(child), "busy")
                child.wait(timeout=10)
            with mock.patch("fcntl.flock", side_effect=OSError(errno.ENOSYS, "unsupported")):
                with self.assertRaises(OSError) as raised:
                    with locks.SharedFileLock(path):
                        pass
            self.assertEqual(raised.exception.errno, errno.ENOSYS)
        self.assertFalse(self.runtime.exists())

    def test_saved_results_lock_recreated_after_runtime_directory_loss(self):
        from covey.core.saved_results import _locked_results
        ctx = SimpleNamespace(state_dir=self.cloud)
        with self.assertRaises(FileNotFoundError):
            with _locked_results(ctx, "job"):
                pass
        self.assertFalse((self.cloud / "verified-results").exists())
        with _locked_results(ctx, "job", create=True):
            pass
        # Simulate a reboot only after every holder has exited.
        for path in self.runtime.iterdir():
            path.unlink()
        self.runtime.rmdir()
        with _locked_results(ctx, "job"):
            self.assertTrue(self.runtime.is_dir())

    def test_rejects_symlink_or_nonprivate_root_and_files(self):
        from covey.core.file_lock import file_lock
        path = self.cloud / "unsafe.lock"
        self.runtime.mkdir(mode=0o700)
        target = self.mapped(path)
        other = self.home / "other"
        other.write_text("keep")
        for kind in ("symlink", "hardlink", "directory", "fifo", "mode"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    target.symlink_to(other)
                elif kind == "hardlink":
                    os.link(other, target)
                elif kind == "directory":
                    target.mkdir()
                elif kind == "fifo":
                    os.mkfifo(target, 0o600)
                else:
                    target.touch()
                    target.chmod(0o644)  # Not touch(mode=): a 077 umask would leave it private.
                try:
                    with self.assertRaises((ValueError, OSError)):
                        with file_lock(path):
                            pass
                finally:
                    target.rmdir() if kind == "directory" else target.unlink()
        self.assertEqual(other.read_text(), "keep")
        self.runtime.chmod(0o755)
        with self.assertRaises((ValueError, OSError)):
            with file_lock(path):
                pass
        self.runtime.rmdir()
        self.runtime.symlink_to(self.cloud, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            with file_lock(path):
                pass

    def test_rejects_empty_relative_and_symlink_ancestor_roots(self):
        from covey.core.file_lock import file_lock
        alias = self.home / "alias"
        alias.symlink_to(self.cloud, target_is_directory=True)
        for value in ("", "relative", str(alias / "runtime")):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": value}):
                with self.assertRaises((ValueError, OSError)):
                    with file_lock(self.cloud / "lock"):
                        pass

    def test_rejects_foreign_owned_runtime_root_and_file(self):
        from covey.core.file_lock import file_lock
        path = self.cloud / "owner.lock"
        with file_lock(path):
            pass
        for target in (self.runtime, self.mapped(path)):
            identity = target.stat().st_ino
            fstat = os.fstat
            def foreign_owner(fd):
                info = fstat(fd)
                if info.st_ino == identity:
                    fields = list(info)
                    fields[4] = os.geteuid() + 1
                    return os.stat_result(fields)
                return info
            with self.subTest(target=target), mock.patch("os.fstat", side_effect=foreign_owner):
                with self.assertRaises(ValueError):
                    with file_lock(path):
                        pass

    def test_runtime_descriptors_close_on_success_and_failure(self):
        from covey.core.file_lock import file_lock
        for _ in range(30):
            with file_lock(self.cloud / "fd") as fd:
                self.assertFalse(os.get_inheritable(fd))
            with self.assertRaises(OSError):
                os.fstat(fd)
        opened = []
        real_open = os.open
        def track(*args, **kwargs):
            fd = real_open(*args, **kwargs)
            opened.append(fd)
            return fd
        with mock.patch("os.open", side_effect=track), \
                mock.patch("fcntl.flock", side_effect=OSError(errno.ENOSYS, "unsupported")):
            with self.assertRaises(OSError):
                with file_lock(self.cloud / "failure"):
                    pass
        for fd in opened:
            with self.assertRaises(OSError):
                os.fstat(fd)
