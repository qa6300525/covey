"""换主目录 (docs/operations.md 换主目录): the record's states (core/home_switch.py), the Bridge's steps (app/launch/home_switch.py), the
manifest changed only by service/manager.py ``move_home`` and put back by ``restore_home``, the Manager's restore of a new home
that never came up (``settle_home_switch``), and the page's three changes (app/web/web_settings.py ``home_check``, ``home_set``,
``home_switch_cancel``)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from covey.app.launch import home_switch as flow
from covey.core import home as homes, home_files, home_switch as records
from covey.core.process import service_key
from covey.core.state import read_json, write_json
from covey.service import manager


class SwitchCase(unittest.TestCase):
    """A state directory whose service a Manager root registers in home A, its data root's install.json naming A too."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        self.data = self.root / "data"
        self.services = self.data / "bridge-services"
        self.a, self.b = self.root / "A", self.root / "B"
        self.a.mkdir()
        (self.a / "notes.txt").write_text("the owner's\n")  # A taken-over home.
        self.data.mkdir()
        write_json(self.data / "install.json", {"workdir": str(self.a), "profile": "bot"})
        self.command = [sys.executable, "-B", "/absolute/release/bin/covey_bridge.py", "--harness", "unified",
                        "--state-dir", str(self.state), "--workdir", str(self.a), "--profile", "bot"]
        self.first = manager.register(self.services, self.state, self.command, workdir=self.a, profile="bot",
                                      environment={"LARK_BRIDGE_DATA_HOME": str(self.data)}, health_timeout=60)
        kept = tuple(root for root in homes.TEMP_ROOTS
                     if not any(str(self.root).startswith(form.rstrip("/") + "/") for form in homes._forms(root)))
        for patcher in (mock.patch.object(manager, "ensure_manager"),
                        mock.patch.object(homes, "TEMP_ROOTS", kept),
                        mock.patch("covey.core.paths.service_root", return_value=self.services),
                        mock.patch("covey.core.paths.data_home", return_value=self.data),
                        mock.patch.dict(os.environ, {"COVEY_MANAGED": "1", "HOME": str(self.root / "me")})):
            patcher.start()
            self.addCleanup(patcher.stop)
        (self.root / "me").mkdir()
        self.runtime = SimpleNamespace(shutdown=threading.Event(), log=lambda text: self.lines.append(text),
                                       access=SimpleNamespace(owner_chat=lambda: "oc_dm"), state_dir=self.state)
        self.lines, self.sent = [], []
        self.messenger = SimpleNamespace(send_message=lambda profile, chat, text, key, **kw: self.sent.append((chat, text, key))
                                         or {"message_id": "om_1"})
        self.voice = SimpleNamespace(safe_key=lambda key: key)
        self.bridge = flow.HomeSwitch(self.runtime, self.messenger, self.voice)

    def manifest(self):
        return read_json(manager.manifest_path(self.services, service_key(self.state)))

    def ctx(self, workdir=None):
        return SimpleNamespace(state_dir=self.state, default_workdir=workdir or self.a, profile="bot")

    def ask(self, **payload):
        return flow.requested(self.state, self.a, {"path": str(self.b), "mode": "seed", **payload}, op="op1",
                              owner_chat="oc_dm")

    def record(self):
        return records.read(self.state)

    def as_new_bridge(self, workdir):
        """A Bridge started by the Manager after the change: another process, its ``--workdir`` ``workdir``."""
        bridge = flow.HomeSwitch(self.runtime, self.messenger, self.voice)
        with mock.patch.object(flow.os, "getpid", return_value=os.getpid() + 10_000):
            bridge.tick(self.ctx(workdir))
        return bridge


class RecordTest(SwitchCase):
    def test_every_state_moves_only_where_the_table_says_and_an_end_never_moves(self):
        self.assertEqual(set(records.TRANSITIONS), set(records.STATES))
        for state in records.ENDED:
            self.assertEqual(records.TRANSITIONS[state], (), state)
        started = records.begin(self.state, {"state": records.QUEUED, "to": str(self.b)})
        sid = started["id"]
        self.assertIsNone(records.move(self.state, sid, records.RESTARTING), "queued never restarts before waiting")
        self.assertIsNone(records.move(self.state, "hs-other", records.WAITING), "only the latest change moves")
        for state in (records.WAITING, records.PREPARING, records.RESTARTING, records.VERIFYING, records.DONE):
            self.assertEqual(records.move(self.state, sid, state)["state"], state)
        for state in records.STATES:
            self.assertIsNone(records.move(self.state, sid, state), state)
        self.assertEqual(self.record()["state"], records.DONE)

    def test_a_change_under_way_refuses_another_and_an_ended_one_is_replaced(self):
        first = records.begin(self.state, {"state": records.QUEUED, "to": str(self.b)})
        self.assertIsNone(records.begin(self.state, {"state": records.QUEUED, "to": str(self.root / "C")}))
        self.assertIsNone(records.begin(self.state, {"state": records.CHECKED, "to": str(self.root / "C")}))
        records.move(self.state, first["id"], records.CANCELLED)
        second = records.begin(self.state, {"state": records.CHECKED, "to": str(self.root / "C")})
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(self.record()["to"], str(self.root / "C"))
        self.assertTrue(records.path(self.state).read_text().endswith("}\n"))
        self.assertEqual(sorted(p.name for p in self.state.iterdir() if p.name.startswith(".home-switch")), [],
                         "written whole: no temporary file is left")


class MoveHomeTest(SwitchCase):
    def test_the_manifest_its_command_and_install_json_move_together_and_the_generation_goes_up(self):
        self.b.mkdir()
        seen = []
        done = manager.move_home(self.services, self.state, self.b, before=seen.append)
        after = self.manifest()
        self.assertEqual(after["workdir"], str(self.b))
        self.assertEqual(after["command"][after["command"].index("--workdir") + 1], str(self.b))
        self.assertEqual([word for word in after["command"] if word != str(self.b)],
                         [word for word in self.command if word != str(self.a)])
        self.assertEqual(after["generation"], self.first["generation"] + 1)
        self.assertEqual(read_json(self.data / "install.json"), {"workdir": str(self.b), "profile": "bot"})
        self.assertEqual(seen, [{"workdir": str(self.a), "command": self.command, "generation": self.first["generation"],
                                 "install_workdir": str(self.a)}])
        self.assertEqual(done["previous"], seen[0])
        for field in ("environment", "profile", "log", "health_timeout", "state_dir", "desired_state"):
            self.assertEqual(after[field], self.first[field], field)
        manager.ensure_manager.assert_called_once_with(self.services)
        self.assertEqual(manager.restore_home(self.services, self.state, done["previous"]), self.first["generation"] + 2)
        back = self.manifest()
        self.assertEqual((back["workdir"], back["command"]), (str(self.a), self.command))
        self.assertEqual(read_json(self.data / "install.json")["workdir"], str(self.a))

    def test_the_equals_form_is_moved_and_a_command_without_workdir_is_refused(self):
        self.assertEqual(manager.with_workdir(["/x", "--workdir=/old", "--y"], "/new"), ["/x", "--workdir=/new", "--y"])
        with self.assertRaisesRegex(ValueError, "no --workdir"):
            manager.with_workdir(["/x", "--profile", "p"], "/new")

    def test_what_a_restart_would_cut_short_a_deploy_and_a_missing_directory_refuse_and_change_nothing(self):
        with self.assertRaisesRegex(ValueError, "not a directory"):
            manager.move_home(self.services, self.state, self.b)
        self.b.mkdir()
        (self.state / "proxy" / "batches").mkdir(parents=True)
        (self.state / "proxy" / "batches" / "b1.json").write_text(json.dumps({"status": "sending"}))
        with self.assertRaises(manager.Refused) as refused:
            manager.move_home(self.services, self.state, self.b)
        self.assertEqual(refused.exception.refusals, ["a 代答 batch is being sent (b1)"])
        (self.state / "proxy" / "batches" / "b1.json").unlink()
        import fcntl
        held = os.open(self.services / "deploy.lock", os.O_RDWR | os.O_CREAT, 0o644)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with self.assertRaisesRegex(ValueError, "a deploy is running"):
            manager.move_home(self.services, self.state, self.b)
        fcntl.flock(held, fcntl.LOCK_UN)
        with self.assertRaisesRegex(ValueError, "stop"):
            manager.move_home(self.services, self.state, self.b, before=lambda previous: (_ for _ in ()).throw(ValueError("stop")))
        self.assertEqual(self.manifest(), self.first)
        self.assertEqual(read_json(self.data / "install.json")["workdir"], str(self.a))

    def test_change_settings_still_never_takes_the_home(self):
        with self.assertRaisesRegex(ValueError, "not kept in a service manifest"):
            manager.change_settings(self.services, self.state, {"WORKDIR": str(self.b)})
        self.assertEqual(self.manifest()["workdir"], str(self.a))


class ManagerRestoreTest(SwitchCase):
    def restarting(self, at):
        self.b.mkdir(exist_ok=True)
        record = records.begin(self.state, {"state": records.QUEUED, "from": str(self.a), "to": str(self.b)})
        records.move(self.state, record["id"], records.WAITING)
        records.move(self.state, record["id"], records.PREPARING)
        manager.move_home(self.services, self.state, self.b, before=lambda previous: records.move(
            self.state, record["id"], records.RESTARTING, previous=previous, now=at))
        return record["id"]

    def test_a_new_home_never_healthy_past_the_timeout_is_put_back_once(self):
        sid = self.restarting(at=time.time() - 61)
        moved = self.manifest()
        boss = manager.Manager(self.services)
        status = {"status": "backoff", "generation": moved["generation"], "failures": 3}
        self.assertTrue(boss.settle_home_switch(moved, status))
        back = self.manifest()
        self.assertEqual((back["workdir"], back["command"]), (str(self.a), self.command))
        self.assertEqual(back["generation"], moved["generation"] + 1)
        self.assertEqual(read_json(self.data / "install.json")["workdir"], str(self.a))
        found = self.record()
        self.assertEqual((found["id"], found["state"], found["restored_by"], found["told"]), (sid, "rolled_back", "manager", False))
        self.assertEqual(found["error"], "换到新主目录后 60 秒内新的 Bridge 启动后就退出了，已自动换回原来的主目录")
        self.assertFalse(boss.settle_home_switch(self.manifest(), status), "only once")
        self.assertEqual(self.manifest()["generation"], back["generation"])

    def test_a_new_home_it_cannot_enter_is_said_so(self):
        self.restarting(at=time.time() - 61)
        self.b.chmod(0o000)
        self.addCleanup(self.b.chmod, 0o755)
        manager.Manager(self.services).settle_home_switch(self.manifest(), {"status": "backoff"})
        self.assertIn("新目录进不去（权限不够）", self.record()["error"])

    def test_not_before_the_timeout_not_while_it_answers_and_not_once_the_manifest_moved_on(self):
        self.restarting(at=time.time() - 30)
        moved, boss = self.manifest(), manager.Manager(self.services)
        self.assertFalse(boss.settle_home_switch(moved, {"status": "backoff"}))
        records.note(self.state, self.record()["id"], at=time.time() - 300)
        me = {"pid": os.getpid(), "start": "x"}
        with mock.patch.object(manager, "is_owned", return_value=True):
            self.assertFalse(boss.settle_home_switch(moved, {"process": me, "generation": moved["generation"],
                                                             "health": {"process": me}}))
        self.assertFalse(boss.settle_home_switch({**moved, "workdir": str(self.a)}, {"status": "backoff"}))
        self.assertEqual(self.manifest(), moved)
        self.assertEqual(self.record()["state"], records.RESTARTING)
        with mock.patch.object(manager, "is_owned", return_value=False):  # Gone: no answer from its generation.
            self.assertTrue(boss.settle_home_switch(moved, {"process": me, "generation": moved["generation"]}))

    def test_a_service_without_a_change_is_never_read_while_it_answers(self):
        boss, me = manager.Manager(self.services), {"pid": os.getpid()}
        with mock.patch.object(manager, "is_owned", return_value=True), mock.patch.object(records, "read") as read:
            boss.settle_home_switch(self.first, {"process": me, "generation": self.first["generation"], "health": {"process": me}})
        read.assert_not_called()

    def test_the_reconcile_pass_restores_before_it_starts_anything(self):
        self.restarting(at=time.time() - 120)
        boss = manager.Manager(self.services)
        with mock.patch.object(boss, "_start") as start:
            boss.reconcile(self.manifest())
        start.assert_not_called()
        self.assertEqual(self.record()["state"], records.ROLLED_BACK)


class FlowTest(SwitchCase):
    def test_home_set_is_refused_without_a_manager_a_good_path_a_fitting_mode_or_while_one_is_under_way(self):
        with mock.patch.dict(os.environ, {"COVEY_MANAGED": "0"}):
            with self.assertRaisesRegex(ValueError, "不是由服务托管"):
                self.ask()
        with self.assertRaisesRegex(ValueError, "检查没通过：这是家目录"):
            flow.requested(self.state, self.a, {"path": str(self.root / "me"), "mode": "adopt"})
        with self.assertRaisesRegex(ValueError, "检查没通过：和现在的一样"):
            flow.requested(self.state, self.a, {"path": str(self.a), "mode": "adopt"})
        with self.assertRaisesRegex(ValueError, "只能选 Covey 新建"):
            self.ask(mode="adopt")
        with self.assertRaisesRegex(ValueError, "mode"):
            self.ask(mode="move")
        with self.assertRaisesRegex(ValueError, "不认识 workdir"):
            self.ask(workdir="/x")
        with self.assertRaisesRegex(ValueError, "runs_template"):
            self.ask(config={"runs_template": "/abs/{run}"})
        self.assertIsNone(self.record())
        first = self.ask()
        self.assertEqual((first["state"], first["to"], first["from"], first["pid"]), ("queued", str(self.b), str(self.a), os.getpid()))
        with self.assertRaisesRegex(ValueError, "已经在换主目录了"):
            self.ask()
        seeded = self.root / "C"
        seeded.mkdir()
        (seeded / "x").write_text("x")
        records.move(self.state, first["id"], records.CANCELLED)
        with self.assertRaisesRegex(ValueError, "只能接管"):
            flow.requested(self.state, self.a, {"path": str(seeded), "mode": "seed"})

    def test_waiting_looks_at_what_a_restart_cuts_short_and_never_at_the_running_topics(self):
        sid = self.ask()["id"]
        flow.go(self.state, sid)
        self.assertEqual(self.record()["state"], "waiting")
        batch = self.state / "proxy" / "batches" / "b1.json"
        batch.parent.mkdir(parents=True)
        batch.write_text(json.dumps({"status": "sending"}))
        with mock.patch.object(manager, "move_home") as moved:
            self.assertTrue(self.bridge.tick(self.ctx()))
            self.assertTrue(self.bridge.tick(self.ctx()))
        moved.assert_not_called()
        found = self.record()
        self.assertEqual((found["state"], found["waiting"], found["tries"]), ("waiting", ["代答批次在发送"], 2))
        self.assertFalse(self.b.exists(), "nothing prepared while it waits")
        with mock.patch("covey.core.run_dir.restart_blockers", return_value=[{"job_id": 7, "status": "running"}]):
            self.assertEqual(flow.waiting_words(manager.restart_refusals(self.state))[0], "任务 #7 没有自己的任务进程，重启会打断它")
        self.assertEqual(manager.restart_refusals(self.state), ["a 代答 batch is being sent (b1)"],
                         "a topic in its own task runner is no refusal (run_dir.restart_blockers)")

    def test_ten_minutes_of_refusals_end_it_as_timeout_with_nothing_changed(self):
        sid = self.ask()["id"]
        flow.go(self.state, sid)
        (self.state / "launch-forms").mkdir()
        (self.state / "launch-forms" / "f.json").write_text(json.dumps({"status": "creating_worktree"}))
        self.bridge.tick(self.ctx(), now=time.time() + flow.WAIT_MOST + 1)
        found = self.record()
        self.assertEqual((found["state"], found["told"]), ("timeout", True))  # Ended and told in the same look.
        self.assertIn("启动卡正在建 worktree", found["error"])
        self.assertEqual(self.manifest(), self.first)
        self.assertFalse(self.b.exists())
        self.assertEqual(len(self.sent), 1)
        self.assertIn("主目录先没换", self.sent[0][1])
        self.bridge.tick(self.ctx())
        self.assertEqual(len(self.sent), 1, "told once")

    def test_with_nothing_to_wait_for_the_home_is_made_and_the_manifest_moved_with_its_previous_kept_first(self):
        sid = self.ask(config={"cache_env": True})["id"]
        flow.go(self.state, sid)
        self.assertTrue(self.bridge.tick(self.ctx()))
        found = self.record()
        self.assertEqual(found["state"], "restarting")
        self.assertTrue(homes.seeded(self.b))
        self.assertIn("AGENTS.md", found["prepared"])
        self.assertEqual(found["previous"]["workdir"], str(self.a))
        self.assertIsNone(found["home_json"], "there was no home.json")
        self.assertTrue(homes.read(self.state).cache_env)
        self.assertEqual(self.manifest()["workdir"], str(self.b))
        self.assertEqual(self.manifest()["generation"], self.first["generation"] + 1)
        self.assertEqual(found["pid"], os.getpid())
        self.bridge.tick(self.ctx())  # The old Bridge, before the Manager replaced it: it never checks the new home itself.
        self.assertEqual(self.record()["state"], "restarting")
        self.assertEqual(self.sent, [])
        homes.path(self.state).unlink()
        records.move(self.state, sid, records.FAILED)
        manager.restore_home(self.services, self.state, found["previous"])  # Back in A, where the next change starts from.
        again = self.ask(path=str(self.root / "B2"))["id"]  # No settings sent: a home Covey made gets home.json's defaults.
        flow.go(self.state, again)
        with mock.patch.object(manager, "move_home"):
            self.bridge.tick(self.ctx())
        self.assertEqual(homes.read(self.state), homes.HomeConfig())
        self.assertIsNone(self.record()["home_json"])

    def test_a_new_bridge_in_the_new_home_checks_it_and_tells_the_owner_once(self):
        sid = self.ask()["id"]
        flow.go(self.state, sid)
        self.bridge.tick(self.ctx())
        bridge = self.as_new_bridge(self.b)
        found = self.record()
        self.assertEqual((found["state"], found["told"]), ("done", True))
        self.assertEqual(len(self.sent), 1)
        chat, text, key = self.sent[0]
        self.assertEqual(chat, "oc_dm")
        self.assertIn(f"主目录换好了：`{self.b}`", text)
        self.assertIn("deploy_bridge.sh", text)
        self.assertIn(f"--workdir 要改用 `{self.b}`", text)
        self.assertEqual(key, f"home-switch-{sid}-done")
        bridge.tick(self.ctx(self.b))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.manifest()["workdir"], str(self.b))

    def test_a_new_home_it_cannot_write_is_rolled_back_once_with_home_json_put_back(self):
        homes.write(self.state, homes.HomeConfig(runs_template="{home}/r/{no}/{run}"))
        before = homes.path(self.state).read_text()
        sid = self.ask(config={"cache_env": True})["id"]
        flow.go(self.state, sid)
        self.bridge.tick(self.ctx())
        self.assertNotEqual(homes.path(self.state).read_text(), before)
        moved = self.manifest()
        with mock.patch.object(flow, "probe", return_value=False):
            bridge = self.as_new_bridge(self.b)
        found = self.record()
        self.assertEqual((found["state"], found["restored_by"]), ("rolled_back", "bridge"))
        self.assertIn("新目录写不进（权限不够）", found["error"])
        back = self.manifest()
        self.assertEqual((back["workdir"], back["command"], back["generation"]), (str(self.a), self.command,
                                                                               moved["generation"] + 1))
        self.assertEqual(homes.path(self.state).read_text(), before)
        self.assertTrue(found["config_back"])
        self.assertEqual(len(self.sent), 1)
        self.assertIn(f"已自动换回 `{self.a}`", self.sent[0][1])
        old = self.as_new_bridge(self.a)  # The Bridge the Manager starts in the old home again: nothing more.
        old.tick(self.ctx(self.a))
        self.assertEqual(self.manifest()["generation"], back["generation"])
        self.assertEqual(len(self.sent), 1)
        self.assertIsNotNone(bridge)

    def test_a_bridge_that_died_checking_rolls_back_and_one_still_in_the_old_home_says_so(self):
        sid = self.ask()["id"]
        flow.go(self.state, sid)
        self.bridge.tick(self.ctx())
        records.move(self.state, sid, records.VERIFYING, pid=1)
        self.as_new_bridge(self.b)
        self.assertEqual(self.record()["state"], "rolled_back")
        self.assertIn("上一次核验新目录时 Covey 退出了", self.record()["error"])
        self.assertEqual(self.manifest()["workdir"], str(self.a))
        second = self.ask(mode="seed")["id"]  # B is a home Covey made now: seed again.
        flow.go(self.state, second)
        self.bridge.tick(self.ctx())
        self.as_new_bridge(self.a)  # Restarted by a deploy with the old --workdir meanwhile.
        self.assertEqual(self.record()["state"], "rolled_back")
        self.assertIn(f"Covey 重启后用的还是 {self.a}", self.record()["error"])

    def test_queued_and_never_acknowledged_is_cancelled_by_the_next_bridge_and_never_made(self):
        """The page's operation taken, its receipt never sent (the Bridge restarted before ``after_ack``): the op ledger fails it as
        uncertain, and the record it left is cancelled, never carried out twice or from an uncertain operation (rule 6)."""
        self.ask()
        with mock.patch.object(manager, "move_home") as moved:
            self.as_new_bridge(self.a)
        moved.assert_not_called()
        found = self.record()
        self.assertEqual(found["state"], "cancelled")
        self.assertIn("Covey 重启了", found["error"])
        self.assertFalse(self.b.exists())

    def test_one_left_preparing_is_looked_at_again_by_the_next_bridge(self):
        sid = self.ask()["id"]
        flow.go(self.state, sid)
        records.move(self.state, sid, records.PREPARING)
        self.as_new_bridge(self.a)
        self.assertEqual(self.record()["state"], "restarting")
        self.assertEqual(self.manifest()["workdir"], str(self.b))

    def test_a_refusal_or_a_deploy_just_before_the_restart_sends_it_back_to_waiting(self):
        sid = self.ask()["id"]
        flow.go(self.state, sid)
        with mock.patch.object(manager, "move_home", side_effect=manager.Refused(["a 代答 batch is being sent (b2)"])):
            self.bridge.tick(self.ctx())
        self.assertEqual((self.record()["state"], self.record()["waiting"]), ("waiting", ["代答批次在发送"]))
        with mock.patch.object(manager, "move_home", side_effect=ValueError("a deploy is running (x): wait")):
            self.bridge.tick(self.ctx())
        self.assertEqual((self.record()["state"], self.record()["waiting"]), ("waiting", ["正在部署 Covey"]))
        self.bridge.tick(self.ctx())
        self.assertEqual(self.record()["state"], "restarting")

    def test_a_home_that_cannot_be_made_fails_and_changes_nothing(self):
        sid = self.ask()["id"]
        flow.go(self.state, sid)
        with mock.patch.object(homes, "seed_home", side_effect=PermissionError(13, "Permission denied")):
            self.bridge.tick(self.ctx())
        found = self.record()
        self.assertEqual((found["state"], found["told"]), ("failed", True))
        self.assertIn("准备新目录时出错", found["error"])
        self.assertEqual(self.manifest(), self.first)

    def test_cancel_while_queued_or_waiting_dismiss_once_ended_and_never_once_restarting(self):
        sid = self.ask()["id"]
        self.assertEqual(flow.cancelled(self.state, {"id": sid}), "已取消，主目录没换")
        flow.go(self.state, sid)  # Its follow-up after the cancel: nothing.
        self.assertEqual(self.record()["state"], "cancelled")
        self.assertEqual(flow.view(self.state)["state"], "cancelled")
        self.assertEqual(flow.cancelled(self.state, {"id": sid}), "已收起")
        self.assertIsNone(flow.view(self.state))
        second = self.ask()["id"]
        flow.go(self.state, second)
        self.bridge.tick(self.ctx())
        with self.assertRaisesRegex(ValueError, "取消不了"):
            flow.cancelled(self.state, {"id": second})
        with self.assertRaisesRegex(ValueError, "已经不在了"):
            flow.cancelled(self.state, {"id": "hs-gone"})

    def test_adopting_with_the_standard_part_keeps_a_snapshot_first_and_puts_the_marks_on_top(self):
        self.b.mkdir()
        (self.b / "AGENTS.md").write_text("# 团队的约定\n\n- 先给结论\n")
        (self.b / "CLAUDE.md").write_text("# 团队的约定\n\n- 先给结论\n")
        sid = flow.requested(self.state, self.a, {"path": str(self.b), "mode": "adopt", "add_rules": True})["id"]
        flow.go(self.state, sid)
        self.bridge.tick(self.ctx())
        text = (self.b / "AGENTS.md").read_text()
        self.assertTrue(text.startswith(homes.RULES_BEGIN))
        self.assertTrue(text.endswith("# 团队的约定\n\n- 先给结论\n"))
        self.assertTrue(text.startswith(homes.RULES + homes.OWN), "laid out as a new install's: the old text under 自己的约定")
        self.assertEqual(homes.rules_version(text), homes.RULES_VERSION)
        self.assertIsNotNone(homes.rules_span(text))
        self.assertEqual((self.b / "CLAUDE.md").read_text(), text, "CLAUDE.md was the same: it follows")
        found = self.record()
        snapshot = home_files.folder(self.state, "AGENTS.md") / found["rules_snapshot"]
        self.assertEqual(snapshot.read_text(), "# 团队的约定\n\n- 先给结论\n")
        self.assertEqual(homes.kind(self.b), "adopted", "taken over: no .covey-home")
        self.assertEqual(home_files.history(self.state)[0]["snapshot"], found["rules_snapshot"])
        self.assertEqual(flow.add_rules(self.state, self.b), "", "the marks are there: nothing again")

    def test_the_butler_its_tracks_and_the_leads_of_the_old_home_are_pinned_to_it(self):
        from covey.core import butler, butler_tracks, projects
        from covey.core.topics import topic_file
        main, track = butler.butler_topic_id("oc_dm"), butler_tracks.track_topic_id("oc_dm", 1)
        write_json(topic_file(self.state, main), {"topic_id": main, "main_thread": True, "workdir": str(self.a)})
        write_json(topic_file(self.state, track), {"topic_id": track, "track": 1, "workdir": str(self.a)})
        with mock.patch.object(projects, "records", return_value=[{"id": "p" * 8}]):
            lead = projects.lead_topic_id("oc_dm", "p" * 8)
            write_json(topic_file(self.state, lead), {"topic_id": lead, "project": "p", "workdir": str(self.root / "repo")})
            sid = self.ask()["id"]
            flow.go(self.state, sid)
            self.bridge.tick(self.ctx())
        self.assertEqual(self.record()["pinned"], 2)
        for topic in (main, track):
            data = read_json(topic_file(self.state, topic))
            self.assertEqual(data["pinned_home"], str(self.a))
            self.assertEqual(homes.of(SimpleNamespace(default_workdir=self.b, workdir=self.a), data), self.a)
        self.assertNotIn("pinned_home", read_json(topic_file(self.state, lead)), "a lead in another directory is not pinned")
        self.assertEqual(homes.pinned({"pinned_home": str(self.a), "workdir": str(self.b)}), "", "moved on since: not pinned")
        self.assertEqual(homes.pinned({"pinned_home": str(self.a), "workdir": str(self.a), "home_start": True}), "")

    def test_the_thread_runs_only_with_the_page_on_or_a_change_recorded(self):
        with mock.patch.dict(os.environ, {"COVEY_WEB_CONFIG": ""}):
            self.assertEqual(self.bridge.threads(), ())
            records.begin(self.state, {"state": records.CHECKED, "to": str(self.b)})
            self.assertEqual([name for name, _ in self.bridge.threads()], ["home-switch"])
            records.path(self.state).unlink()
        with mock.patch.dict(os.environ, {"COVEY_WEB_CONFIG": str(self.root / "web.json")}):
            self.assertEqual([name for name, _ in self.bridge.threads()], ["home-switch"])

    def test_the_view_shows_a_fresh_check_an_ended_change_a_week_and_hides_one_put_away(self):
        self.assertEqual(flow.checked(self.state, self.a, {"path": str(self.root / "me")}), "检查没通过：这是家目录：话题会在家目录里到处放东西，Harness 的配置也在这里。换一个它下面的子目录")
        self.assertEqual(flow.checked(self.state, self.a, {"path": str(self.b)}), "检查通过")
        shown = flow.view(self.state)
        self.assertEqual((shown["state"], shown["to"], shown["check"]["ok"]), ("checked", str(self.b), True))
        self.assertFalse(self.b.exists(), "only a probe in its parent, removed")
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".covey-probe")], [])
        self.assertIsNone(flow.view(self.state, now=time.time() + flow.CHECK_FRESH + 1))
        sid = self.ask()["id"]
        self.assertNotIn("check", flow.view(self.state))
        with self.assertRaisesRegex(ValueError, "正在换主目录"):
            flow.checked(self.state, self.a, {"path": str(self.b)})
        records.move(self.state, sid, records.CANCELLED)
        self.assertEqual(flow.view(self.state, now=time.time() + flow.SHOWN - 10)["state"], "cancelled")
        self.assertIsNone(flow.view(self.state, now=time.time() + flow.SHOWN + 10))

    def test_can_switch_only_for_a_managed_service_running_in_this_home_with_a_workdir_argument(self):
        self.assertTrue(flow.can_switch(self.state, self.a))
        self.assertFalse(flow.can_switch(self.state, self.b))
        with mock.patch.dict(os.environ, {"COVEY_MANAGED": ""}):
            self.assertFalse(flow.can_switch(self.state, self.a))
        manager.set_desired(self.services, self.state, "stopped")
        self.assertFalse(flow.can_switch(self.state, self.a))


class PageTest(unittest.TestCase):
    def test_the_three_changes_are_the_pages_and_wait_only_for_the_home_block(self):
        from covey.app.web import web_settings
        for what in ("home_check", "home_set", "home_switch_cancel"):
            self.assertIn(what, web_settings.CHANGES)
            self.assertEqual(web_settings.parts_of({"what": what}), frozenset({web_settings.HOME}), what)


if __name__ == "__main__":
    unittest.main()
