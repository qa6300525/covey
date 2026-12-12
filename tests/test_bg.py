"""Tests for 长命令 (covey bg): shared topic wake gate, private HOME helper, core/bg safe I/O and covey bg CLI."""
from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import pwd
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import REPO
from support.processes import leftover_check

from covey.app.panels import revisits
from covey.core import bg, bg_cli, butler, collab, home as homes, private_home, projects, topic_first, topic_wake, turn_source
from covey.core.run_dir import HANDOFF
from covey.core.state import Unreadable, write_json
from covey.core.topics import topic_file
from covey.service import memguard

setUpModule, tearDownModule = leftover_check(timeout=5)
BIN_BG = REPO / "bin" / "covey_bg.py"


def _seed_local_topic(state: Path, topic_id: str, chat_id: str = "oc_owner", workdir: str = "/tmp/work",
                      extra: dict | None = None) -> None:
    write_json(state / "owner-chat.json", {"owner": "ou_owner", "chat_id": "oc_owner"})
    os.utime(state / "owner-chat.json", ns=(time.time_ns(), time.time_ns() + 1))
    payload = {"topic_id": topic_id, "chat_id": chat_id, "workdir": workdir}
    if extra:
        payload.update(extra)
    write_json(topic_file(state, topic_id), payload)


def _seed_turn(state: Path, topic_id: str, chat_id: str = "oc_owner", run_name: str = "om_turn1",
               extras: dict | None = None) -> Path:
    task_dir = state / "runs" / run_name
    task_dir.mkdir(parents=True, exist_ok=True)
    handoff = {
        "schema_version": 1,
        "job": {
            "fields": {"job_id": 1, "topic_id": topic_id, "chat_id": chat_id, "message_id": run_name},
            "extras": extras or {},
        },
    }
    write_json(task_dir / HANDOFF, handoff)
    return task_dir


def _run_bg_cli(args: list[str], env: dict[str, str], cwd: Path | None = None,
                timeout: float = 20.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", str(BIN_BG), *args],
        cwd=str(cwd or REPO),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


class PrivateHomeShareTest(unittest.TestCase):
    def test_sandbox_home_and_real_home_are_shared_between_core_and_memguard(self):
        self.assertIs(memguard.is_sandbox_home, private_home.is_sandbox_home)
        self.assertIs(memguard.real_home, private_home.real_home)
        fake_home = "/real/home/user"
        with mock.patch.object(pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=fake_home)):
            for prefix in ("agy-home-abc", "agy-scratch-123", "agy-account-xyz"):
                path = f"/data/tmp/{prefix}"
                self.assertTrue(private_home.is_sandbox_home(path))
                self.assertEqual(private_home.real_home(path), Path(fake_home))
            self.assertTrue(private_home.is_sandbox_home(""))
            self.assertEqual(private_home.real_home(""), Path(fake_home))
            self.assertFalse(private_home.is_sandbox_home("/custom/normal/home"))
            self.assertEqual(private_home.real_home("/custom/normal/home"), Path("/custom/normal/home"))

    def test_restore_sandbox_env_rebases_path_xdg_and_preserves_linked_multi_account_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            acct_home = root / "acct-home"
            dotfiles = root / "dotfiles"
            acct_home.mkdir()
            dotfiles.mkdir()
            (dotfiles / ".bashrc").write_text("# dot\n", encoding="utf-8")
            (acct_home / ".bashrc").symlink_to(dotfiles / ".bashrc")
            (acct_home / ".gitconfig").write_text("[user]\n", encoding="utf-8")

            # Nested agy-home-* -> agy-account-* -> persistent non-passwd acct_home.
            acct_sandbox = root / "tmp" / "agy-account-111"
            turn_sandbox = root / "tmp" / "agy-home-222"
            acct_sandbox.mkdir(parents=True)
            turn_sandbox.mkdir(parents=True)
            (acct_sandbox / ".bashrc").symlink_to(acct_home / ".bashrc")
            (acct_sandbox / ".gitconfig").symlink_to(acct_home / ".gitconfig")
            (turn_sandbox / ".bashrc").symlink_to(acct_sandbox / ".bashrc")
            (turn_sandbox / ".gitconfig").symlink_to(acct_sandbox / ".gitconfig")
            (turn_sandbox / ".gemini").mkdir()

            with mock.patch.object(pwd, "getpwuid", return_value=SimpleNamespace(pw_dir="/unused/passwd/home")):
                self.assertEqual(private_home.real_home(turn_sandbox), acct_home)
                restored = private_home.restore_sandbox_env({
                    "HOME": str(turn_sandbox),
                    "XDG_CONFIG_HOME": f"{turn_sandbox}/.config",
                    "PATH": f"{turn_sandbox}/.local/bin:{turn_sandbox}-other/bin:/usr/bin:",
                    "COVEY_TASK_DIR": "/run/dir",
                })
            self.assertEqual(restored["HOME"], str(acct_home))
            self.assertEqual(restored["XDG_CONFIG_HOME"], f"{acct_home}/.config")
            self.assertEqual(
                restored["PATH"],
                f"{acct_home}/.local/bin:{turn_sandbox}-other/bin:/usr/bin:",
            )
            self.assertEqual(restored["COVEY_TASK_DIR"], "/run/dir")

            # Non-sandbox HOME leaves PATH and XDG_CONFIG_HOME untouched.
            plain_env = {
                "HOME": str(acct_home),
                "XDG_CONFIG_HOME": f"{acct_home}/.config",
                "PATH": f"{acct_home}/.local/bin:/usr/bin",
            }
            self.assertEqual(private_home.restore_sandbox_env(plain_env), plain_env)


class TopicWakeGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    def test_only_a_turn_in_the_hosts_pid_namespace_runs_long_commands(self):
        from types import SimpleNamespace
        for options, runs in (({}, True), ({"sandbox": "danger-full-access"}, True), ({"sandbox": "workspace-write"}, False),
                              ({"sandbox": "read-only"}, False)):
            with self.subTest(options=options):
                self.assertEqual(topic_wake.bg_runs_here(SimpleNamespace(options=options)), runs)

    def test_ordinary_and_project_member_allowed_others_refused(self):
        topic_ok = "a" * 32
        _seed_local_topic(self.state, topic_ok)
        self.assertEqual(topic_wake.bg_refusal(self.state, topic_ok, "oc_owner"), "")
        self.assertEqual(revisits.checks_allowed(self.state, topic_ok, "oc_owner"), "")
        self.assertTrue(revisits.may_revisit(self.state, topic_ok, "oc_owner"))

        # Project member allowed when topic_first is enabled, refused when disabled.
        topic_mem = "b" * 32
        _seed_local_topic(self.state, topic_mem, extra={"project": {"id": "proj1234", "role": projects.MEMBER}})
        with mock.patch.object(topic_first, "enabled", return_value=True):
            self.assertEqual(topic_wake.bg_refusal(self.state, topic_mem, "oc_owner"), "")
        with mock.patch.object(topic_first, "enabled", return_value=False):
            self.assertTrue(topic_wake.bg_refusal(self.state, topic_mem, "oc_owner"))

        # Group chat refused.
        topic_grp = "c" * 32
        _seed_local_topic(self.state, topic_grp, chat_id="oc_group")
        self.assertIn("私聊", topic_wake.bg_refusal(self.state, topic_grp, "oc_group"))

        # External non-local topic refused.
        topic_ext = "d" * 32
        _seed_local_topic(self.state, topic_ext, extra={"origin": {"local": False}})
        self.assertIn("不在本机", topic_wake.bg_refusal(self.state, topic_ext, "oc_owner"))

        # Device topic (non-absolute workdir) refused.
        topic_dev = "e" * 32
        _seed_local_topic(self.state, topic_dev, workdir="gpu1:/home/me/proj")
        self.assertIn("设备", topic_wake.bg_refusal(self.state, topic_dev, "oc_owner"))

        # Proxy topic refused.
        topic_proxy = "f" * 32
        _seed_local_topic(self.state, topic_proxy, extra={"proxy": True})
        self.assertIn("代答", topic_wake.bg_refusal(self.state, topic_proxy, "oc_owner"))

        # Butler topic refused.
        butler_id = butler.butler_topic_id("oc_owner")
        _seed_local_topic(self.state, butler_id)
        self.assertIn("管家", topic_wake.bg_refusal(self.state, butler_id, "oc_owner"))

        # Project lead refused even when butler.configure_state was NOT called (CLI process).
        lead_id = projects.lead_topic_id("oc_owner", "proj1234")
        _seed_local_topic(self.state, lead_id, extra={"project": {"id": "proj1234", "role": projects.LEAD}})
        prev = butler.configure_state(None)
        try:
            with mock.patch.object(projects, "enabled", return_value=True):
                self.assertIn("负责人", topic_wake.bg_refusal(self.state, lead_id, "oc_owner"))
        finally:
            butler.configure_state(prev)

        # Collab channel and non-own-delivery (collab_ask / quick_ask) turns refused.
        channel = collab.channel_id("c123456", topic_ok)
        self.assertIn("协作", topic_wake.bg_refusal(self.state, channel, "oc_owner"))
        ask_job = {turn_source.FIELD: {"v": 1, "kind": turn_source.ASK}}
        self.assertIn("协作", topic_wake.bg_refusal(self.state, topic_ok, "oc_owner", job_record=ask_job))


class SafeReadAndRecordsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_safe_read_blocks_symlink_fifo_dir_oversized_and_corrupt_fail_closed(self):
        missing = self.root / "missing"
        missing.mkdir()
        with self.assertNoLogs(bg.LOG, level="WARNING"):
            res = bg.read_exit(missing)
        self.assertEqual(res.status, bg.READ_MISSING)
        self.assertEqual(bg.classify_exit(bg.KIND_MANAGED, res),
                         (bg.STATE_ABNORMAL, bg.END_WRAPPER_KILLED, None, None))

        # Symlink refused with warning, classified fail-closed (never rc=0).
        real_exit = self.root / "real_exit.json"
        real_exit.write_text(json.dumps({"rc": 0, "ended_at": 100}), encoding="utf-8")
        sym_dir = self.root / "sym"
        sym_dir.mkdir()
        (sym_dir / bg.EXIT_FILE).symlink_to(real_exit)
        with self.assertLogs(bg.LOG, level="WARNING") as logs:
            sym_res = bg.read_exit(sym_dir)
        self.assertEqual(sym_res.status, bg.READ_SYMLINK)
        self.assertTrue(any("symlink" in line for line in logs.output))
        self.assertEqual(bg.classify_exit(bg.KIND_MANAGED, sym_res),
                         (bg.STATE_ABNORMAL, bg.END_EXIT_UNSAFE, None, None))

        # FIFO refused without blocking.
        fifo_dir = self.root / "fifo"
        fifo_dir.mkdir()
        os.mkfifo(fifo_dir / bg.EXIT_FILE)
        with self.assertLogs(bg.LOG, level="WARNING"):
            fifo_res = bg.read_exit(fifo_dir)
        self.assertEqual(fifo_res.status, bg.READ_NOT_REGULAR)
        self.assertEqual(bg.classify_exit(bg.KIND_MANAGED, fifo_res),
                         (bg.STATE_ABNORMAL, bg.END_EXIT_UNSAFE, None, None))

        # Directory refused.
        dir_dir = self.root / "dir_case"
        dir_dir.mkdir()
        (dir_dir / bg.EXIT_FILE).mkdir()
        with self.assertLogs(bg.LOG, level="WARNING"):
            dir_res = bg.read_exit(dir_dir)
        self.assertEqual(dir_res.status, bg.READ_NOT_REGULAR)

        # Oversized (>16 KiB) refused.
        big_dir = self.root / "big"
        big_dir.mkdir()
        (big_dir / bg.EXIT_FILE).write_bytes(b'{"rc":0,"pad":"' + b"x" * (bg.MAX_JSON_BYTES + 64) + b'"}')
        with self.assertLogs(bg.LOG, level="WARNING"):
            big_res = bg.read_exit(big_dir)
        self.assertEqual(big_res.status, bg.READ_TOO_LARGE)
        self.assertEqual(bg.classify_exit(bg.KIND_MANAGED, big_res),
                         (bg.STATE_ABNORMAL, bg.END_EXIT_UNSAFE, None, None))

        # Malformed JSON and bool rc refused.
        bad_dir = self.root / "bad"
        bad_dir.mkdir()
        (bad_dir / bg.EXIT_FILE).write_text("{broken", encoding="utf-8")
        with self.assertLogs(bg.LOG, level="WARNING"):
            bad_res = bg.read_exit(bad_dir)
        self.assertEqual(bad_res.status, bg.READ_INVALID)
        self.assertEqual(bg.classify_exit(bg.KIND_MANAGED, bad_res),
                         (bg.STATE_ABNORMAL, bg.END_EXIT_CORRUPT, None, None))

        bool_dir = self.root / "bool_rc"
        bool_dir.mkdir()
        (bool_dir / bg.EXIT_FILE).write_text('{"rc": true, "ended_at": 100}', encoding="utf-8")
        with self.assertLogs(bg.LOG, level="WARNING"):
            bool_res = bg.read_exit(bool_dir)
        self.assertEqual(bool_res.status, bg.READ_INVALID)

        # Rebooted always abnormal.
        self.assertEqual(bg.classify_exit(bg.KIND_MANAGED, bg.ExitRead(bg.READ_MISSING), rebooted=True),
                         (bg.STATE_ABNORMAL, bg.END_REBOOTED, None, None))

        # Watch vanished is normal external exit with no rc.
        self.assertEqual(bg.classify_exit(bg.KIND_WATCH, bg.ExitRead(bg.READ_MISSING)),
                         (bg.STATE_EXITED, bg.END_WATCH_GONE, None, None))

    def test_log_activity_uses_os_stat_only_and_formats_size_and_age(self):
        log_file = self.root / "out.log"
        log_file.write_bytes(b"a" * 2048)
        now = time.time() + 125.0
        with mock.patch("builtins.open", side_effect=AssertionError("log_activity must never open file")), \
                mock.patch("os.open", side_effect=AssertionError("log_activity must never os.open file")):
            act = bg.log_activity(log_file, now=now)
        self.assertTrue(act.exists)
        self.assertEqual(act.size_bytes, 2048)
        self.assertIn("2.0 KB", bg.format_log_activity(act))
        self.assertIn("分钟前", bg.format_log_activity(act))

        fifo = self.root / "fifo.log"
        os.mkfifo(fifo)
        self.assertFalse(bg.log_activity(fifo).exists)
        self.assertFalse(bg.log_activity(self.root / "nope.log").exists)

    def test_topic_record_round_trip_and_removal(self):
        item = bg.BgCommand(
            id="bg-123456", kind=bg.KIND_MANAGED, label="eval", command=("sleep", "10"),
            command_text="sleep 10", cwd="/tmp", log_path="/tmp/out.log", task_dir="/tmp/run",
            pid=12345, start_ticks="999", boot_id="boot-1", pgid=12346, started_at=100.0,
        )
        bg.change_topic_record(self.root, "topic1",
                               lambda cur: bg.TopicBgRecord("topic1", "oc_owner", (*cur.items, item)))
        loaded = bg.read_topic_record(self.root, "topic1")
        self.assertEqual(len(loaded.items), 1)
        self.assertEqual(loaded.items[0].id, "bg-123456")
        self.assertEqual(len(bg.all_topic_records(self.root)), 1)
        bg.change_topic_record(self.root, "topic1", lambda _: None)
        self.assertEqual(bg.read_topic_record(self.root, "topic1").items, ())
        self.assertFalse(bg.topic_path(self.root, "topic1").exists())

        # Corrupted topic file refuses overwrite via read_for_write.
        corrupt_path = bg.topic_path(self.root, "topic2")
        corrupt_path.parent.mkdir(parents=True, exist_ok=True)
        corrupt_path.write_text("{corrupt", encoding="utf-8")
        with self.assertRaises(Unreadable):
            bg.change_topic_record(self.root, "topic2", lambda cur: cur)
        self.assertEqual(corrupt_path.read_text(encoding="utf-8"), "{corrupt")

    def test_home_shim_dispatches_bg_subcommand(self):
        text = homes.shim_text(Path("/opt/covey/bin"), python="/usr/bin/python3")
        self.assertIn('bg) shift; exec "/usr/bin/python3" -B "/opt/covey/bin/covey_bg.py" "$@" ;;', text)

    def test_unwatch_mark_safe_read_and_timeout_hook_fields_round_trip(self):
        task_dir = self.root / "turn"
        bg.write_unwatch_mark(task_dir, "bg-112233")
        snap = bg.scan_turn_bg(task_dir)
        self.assertEqual(snap.unwatched_ids, ("bg-112233",))

        # Symlinked unwatch.json is refused fail-closed.
        real_mark = self.root / "real_unwatch.json"
        write_json(real_mark, {"schema_version": 1, "id": "bg-445566", "unwatched_at": 10.0})
        sym_dir = bg.run_bg_dir(task_dir, "bg-445566")
        sym_dir.mkdir(parents=True)
        (sym_dir / bg.UNWATCH_FILE).symlink_to(real_mark)
        with self.assertLogs(bg.LOG, level="WARNING"):
            self.assertIsNone(bg.read_unwatch_mark(sym_dir))

        # Round-trip new timeout-hook and wake_kind fields, plus backward-compatible load of older records.
        item = bg.BgCommand(
            id="bg-778899", kind=bg.KIND_MANAGED, label="hooked", command=("sleep", "60"),
            command_text="sleep 60", cwd="/tmp", log_path="/tmp/out.log", task_dir="/tmp/run",
            pid=1234, start_ticks="555", boot_id="boot-1", pgid=1235, started_at=100.0,
            wake_kind=bg.WAKE_HOOK, timeout_hook_seconds=1800, hook_count=2,
            last_hook_at=3700.0, hook_due_at=3700.0,
        )
        loaded = bg.BgCommand.from_dict(item.to_dict())
        self.assertEqual(loaded, item)

        legacy = item.to_dict()
        for key in ("wake_kind", "timeout_hook_seconds", "hook_count", "last_hook_at", "hook_due_at"):
            legacy.pop(key)
        compat = bg.BgCommand.from_dict(legacy)
        self.assertIsNotNone(compat)
        self.assertEqual((compat.wake_kind, compat.timeout_hook_seconds, compat.hook_count,
                          compat.last_hook_at, compat.hook_due_at), ("", 0, 0, None, None))


class BgCliEndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.state.mkdir()
        self.topic_id = "1" * 32
        _seed_local_topic(self.state, self.topic_id, workdir=str(self.state))
        self.task_dir = _seed_turn(self.state, self.topic_id, run_name="om_turn1")
        self.spawned_pgids: list[int] = []
        self.spawned_pids: list[int] = []

    def tearDown(self):
        for pgid in self.spawned_pgids:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except OSError:
                pass
        for pid in self.spawned_pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def _env(self, **over) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(Path(self.tmp.name) / "normal-home"),
            "COVEY_TASK_DIR": str(self.task_dir),
            "COVEY_STATE": str(self.state),
            "COVEY_TOPIC": self.topic_id,
        }
        env.update(over)
        return env

    def _register_cleanup(self, item: bg.BgCommand) -> None:
        if item.pgid > 0:
            self.spawned_pgids.append(item.pgid)
        if item.pid > 0:
            self.spawned_pids.append(item.pid)

    def test_refuses_without_task_dir_or_failed_gate(self):
        env_no_turn = {"PATH": os.environ.get("PATH", ""), "HOME": self.tmp.name}
        res = _run_bg_cli(["list"], env_no_turn)
        self.assertEqual(res.returncode, bg_cli.REFUSED)
        self.assertIn("COVEY_TASK_DIR", res.stderr)

        # Group chat topic refused before launching command.
        grp_topic = "2" * 32
        _seed_local_topic(self.state, grp_topic, chat_id="oc_group", workdir=str(self.state))
        grp_dir = _seed_turn(self.state, grp_topic, chat_id="oc_group", run_name="om_grp")
        res = _run_bg_cli(["start", "--", "echo", "nope"],
                          self._env(COVEY_TASK_DIR=str(grp_dir), COVEY_TOPIC=grp_topic))
        self.assertEqual(res.returncode, bg_cli.REFUSED)
        self.assertIn("私聊", res.stderr)
        self.assertFalse((grp_dir / bg.FOLDER).exists())

    def test_start_fast_fail_reports_exit_code_tail_and_marks_seen(self):
        script = "import sys\nfor i in range(25): print(f'line-{i}')\nsys.exit(7)"
        res = _run_bg_cli(["start", "--label", "quick", "--", sys.executable, "-c", script], self._env())
        self.assertEqual(res.returncode, 7, res.stderr)
        self.assertIn("退出码 7", res.stdout)
        self.assertIn("line-24", res.stdout)
        self.assertNotIn("line-0\n", res.stdout)
        self.assertIn("仅显示最后 20 行", res.stdout)
        self.assertNotIn("[1]+", res.stdout)
        snap = bg.scan_turn_bg(self.task_dir)
        self.assertEqual(len(snap.started), 1)
        self.assertEqual(snap.started[0].rc, 7)
        self.assertTrue(snap.started[0].seen)
        self.assertEqual(snap.seen_ids, (snap.started[0].id,))
        out_lines = Path(snap.started[0].log_path).read_text(encoding="utf-8").splitlines()
        self.assertEqual(out_lines, [f"line-{i}" for i in range(25)])
        tail_lines = [line for line in res.stdout.splitlines() if line.startswith("line-")]
        self.assertEqual(tail_lines, [f"line-{i}" for i in range(5, 25)])

    def test_wrapper_omits_job_control_noise_on_silent_error_missing_command_and_sigkill(self):
        # 1. Silent non-zero exit leaves out.log completely empty (no "[1]+  Exit 7" line).
        silent = _run_bg_cli(["start", "--label", "silent-err", "--", sys.executable, "-c", "import sys; sys.exit(7)"],
                             self._env())
        self.assertEqual(silent.returncode, 7, silent.stderr)
        self.assertIn("（日志为空）", silent.stdout)
        self.assertNotIn("[1]+", silent.stdout)
        silent_item = [it for it in bg.scan_turn_bg(self.task_dir).started if it.label == "silent-err"][0]
        self.assertEqual(Path(silent_item.log_path).read_text(encoding="utf-8"), "")

        # 2. Command not found keeps the real shell diagnostic in out.log without job-control noise.
        missing = _run_bg_cli(["start", "--label", "missing-cmd", "--", "covey_nonexistent_cmd_unit_test"],
                              self._env())
        self.assertEqual(missing.returncode, 127, missing.stderr)
        self.assertNotIn("[1]+", missing.stdout)
        missing_item = [it for it in bg.scan_turn_bg(self.task_dir).started if it.label == "missing-cmd"][0]
        missing_log = Path(missing_item.log_path).read_text(encoding="utf-8")
        self.assertIn("covey_nonexistent_cmd_unit_test", missing_log)
        self.assertNotIn("[1]+", missing_log)

        # 3. Target command inherits stdout/stderr on out.log with fd 3 closed and keeps its own PGID.
        fd_script = (
            "import os, sys; "
            "fds = sorted(int(x) for x in os.listdir('/proc/self/fd') if x.isdigit()); "
            "print('OUT_OK', flush=True); "
            "print('ERR_OK', file=sys.stderr, flush=True); "
            "print('HAS_FD3=' + str(3 in [f for f in fds if os.path.exists(f'/proc/self/fd/{f}')]), flush=True); "
            "sys.exit(9)"
        )
        fd_res = _run_bg_cli(["start", "--label", "fd-check", "--", sys.executable, "-c", fd_script], self._env())
        self.assertEqual(fd_res.returncode, 9, fd_res.stderr)
        fd_item = [it for it in bg.scan_turn_bg(self.task_dir).started if it.label == "fd-check"][0]
        self.assertGreater(fd_item.pgid, 0)
        self.assertNotEqual(fd_item.pgid, fd_item.pid)
        fd_log = Path(fd_item.log_path).read_text(encoding="utf-8").splitlines()
        self.assertEqual(fd_log, ["OUT_OK", "ERR_OK", "HAS_FD3=False"])

    def test_start_background_restores_sandbox_home_keeps_task_dir_and_survives_kill9_on_group(self):
        sandbox_home = Path(self.tmp.name) / "tmp" / "agy-home-deadbeef"
        sandbox_home.mkdir(parents=True)
        custom_log = Path(self.tmp.name) / "custom.log"
        cmd = (
            "import os, sys, time; "
            "print('HOME=' + os.environ.get('HOME', ''), flush=True); "
            "print('TASK=' + os.environ.get('COVEY_TASK_DIR', ''), flush=True); "
            "print('ARGS=' + '|'.join(sys.argv[1:]), flush=True); "
            "time.sleep(30)"
        )
        res = _run_bg_cli(
            ["start", "--label", "eval-1", "--log", str(custom_log), "--",
             sys.executable, "-c", cmd, "--label", "inner", "--log", "inner.log"],
            self._env(HOME=str(sandbox_home)),
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("已在后台跑", res.stdout)
        self.assertIn("不用写 revisit", res.stdout)

        snap = bg.scan_turn_bg(self.task_dir)
        self.assertEqual(len(snap.started), 1)
        item = snap.started[0]
        self._register_cleanup(item)
        self.assertGreater(item.pgid, 0)
        self.assertNotEqual(item.pgid, item.pid)

        log_text = custom_log.read_text(encoding="utf-8")
        expected_real = pwd.getpwuid(os.getuid()).pw_dir
        self.assertIn(f"HOME={expected_real}", log_text)
        self.assertIn(f"TASK={self.task_dir}", log_text)
        self.assertIn("ARGS=--label|inner|--log|inner.log", log_text)

        # Send SIGKILL to the command's own process group: wrapper must survive and write exit.json (rc=137).
        os.killpg(item.pgid, signal.SIGKILL)
        bg_dir = bg.run_bg_dir(self.task_dir, item.id)
        exit_read = bg.ExitRead(bg.READ_MISSING)
        for _ in range(60):
            exit_read = bg.read_exit(bg_dir)
            if exit_read.status == bg.READ_OK:
                break
            time.sleep(0.05)
        self.assertEqual(exit_read.status, bg.READ_OK)
        self.assertIsNotNone(exit_read.info)
        self.assertEqual(exit_read.info.rc, 137)
        # Wrapper must not append bash job-control "[1]+  Killed ..." lines into out.log.
        final_log = custom_log.read_text(encoding="utf-8")
        self.assertNotIn("[1]+", final_log)
        self.assertNotIn("Killed", final_log)

    def test_start_preserves_non_sandbox_custom_home(self):
        normal_home = Path(self.tmp.name) / "custom-home"
        normal_home.mkdir()
        res = _run_bg_cli(
            ["start", "--", sys.executable, "-c", "import os; print('H=' + os.environ.get('HOME', ''))"],
            self._env(HOME=str(normal_home)),
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"H={normal_home}", res.stdout)

    def test_list_merges_topic_record_and_current_turn_with_log_stat(self):
        old_log = Path(self.tmp.name) / "old.log"
        old_log.write_text("hello world\n", encoding="utf-8")
        old_item = bg.BgCommand(
            id="bg-aa11bb", kind=bg.KIND_MANAGED, label="prev-run", command=("echo", "old"),
            command_text="echo old", cwd=str(self.state), log_path=str(old_log), task_dir=str(self.state / "runs" / "old"),
            pid=999999, start_ticks="1", boot_id="boot-old", pgid=999998, started_at=time.time() - 600,
            state=bg.STATE_EXITED, rc=0, ended_at=time.time() - 500, end_reason=bg.END_OK,
        )
        bg.change_topic_record(self.state, self.topic_id,
                               lambda _: bg.TopicBgRecord(self.topic_id, "oc_owner", (old_item,)))

        start_res = _run_bg_cli(["start", "--label", "cur-run", "--", sys.executable, "-c", "import time; time.sleep(30)"],
                                self._env())
        self.assertEqual(start_res.returncode, 0, start_res.stderr)
        cur_item = bg.scan_turn_bg(self.task_dir).started[0]
        self._register_cleanup(cur_item)

        list_res = _run_bg_cli(["list"], self._env())
        self.assertEqual(list_res.returncode, 0, list_res.stderr)
        self.assertIn("bg-aa11bb", list_res.stdout)
        self.assertIn("prev-run", list_res.stdout)
        self.assertIn(cur_item.id, list_res.stdout)
        self.assertIn("cur-run", list_res.stdout)
        self.assertIn("最后写入", list_res.stdout)

    def test_stop_and_watch_and_sandbox_permission_fallback(self):
        # 1. Start a managed long command and stop it cleanly.
        start_res = _run_bg_cli(["start", "--label", "to-stop", "--", sys.executable, "-c", "import time; time.sleep(30)"],
                                self._env())
        self.assertEqual(start_res.returncode, 0, start_res.stderr)
        item = bg.scan_turn_bg(self.task_dir).started[0]
        self._register_cleanup(item)

        stop_res = _run_bg_cli(["stop", item.id], self._env())
        self.assertEqual(stop_res.returncode, 0, stop_res.stderr)
        self.assertIn("已停掉", stop_res.stdout)
        snap = bg.scan_turn_bg(self.task_dir)
        self.assertEqual(len(snap.stop_marks), 1)
        self.assertTrue(snap.stop_marks[0].stopped)
        self.assertFalse(snap.stop_marks[0].pending_bridge)

        # Wait briefly and verify process group is gone.
        for _ in range(40):
            alive, _ = bg.probe_identity(item)
            if not alive:
                break
            time.sleep(0.05)
        self.assertFalse(bg.probe_identity(item)[0])

        # 2. Watch an external process: stop refuses signal and process stays alive.
        ext = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])

        def _cleanup_ext():
            if ext.poll() is None:
                ext.kill()
            ext.wait(timeout=5)

        self.addCleanup(_cleanup_ext)
        watch_res = _run_bg_cli(["watch", str(ext.pid), "--label", "ext-proc"], self._env())
        self.assertEqual(watch_res.returncode, 0, watch_res.stderr)
        self.assertIn("不提供停掉信号", watch_res.stdout)
        watched = [entry for entry in bg.scan_turn_bg(self.task_dir).started if entry.kind == bg.KIND_WATCH][0]
        self.assertEqual(watched.pid, ext.pid)
        self.assertEqual(watched.pgid, 0)

        stop_watch = _run_bg_cli(["stop", watched.id], self._env())
        self.assertEqual(stop_watch.returncode, bg_cli.REFUSED)
        self.assertIn("不提供停掉信号", stop_watch.stderr)
        self.assertIsNone(ext.poll())  # External process untouched!

        # 3. Sandbox EPERM fallback writes pending_bridge stop mark in current turn dir.
        turn2 = _seed_turn(self.state, self.topic_id, run_name="om_turn2")
        ctx = bg_cli.TurnContext(state_dir=self.state, task_dir=turn2, topic_id=self.topic_id, chat_id="oc_owner")
        fake_cross = dataclasses.replace(item, id="bg-cc22dd", state=bg.STATE_RUNNING)
        with mock.patch.object(bg, "verify_stop_target",
                               return_value=bg.StopVerification(ok=False, permission_denied=True, reason="EPERM")):
            ok, msg = bg_cli._stop_one(ctx, fake_cross)
        self.assertTrue(ok)
        self.assertIn("Bridge 代停", msg)
        marks = bg.scan_turn_bg(turn2).stop_marks
        self.assertEqual(len(marks), 1)
        self.assertEqual((marks[0].id, marks[0].stopped, marks[0].pending_bridge), ("bg-cc22dd", False, True))

        # 4. Ownership refusal for unknown id.
        unknown = _run_bg_cli(["stop", "bg-000000"], self._env())
        self.assertNotEqual(unknown.returncode, 0)
        self.assertIn("找不到长命令", unknown.stderr)

    def test_start_and_watch_refuse_isolated_pid_namespace(self):
        ctx = bg_cli.TurnContext(state_dir=self.state, task_dir=self.task_dir, topic_id=self.topic_id, chat_id="oc_owner")
        err = io.StringIO()
        with mock.patch.object(os, "readlink", return_value=str(os.getpid() + 1000)), \
                contextlib.redirect_stderr(err):
            self.assertTrue(bg_cli._isolated_pid_namespace())
            start_args = SimpleNamespace(command=["sleep", "1"], label="", log="")
            self.assertEqual(bg_cli.cmd_start(start_args, ctx), bg_cli.REFUSED)
            watch_args = SimpleNamespace(pid=12345, label="")
            self.assertEqual(bg_cli.cmd_watch(watch_args, ctx), bg_cli.REFUSED)
        self.assertIn("独立 PID 命名空间", err.getvalue())

    def test_start_supports_cwd_timeout_hook_json_and_restores_path_xdg(self):
        work_sub = Path(self.tmp.name) / "subdir"
        work_sub.mkdir()
        sandbox_home = Path(self.tmp.name) / "tmp" / "agy-home-cafebabe"
        sandbox_home.mkdir(parents=True)
        custom_log = Path(self.tmp.name) / "cwd-check.log"
        cmd = (
            "import os, time; "
            "print('CWD=' + os.getcwd(), flush=True); "
            "print('HOME=' + os.environ.get('HOME', ''), flush=True); "
            "print('XDG=' + os.environ.get('XDG_CONFIG_HOME', ''), flush=True); "
            "print('PATH=' + os.environ.get('PATH', ''), flush=True); "
            "time.sleep(30)"
        )
        env = self._env(
            HOME=str(sandbox_home),
            XDG_CONFIG_HOME=f"{sandbox_home}/.config",
            PATH=f"{sandbox_home}/.local/bin:{os.environ.get('PATH', '')}",
        )
        res = _run_bg_cli(
            ["start", "--label", "cwd-job", "--cwd", str(work_sub), "--log", str(custom_log),
             "--timeout-hook", "120", "--json", "--", sys.executable, "-c", cmd],
            env,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        payload = json.loads(res.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["op"], "start")
        self.assertFalse(payload["fast_failed"])
        self.assertEqual(payload["cwd"], str(work_sub.absolute()))
        self.assertEqual(payload["timeout_hook_seconds"], 120)
        item = bg.scan_turn_bg(self.task_dir).started[0]
        self._register_cleanup(item)
        self.assertEqual(item.timeout_hook_seconds, 120)

        log_text = custom_log.read_text(encoding="utf-8")
        expected_real = pwd.getpwuid(os.getuid()).pw_dir
        self.assertIn(f"CWD={work_sub.resolve()}", log_text)
        self.assertIn(f"HOME={expected_real}", log_text)
        self.assertIn(f"XDG={expected_real}/.config", log_text)
        self.assertIn(f"PATH={expected_real}/.local/bin:", log_text)
        self.assertNotIn(str(sandbox_home), log_text)

        # Missing --cwd and negative --timeout-hook return exit code 2 with JSON error when --json is set.
        bad_cwd = _run_bg_cli(["start", "--cwd", str(self.state / "no-such-dir"), "--json", "--", "true"], self._env())
        self.assertEqual(bad_cwd.returncode, 2)
        self.assertFalse(json.loads(bad_cwd.stdout)["ok"])

        bad_hook = _run_bg_cli(["start", "--timeout-hook", "-5", "--json", "--", "true"], self._env())
        self.assertEqual(bad_hook.returncode, 2)
        self.assertFalse(json.loads(bad_hook.stdout)["ok"])

        # Fast-failing command with --json and --timeout-hook 0 reports rc and tail cleanly.
        fast = _run_bg_cli(
            ["start", "--timeout-hook", "0", "--json", "--", sys.executable, "-c", "import sys; print('hi'); sys.exit(3)"],
            self._env(),
        )
        self.assertEqual(fast.returncode, 3)
        fast_data = json.loads(fast.stdout)
        self.assertTrue(fast_data["fast_failed"])
        self.assertEqual(fast_data["rc"], 3)
        self.assertEqual(fast_data["timeout_hook_seconds"], 0)
        self.assertIn("hi", fast_data["tail"])

    def test_watch_log_start_ticks_json_and_unwatch_without_signalling(self):
        ext1 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        ext2 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])

        def _cleanup_exts():
            for proc in (ext1, ext2):
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=5)

        self.addCleanup(_cleanup_exts)
        from covey.core.process import process_identity

        ident1 = process_identity(ext1.pid)
        self.assertIsNotNone(ident1)
        ticks1 = str(ident1["start_ticks"])

        # Mismatched or invalid --start-ticks is rejected before registering.
        bad_ticks = _run_bg_cli(["watch", str(ext1.pid), "--start-ticks", "999999999999"], self._env())
        self.assertEqual(bad_ticks.returncode, 1)
        self.assertIn("start-ticks", bad_ticks.stderr)

        non_digit = _run_bg_cli(["watch", str(ext1.pid), "--start-ticks", "not-a-num"], self._env())
        self.assertEqual(non_digit.returncode, 2)

        ext_log = Path(self.tmp.name) / "ext1.log"
        ext_log.write_text("step 1\n", encoding="utf-8")
        res1 = _run_bg_cli(
            ["watch", str(ext1.pid), "--label", "ext-1", "--log", str(ext_log),
             "--start-ticks", ticks1, "--timeout-hook", "600", "--json"],
            self._env(),
        )
        self.assertEqual(res1.returncode, 0, res1.stderr)
        w1 = json.loads(res1.stdout)
        self.assertTrue(w1["ok"])
        self.assertEqual(w1["log_path"], str(ext_log))
        self.assertEqual(w1["timeout_hook_seconds"], 600)
        self.assertEqual(w1["start_ticks"], ticks1)

        # Register a second watch and a managed command to test list --json, stop hint and unwatch guards.
        res2 = _run_bg_cli(["watch", str(ext2.pid), "--label", "ext-2", "--timeout-hook", "0"], self._env())
        self.assertEqual(res2.returncode, 0, res2.stderr)

        m_res = _run_bg_cli(["start", "--label", "managed-1", "--json", "--",
                             sys.executable, "-c", "import time; time.sleep(30)"], self._env())
        self.assertEqual(m_res.returncode, 0, m_res.stderr)
        m_id = json.loads(m_res.stdout)["id"]
        for entry in bg.scan_turn_bg(self.task_dir).started:
            if entry.id == m_id:
                self._register_cleanup(entry)

        list_json = _run_bg_cli(["--json", "list"], self._env())
        self.assertEqual(list_json.returncode, 0, list_json.stderr)
        listed = {row["id"]: row for row in json.loads(list_json.stdout)["items"]}
        self.assertIn(w1["id"], listed)
        self.assertTrue(listed[w1["id"]]["log_activity"]["exists"])
        self.assertEqual(listed[w1["id"]]["timeout_hook_seconds"], 600)

        # stop on watch refuses and hints unwatch; unwatch on managed refuses and hints stop.
        stop_w = _run_bg_cli(["stop", w1["id"]], self._env())
        self.assertEqual(stop_w.returncode, bg_cli.REFUSED)
        self.assertIn("unwatch", stop_w.stderr)

        unwatch_m = _run_bg_cli(["unwatch", m_id], self._env())
        self.assertEqual(unwatch_m.returncode, bg_cli.REFUSED)
        self.assertIn("covey bg stop", unwatch_m.stderr)

        # unwatch single external watch writes mark, hides from list, and leaves ext1 alive.
        unw1 = _run_bg_cli(["unwatch", w1["id"], "--json"], self._env())
        self.assertEqual(unw1.returncode, 0, unw1.stderr)
        self.assertTrue(json.loads(unw1.stdout)["ok"])
        self.assertIsNone(ext1.poll())
        after_one = {row["id"] for row in json.loads(_run_bg_cli(["list", "--json"], self._env()).stdout)["items"]}
        self.assertNotIn(w1["id"], after_one)

        # unwatch --all cancels remaining external watch without touching ext2 or managed command.
        unw_all = _run_bg_cli(["unwatch", "--all", "--json"], self._env())
        self.assertEqual(unw_all.returncode, 0, unw_all.stderr)
        unw_all_data = json.loads(unw_all.stdout)
        self.assertEqual(len(unw_all_data["unwatched"]), 1)
        self.assertIsNone(ext2.poll())
        after_all = {row["id"] for row in json.loads(_run_bg_cli(["list", "--json"], self._env()).stdout)["items"]}
        self.assertEqual(after_all, {m_id})


if __name__ == "__main__":
    unittest.main()
