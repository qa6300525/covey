"""条件回看 (core/revisit_checks.py, app/panels/revisits.py, on by default): a revisit may name one command the Bridge
runs every few minutes with no model, and the topic is woken the moment it is met, or once its errors give up; the
minutes asked for are the latest it looks. Before it a topic waiting on a condition (a training's end, an access that
takes effect) was looked at by time only: late by up to the interval, and a whole model turn for each look that found
nothing (T1221). Only the owner's private chat's topics on this machine may have one."""
from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_revisits as base  # noqa: E402
from support import make_job  # noqa: E402
from covey.app.panels import revisits  # noqa: E402
from covey.app.turns.runs import Runs  # noqa: E402
from covey.core import revisit_checks as checks  # noqa: E402
from covey.core import revisits as records  # noqa: E402
from covey.core import turn_source  # noqa: E402
from covey.core.state import write_json  # noqa: E402

MINUTE = 60
PY = sys.executable


class Inline:
    """The checks' pool, run where they are handed over: a test sees what a run found at once."""

    def submit(self, fn, *args):
        fn(*args)

    def shutdown(self, **_):
        pass


class ParseTest(unittest.TestCase):
    def test_a_check_is_one_command_as_an_argument_list_never_a_shell(self):
        self.assertEqual(checks.parse({"run": ["test", "-e", "/x"]}),
                         {"run": ["test", "-e", "/x"], "every": checks.EVERY_DEFAULT, "when": checks.OK, "cwd": ""})
        self.assertEqual(checks.parse({"run": ["gh", "pr", "checks"], "every": 0.2, "when": "changed", "cwd": "/abs"}),
                         {"run": ["gh", "pr", "checks"], "every": checks.EVERY_MIN, "when": checks.CHANGED, "cwd": "/abs"})
        self.assertEqual(checks.parse({"run": ["true"], "every": 10 ** 6})["every"], checks.EVERY_MAX)
        self.assertIn("参数列表", checks.parse({"run": "test -e /x && echo ok"}))
        for shell in (["bash", "-c", "a; b"], ["/bin/sh", "-c", "x"], ["env", "bash", "-c", "x"], ["xargs", "rm"]):
            self.assertIn("shell", checks.parse({"run": shell}), shell)
        for bad in (None, "x", {}, {"run": []}, {"run": [1]}, {"run": ["a\0b"]}, {"run": ["x"] * 40},
                    {"run": ["true"], "every": True}, {"run": ["true"], "every": "5"}, {"run": ["true"], "when": "exit"},
                    {"run": ["true"], "cwd": "relative/dir"}, {"run": [" "]}):
            self.assertIsInstance(checks.parse(bad), str, bad)

    def test_it_is_read_from_the_checkpoint_by_default(self):
        checkpoint = {"revisit": {"minutes": 30, "look": "x", "check": {"run": ["true"]}}}
        self.assertTrue(checks.enabled())
        self.assertEqual(records.wanted(checkpoint)["check"]["run"], ["true"])
        self.assertIsInstance(records.wanted({"revisit": {"minutes": 30, "check": {"run": "true"}}})["check"], str)


class JudgeTest(unittest.TestCase):
    def check(self, patient=False, **over):
        return checks.armed({"run": ["x"], "every": 5, "when": checks.OK, "cwd": "", **over}, 100.0, patient=patient)

    def test_exit_0_is_met_1_not_yet_anything_else_an_error(self):
        check, found, _ = checks.judge(self.check(), {"code": 1, "out": b""}, 100.0)
        self.assertEqual((found, check["runs"], check["next_at"], check["errors"]), (checks.NOT_YET, 1, 400.0, 0))
        check, found, words = checks.judge(check, {"code": 0, "out": b"ready\n"}, 400.0)
        self.assertEqual((found, words, check["last"]["found"]), (checks.MET, "ready", checks.MET))
        check, found, words = checks.judge(self.check(), {"code": 2, "out": b"usage"}, 100.0)
        self.assertEqual((found, words), (checks.ERROR, "退出码 2：usage"))  # At its first run: at once.

    def test_errors_give_up_after_some_in_a_row_once_it_has_run_or_when_it_is_patient(self):
        for check in (checks.judge(self.check(), {"code": 1, "out": b""}, 100.0)[0], self.check(patient=True)):
            for n in range(1, checks.ERRORS_MAX):
                check, found, _ = checks.judge(check, {"code": None, "why": "超过 30 秒没跑完，已停"}, 100.0 + n)
                self.assertEqual((found, check["errors"]), (checks.NOT_YET, n))
            check, found, words = checks.judge(check, {"code": None, "why": "超过 30 秒没跑完，已停"}, 200.0)
            self.assertEqual((found, words), (checks.ERROR, "超过 30 秒没跑完，已停"))
        check = checks.judge(self.check(), {"code": 1, "out": b""}, 100.0)[0]
        check = checks.judge(check, {"code": None, "why": "x"}, 101.0)[0]
        self.assertEqual(checks.judge(check, {"code": 1, "out": b""}, 102.0)[0]["errors"], 0)  # A run in between resets them.

    def test_changed_takes_its_first_result_as_seen_and_any_exit_is_a_result(self):
        check, found, _ = checks.judge(self.check(when=checks.CHANGED), {"code": 3, "out": b"a"}, 100.0)
        self.assertEqual((found, bool(check["base"])), (checks.NOT_YET, True))  # What was there when it was set.
        check, found, _ = checks.judge(check, {"code": 3, "out": b"a"}, 200.0)
        self.assertEqual(found, checks.NOT_YET)
        check, found, _ = checks.judge(check, {"code": 0, "out": b"a"}, 300.0)
        self.assertEqual(found, checks.MET)
        first = checks.judge(self.check(when=checks.CHANGED), {"code": None, "why": "找不到命令：x"}, 100.0)
        self.assertEqual((first[1], first[0]["base"]), (checks.ERROR, None))  # An error is no baseline.


class RunTest(unittest.TestCase):
    def setUp(self):
        self.dir = base.state_dir(self)

    def test_exit_and_output_kept_to_its_cap(self):
        found = checks.run([PY, "-c", "import sys; print('x' * 10000); sys.exit(1)"], cwd=str(self.dir), env=dict(os.environ),
                           cap=100)
        self.assertEqual((found["code"], len(found["out"]), found["why"]), (1, 100, ""))

    def test_what_cannot_start_says_why(self):
        self.assertIn("找不到命令", checks.run(["covey-no-such-command-t1221"], cwd=str(self.dir), env=dict(os.environ))["why"])
        self.assertIn("目录不存在", checks.run(["true"], cwd=str(self.dir / "gone"), env=dict(os.environ))["why"])

    def test_one_past_its_time_is_stopped_with_what_it_started(self):
        script = ("import subprocess, sys, time\n"
                  "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                  "print(p.pid, flush=True)\n"
                  "time.sleep(60)\n")
        started = []
        found = checks.run([PY, "-c", script], cwd=str(self.dir), env=dict(os.environ), timeout=2, started=started.append)
        self.assertEqual((found["code"], found["why"]), (None, "超过 2 秒没跑完，已停"))
        child = int(found["out"].split()[0])
        self.assertIsNotNone(started[0].poll())
        for _ in range(40):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            self.fail("the command's own child outlived it")


class CheckCase(base.RevisitCase):
    """RevisitCase with 条件回看 on, its chat the owner's private chat, and checks run inline."""

    def setUp(self):
        super().setUp()
        self.owner_chat("chat")
        self.app.revisits.executor = Inline()

    def owner_chat(self, chat):
        write_json(self.state / "owner-chat.json", {"owner": "owner", "chat_id": chat})
        os.utime(self.state / "owner-chat.json", ns=(time.time_ns(), time.time_ns() + 1))

    def queue(self):
        return self.app.runtime.jobs.queue


class FlowTest(CheckCase):
    def test_a_check_met_wakes_the_topic_at_once_with_what_it_found(self):
        self.end(self.first, revisit={"minutes": 60, "look": "等产物",
                                      "check": {"run": [PY, "-c", "print('done 42')"], "every": 2}})
        saved = self.record()
        self.assertEqual((saved["check"]["every"], saved["check"]["runs"], saved.get("note")), (2, 0, None))
        self.tick()  # Its first run is at once.
        turn = self.queue().get_nowait()
        self.assertEqual(turn_source.kind(turn), turn_source.BRIDGE_WAKE)
        self.assertIn("你约的条件满足了", turn.user_text)
        self.assertIn("done 42", turn.user_text)
        self.assertEqual((self.record()["hit"]["why"], self.record()["state"]), (checks.MET, records.FIRED))
        self.assertIn("revisit check met", "\n".join(self.logs))
        self.end(turn)  # It reported and asked for no more: the watch ends.
        self.assertEqual(self.record(), {})

    def test_not_met_it_runs_at_its_interval_and_the_minutes_are_the_latest_look(self):
        self.end(self.first, revisit={"minutes": 10, "look": "等权限", "check": {"run": ["false"]}})
        self.tick()
        self.assertEqual(self.record()["check"]["runs"], 1)
        self.tick(after=2 * MINUTE)
        self.assertEqual(self.record()["check"]["runs"], 1)  # Every 5 minutes.
        self.tick(after=6 * MINUTE)
        self.assertEqual(self.record()["check"]["runs"], 2)
        self.assertTrue(self.queue().empty())
        self.tick(after=11 * MINUTE)
        turn = self.queue().get_nowait()
        self.assertIn("还没满足（查了 3 次", turn.user_text)
        self.assertNotIn("条件满足了", turn.user_text)

    def test_a_command_that_cannot_run_wakes_it_at_once_and_one_set_again_waits_for_errors_in_a_row(self):
        broken = {"run": ["covey-no-such-command-t1221"]}
        self.end(self.first, revisit={"minutes": 60, "check": broken})
        self.tick()
        turn = self.queue().get_nowait()
        self.assertEqual(turn_source.kind(turn), turn_source.BRIDGE_WAKE)
        self.assertIn("条件检查出错", turn.user_text)
        self.assertIn("找不到命令", turn.user_text)
        self.end(turn, revisit={"minutes": 60, "check": broken})  # Set again as it was.
        self.assertTrue(self.record()["check"]["patient"])
        self.tick()
        self.tick(after=6 * MINUTE)
        self.assertTrue(self.queue().empty())
        self.assertEqual(self.record()["check"]["errors"], 2)
        self.tick(after=12 * MINUTE)
        self.assertIn("条件检查出错", self.queue().get_nowait().user_text)

    def test_a_topic_outside_the_owners_private_chat_is_looked_at_by_time_and_told_why(self):
        self.owner_chat("oc_other")  # A group's topic, say: its members' turns run as the owner's.
        self.end(self.first, revisit={"minutes": 5, "check": {"run": ["true"]}})
        saved = self.record()
        self.assertEqual((saved.get("check"), saved["note"]), (None, "只有用户私聊里的话题能设"))
        self.tick()
        self.assertTrue(self.queue().empty())
        self.tick(after=6 * MINUTE)
        self.assertIn("check 没有生效（只有用户私聊里的话题能设）", self.queue().get_nowait().user_text)

    def test_a_topic_that_moves_off_the_owners_chat_loses_its_check_but_a_file_not_read_this_moment_does_not(self):
        self.end(self.first, revisit={"minutes": 60, "check": {"run": ["false"]}})
        (self.state / "owner-chat.json").unlink()
        self.tick()
        self.assertEqual((self.record()["check"]["runs"], self.record().get("note")), (0, None))
        self.owner_chat("oc_other")
        self.tick()
        self.assertEqual((self.record().get("check"), self.record()["note"]), (None, "只有用户私聊里的话题能设"))
        self.assertIn("revisit check refused", "\n".join(self.logs))

    def test_a_check_that_is_no_command_is_not_taken(self):
        self.end(self.first, revisit={"minutes": 5, "check": {"run": ["bash", "-c", "test -e /x && echo ok"]}})
        self.assertIn("shell", self.record()["note"])
        self.assertNotIn("check", self.record())

    def test_off_a_check_is_not_read(self):
        with mock.patch.object(checks, "enabled", return_value=False):
            self.end(self.first, revisit={"minutes": 5, "look": "x", "check": {"run": ["true"]}})
            self.tick()
        saved = self.record()
        self.assertEqual(set(saved) - {"schema_version"}, set(records.armed("t", "c", {"minutes": 5, "look": ""}, by="k", round_=1)))
        self.assertTrue(self.queue().empty())

    def test_met_while_the_owner_is_in_the_topic_it_waits_for_him_and_is_not_dropped(self):
        self.end(self.first, revisit={"minutes": 60, "look": "等训练", "check": {"run": ["true"]}})
        self.receive("next", "顺便问一句", root="src")  # The owner's own turn, still open.
        self.tick()
        self.assertEqual((self.record()["hit"]["why"], self.record()["state"]), (checks.MET, records.PENDING))
        owner_turn = self.queue().get_nowait()
        self.end(owner_turn)  # Done, asked for nothing: what the check found may be news to it.
        self.assertTrue(self.record()["owner_at"])
        self.tick()
        turn = self.queue().get_nowait()
        self.assertEqual(turn_source.kind(turn), turn_source.BRIDGE_WAKE)
        self.assertIn("你约的条件满足了", turn.user_text)
        self.assertIn("亲自推进过一轮", turn.user_text)

    def test_the_board_and_the_page_say_what_runs_and_what_became_of_it(self):
        self.end(self.first, revisit={"minutes": 60, "look": "等权限", "check": {"run": ["false"], "every": 10}})
        row = revisits.board_rows(self.state, "chat", lambda at: "20:30")[0]
        self.assertEqual(row["look"], "等权限（条件满足就提前：每 10 分钟跑 false）")
        records.change(self.state, self.topic, lambda data: {**data, "hit": {"at": 1.0, "why": checks.MET, "said": ""}})
        self.assertEqual(records.shown_look(self.record()), "等权限（条件已满足）")
        from covey.app.web.web_collect import later_and_drafts
        self.assertEqual(later_and_drafts(self.state, self.topic)["revisit"]["what"], "等权限（条件已满足）")

    def test_the_rule_is_only_where_a_check_would_be_taken(self):
        job = make_job(topic_id=self.topic, chat_id="chat")
        self.assertIn(revisits.CHECK_RULE, Runs._revisit_note(self.ctx, job))
        self.owner_chat("oc_other")
        note = Runs._revisit_note(self.ctx, job)
        self.assertIn(revisits.REVISIT_RULE, note)
        self.assertNotIn(revisits.CHECK_RULE, note)
        self.owner_chat("chat")
        with mock.patch.object(checks, "enabled", return_value=False):
            self.assertNotIn(revisits.CHECK_RULE, Runs._revisit_note(self.ctx, job))

    def test_the_bridges_stop_ends_a_running_check_and_starts_no_more(self):
        process = __import__("subprocess").Popen([PY, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        self.app.revisits.in_flight[("t", 1.0)] = process
        self.app.revisits.close()
        self.assertIsNotNone(process.wait(timeout=5))
        self.end(self.first, revisit={"minutes": 60, "check": {"run": ["true"]}})
        self.tick()
        self.assertEqual(self.record()["check"]["runs"], 0)


if __name__ == "__main__":
    unittest.main()
