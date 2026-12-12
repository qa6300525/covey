"""The background moves no business time (T1155, T1205): a job record's ``updated_at`` is what the web page's 30-day window and
its order, the 看板's 3-day read and 手上的事 take for the job's last move, a project record's for the project's (the page's
「HH:MM 停住」, 等用户的账, the digests). The daily maintenance, the start's migrations and repairs, the Bridge's card bookkeeping
and the closers of what nobody acts on write records without stamping it (core/jobs.py housekeep_job_record, core/projects.py
update's ``stamp``): compressing a month-old checkpoint once stamped 923 jobs and put 84 old topics back on the page; every
restart stamped the jobs whose question card never showed; the project card's 用时, redrawn each minute, stamped every project
on with the minute.

Each pass runs with "now" a sentinel (core/jobs.py utc_now_iso, core/projects.py time): a writer that stamps, one added later too,
leaves it in a record."""
from __future__ import annotations

import ast
import json
import os
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import state_dir

from covey.app.questions.questions import recover_question_delivery
from covey.core import projects
from covey.core.card_sequence import job_card, reserve
from covey.core.jobs import job_file, read_job_record
from covey.core.maintenance import maintain
from covey.core.migrate import migrate
from covey.core.state import write_json, write_private_text

DAY, NOW = 86400.0, time.time()
SENTINEL_ISO, SENTINEL = "2099-01-01T00:00:00Z", 4070908800.0
COVEY = Path(__file__).resolve().parents[1] / "covey"


def iso(at):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


class Case(unittest.TestCase):
    def setUp(self):
        self.state = (state_dir(self) / "state").resolve()
        (self.state / "jobs").mkdir(parents=True)
        self.keys = []

    def job(self, key, number, *, topic, age, status="done", **fields):
        """A job record as an older run left it (written here: upsert_job_record would stamp it now)."""
        record = {"key": key, "job_id": number, "topic_id": topic, "chat_id": "chat", "status": status, "revision": 3,
                  "schema_version": 1, "updated_at": iso(NOW - age * DAY), "created_at": iso(NOW - age * DAY - 60), **fields}
        write_private_text(job_file(self.state, key), json.dumps(record, ensure_ascii=False))
        self.keys.append(key)
        return record

    def old(self, relative, text, age):
        path = self.state / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (NOW - age * DAY,) * 2)
        return path

    def project(self, pid, *, state=projects.ACTIVE, age=20, **fields):
        record = {**projects.new_record(chat_id="chat", name=pid, goal="g", project_id=pid, now=NOW - age * DAY),
                  "state": state, "updated_at": NOW - age * DAY, **fields}
        write_json(projects.record_path(self.state, pid), record, ensure_ascii=False, indent=2)
        return record

    def times(self):
        return ({key: (read_job_record(job_file(self.state, key)) or {}).get("updated_at") for key in self.keys},
                {record["id"]: record.get("updated_at") for record in projects.records(self.state)})

    def stamped(self):
        """The records holding the sentinel "now": a write that stamped one."""
        found = []
        for path in [*self.state.rglob("jobs/**/*.json"), *self.state.glob("projects/*.json")]:
            text = path.read_text()
            if SENTINEL_ISO in text or str(int(SENTINEL)) in text:
                found.append(str(path.relative_to(self.state)))
        return found

    def sentinel(self):
        stack = ExitStack()
        stack.enter_context(mock.patch("covey.core.jobs.utc_now_iso", return_value=SENTINEL_ISO))
        stack.enter_context(mock.patch.object(projects, "time", SimpleNamespace(time=lambda: SENTINEL)))
        stack.enter_context(mock.patch.dict(os.environ, {projects.ENV: "1"}))
        return stack


class WholePassTest(Case):
    """Everything the Bridge's start and the daily maintenance write (app/unified.py: migrate, then recover_question_delivery;
    core/maintenance.py maintain, every rule of core/maintenance_rules.py RULES), over records of every shape they act on."""

    def records(self, *, repairs):
        cp = self.old("checkpoints/old-done.json", '{"phase":"done"}', 40)
        self.job("old-done", 1, topic="t-old", age=40, checkpoint_path=str(cp), history_snapshot=["x"],
                 card_id="cid", card_sequence=int(NOW - 40 * DAY) + 1000, timings={"execution_finished": NOW - 40 * DAY})
        self.old("traces/old-done.jsonl", '{"v":1,"full":true,"set":[]}\n', 40)
        self.old("topics/t-old/history.jsonl", '{"role":"user","content":"a"}\n' * 50, 40)
        self.job("no-timings", 2, topic="t-bare", age=20, status="failed")
        self.job("recent", 3, topic="t-new", age=1, status="done", history_snapshot=["y"])
        self.project("aaaaaaaaaaaa", card={"card_id": "c", "message_id": "om_p", "sequence": 5}, threads=["t-new"])
        self.project("bbbbbbbbbbbb", state=projects.DONE, age=60)
        if repairs:  # What a restart repairs once (app/questions/questions.py recover_question_delivery).
            self.job("asked", 4, topic="t-ask", age=10, status="waiting_user", execution_status="waiting_user")
            write_json(self.state / "questions" / "q.json", {
                "token": "q", "job_key": "asked", "topic_id": "t-ask", "chat_id": "chat", "status": "cancelled",
                "body_delivery_required": True, "display_pending": True})
            self.job("deferred", 5, topic="t-def", age=12, status="failed", checkpoint_question_deferred=True,
                     checkpoint_question_registration_pending=True)

    def background(self):
        with self.sentinel():
            migrate(self.state, log=lambda line: None)
            recover_question_delivery(SimpleNamespace(state_dir=self.state), [], lambda line: None)
            return maintain(self.state, apply=True, idle=lambda: True)

    def test_a_whole_background_pass_moves_no_business_time(self):
        self.records(repairs=False)
        before = self.times()
        plan = self.background()
        self.assertTrue(plan["compress_checkpoints"] and plan["slim_records"] and plan["archive"], plan)  # It did act on them.
        self.assertTrue(str((read_job_record(job_file(self.state, "old-done")) or {}).get("checkpoint_path")).endswith(".gz"))
        self.assertEqual(self.stamped(), [])
        jobs, kept = self.times()
        self.assertEqual(({key: jobs[key] for key in jobs if jobs[key] is not None}, kept),
                         ({key: before[0][key] for key in jobs if jobs[key] is not None},
                          {pid: before[1][pid] for pid in kept}))

    def test_a_second_start_writes_no_record_again(self):
        """The start's repair of a job whose question card never showed is made once: at each start it wrote the same record
        again and stamped it, so every deploy put the topic back on the page and kept it from the stale close and the archive."""
        self.records(repairs=True)
        self.background()
        self.assertEqual(read_job_record(job_file(self.state, "deferred"))["status"], "failed")  # The repair itself.
        first = {path: path.read_bytes() for path in self.state.rglob("jobs/**/*.json")}
        self.background()
        self.assertEqual({path: path.read_bytes() for path in self.state.rglob("jobs/**/*.json")}, first)


class BookkeepingTest(Case):
    def test_raising_a_task_cards_sequence_is_no_move_of_the_job(self):
        """A page turned on a month-old task card (app/artifacts.py), the stale close's line on it: the card's sequence is saved."""
        self.job("old", 1, topic="t", age=40, card_id="cid", card_sequence=int(NOW - 40 * DAY) + 1000)
        with self.sentinel():
            reserve(job_card(self.state, "old", "cid"))
        record = read_job_record(job_file(self.state, "old"))
        self.assertEqual((record["updated_at"], record["revision"]), (iso(NOW - 40 * DAY), 4))
        self.assertGreater(record["card_sequence"], int(NOW - 40 * DAY) + 1000)

    def test_the_project_cards_bookkeeping_is_no_move_of_the_project_and_a_change_of_it_is(self):
        pid = "cccccccccccc"
        self.project(pid, card={"card_id": "c", "message_id": "om_p", "sequence": 5})
        from covey.app.project import project_cards

        with self.sentinel():
            projects.update_card(self.state, pid, sequence=6, digest="d1", wrote_at=NOW)
            projects.update(self.state, pid, lambda record: record.update(pause_ask={"card": {}}), stamp=False)
            project_cards.update_ask(self.state, pid, sequence=2)
            self.assertEqual(self.stamped(), [])
            projects.update(self.state, pid, lambda record: record.update(name="改名"))  # A move of the project.
        self.assertEqual(projects.read_record(self.state, pid)["updated_at"], SENTINEL)

    def test_the_stale_close_is_no_move_of_the_job(self):
        """A week-old wait closed by the daily maintenance (app/stale.py): stale_closed_at says when; the topic is not put first."""
        from covey.app.stale import close_stale_records

        self.job("waits", 1, topic="t-wait", age=8, status="waiting_user", execution_status="waiting_user")
        self.job("launch", 2, topic="t-launch", age=8, status="waiting_workspace")
        gateway = SimpleNamespace(runtime=SimpleNamespace(jobs=SimpleNamespace(has_key=lambda key: False), log=lambda line: None),
                                  apps={}, topics=SimpleNamespace(messenger=None))
        with self.sentinel():
            closed = close_stale_records(gateway, SimpleNamespace(state_dir=self.state),
                                         {"stale_questions": [], "stale_jobs": ["waits", "launch"]})
        self.assertEqual(len(closed), 2, closed)
        for key, age in (("waits", 8), ("launch", 8)):
            record = read_job_record(job_file(self.state, key))
            self.assertEqual((record["status"], record["updated_at"]), ("cancelled", iso(NOW - age * DAY)), key)
            self.assertTrue(record["stale_closed_at"])


# The modules that run only as the background (maintenance, the start's migration, the stale close, the card sequence) and
# the stamping writers they must not call: a write there goes through housekeep_job_record, or projects.update with stamp
# False. One that must stamp is listed with why.
BACKGROUND = ("core/maintenance.py", "core/maintenance_rules.py", "core/job_archive.py", "core/migrate.py",
              "core/card_sequence.py", "core/stale.py", "app/stale.py", "app/project/project_cards.py")
STAMPING = {"upsert_job_record", "update_job_record_if", "transition_job_record", "record_bridge_job_state"}
ALLOWED = {}


class BackgroundWritesTest(unittest.TestCase):
    def test_the_background_calls_no_writer_that_stamps(self):
        found = []
        for name in BACKGROUND:
            tree = ast.parse((COVEY / name).read_text())
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                called = getattr(node.func, "id", getattr(node.func, "attr", ""))
                if called in STAMPING:
                    found.append(f"{name}:{node.lineno} {called}")
                owner = getattr(getattr(node.func, "value", None), "id", "")
                if (called == "update" and owner == "projects"
                        and not any(k.arg == "stamp" and getattr(k.value, "value", True) is False for k in node.keywords)):
                    found.append(f"{name}:{node.lineno} projects.update")
        self.assertEqual([line for line in found if line.split(" ")[0] not in ALLOWED], [])


if __name__ == "__main__":
    unittest.main()
