"""A project's end puts away what its lead asked the owner and he never answered (T1043: the 等你 of a done project kept two
cards for days): ``end`` and ``put_away`` (app/project/project_end.py) for project_finish, the 对账's ``sweep`` for an ended
project that still has some, project_ask refused once the project is over, the lead's project_ask_close for a card the
owner settled elsewhere (no answer and no approval), the state pack listing the lead's cards, and every write of done or
cancelled going through ``end``. The downgrade's is in test_project_upgrade.py, the merge's in test_project_tidy_mix.py."""
from __future__ import annotations

import ast
import dataclasses
import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from support.records import write_job, write_topic
from test_project_ask import deploy_question, question_record
from test_project_lead import CHAT, LEAD, PID, ToolsCase

from covey.app.project import project_end, project_lead
from covey.cards import question_cards
from covey.core import board_read, checkpoint, projects
from covey.core.jobs import checkpoint_file, find_job_record
from covey.core.state import write_json
from covey.core.topics import topic_file


class LeadAsksCase(ToolsCase):
    def put_ask(self, token, *, topic=LEAD, job_id=10, questions=None, status="pending"):
        """A card the lead asked in an earlier turn, shown and waiting, and that turn waiting for its answer."""
        key = f"lead-ask-{token}"
        cp = self.state / "checkpoints" / f"{key}.json"
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps({"phase": "等用户", "requires_user": True, "origin": "project_ask"}, ensure_ascii=False))
        write_job(self.state, key, topic_id=topic, chat_id=CHAT, job_id=job_id, status="waiting_user", message_id=key,
                  backend="claude", harness_id="claude", checkpoint_path=str(cp), execution_status="waiting_user",
                  delivery_ok=True)
        record = question_record(token, topic=topic, questions=questions or [deploy_question()], status=status, job_id=job_id,
                                 job_key=key, request_id=f"checkpoint-{key}", question_message_id=f"om_{token[:6]}",
                                 card_id=f"card_{token[:6]}", harness_id="claude")
        path = self.state / "questions" / f"{token}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False))
        return key, cp

    def question(self, token):
        return json.loads((self.state / "questions" / f"{token}.json").read_text())

    def waits(self):
        return [wait.record["token"] for wait in board_read.waits(self.state, CHAT, time.time()).all]

    def painted(self):
        claude = self.app.topics.apps["claude"]
        claude.questions.paint_question_state = mock.Mock()
        return claude.questions.paint_question_state


class FinishTest(LeadAsksCase):
    def test_finish_puts_away_the_leads_cards_their_waiting_turns_and_this_turns_ask(self):
        token = "a" * 16
        key, cp = self.put_ask(token)
        paint = self.painted()
        self.assertEqual(self.waits(), [token])
        self.assertTrue(self.tool("project_ask", questions=[{"id": "q1", "question": "要继续吗？", "kind": "other"}])["ok"])
        answer = self.tool("project_finish", summary="专项目标都交付了")
        self.assertTrue(answer["ok"], answer)
        self.assertIn("还没答的 1 张问题卡已收起", answer["text"])
        saved = self.question(token)
        self.assertEqual((saved["status"], saved["cancel_reason"]), ("cancelled", "project_done"))
        self.assertIn("专项已做完，问题自动收起", question_cards.settled_title(saved))
        self.assertEqual(find_job_record(self.state, key)["status"], "continued")
        self.assertFalse(checkpoint.read_checkpoint(cp).get("requires_user"))
        mine = checkpoint.read_checkpoint(checkpoint_file(self.state, "lead-job"))
        self.assertFalse(mine.get("requires_user"))  # This turn's ask makes no card after the end.
        self.assertNotIn("questions", mine)
        self.assertEqual(self.waits(), [])
        self.assertEqual(paint.call_count, 1)
        self.assertEqual(self.reload()["state"], projects.DONE)

    def test_an_ended_projects_lead_cannot_ask(self):
        self.tool("project_finish", summary="做完了")
        self.assertIn("不能问用户", self.refused("project_ask", questions=[{"id": "q", "question": "还要吗？", "kind": "other"}]))

    def test_end_refuses_a_state_that_is_no_end_and_leaves_a_project_on_alone(self):
        with self.assertRaises(ValueError):
            project_end.end(self.state, self.record["id"], projects.PAUSED, "x")
        token = "b" * 16
        self.put_ask(token)
        self.assertEqual(project_end.put_away(self.state, self.reload()), [])
        self.assertEqual(self.question(token)["status"], "pending")


class SweepTest(LeadAsksCase):
    def ended(self, pid, state, reason):
        lead = projects.lead_topic_id(CHAT, pid)
        projects.create(self.state, {**projects.new_record(chat_id=CHAT, name=pid, goal="g", project_id=pid),
                                     "state": state, "state_reason": reason})
        write_topic(self.state, topic_id=lead, chat_id=CHAT, harness_id="claude", project=projects.project_field(pid, projects.LEAD))
        return lead

    def test_the_sweep_puts_away_only_an_ended_projects_cards_and_nothing_with_projects_off(self):
        done = self.ended("111111111111", projects.DONE, "做完")
        cancelled = self.ended("222222222222", projects.CANCELLED, projects.DOWNGRADED)
        merged = self.ended("333333333333", projects.CANCELLED, projects.MERGED)
        tokens = {"on": "5" * 16, "done": "6" * 16, "cancelled": "7" * 16, "merged": "8" * 16}
        keys = {"on": self.put_ask(tokens["on"], job_id=21)[0], "done": self.put_ask(tokens["done"], topic=done, job_id=22)[0],
                "cancelled": self.put_ask(tokens["cancelled"], topic=cancelled, job_id=23)[0],
                "merged": self.put_ask(tokens["merged"], topic=merged, job_id=24, status="set_aside")[0]}
        paint = self.painted()
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            self.assertEqual(project_end.sweep(self.state, self.app.topics), [])
        self.assertEqual(self.question(tokens["done"])["status"], "pending")
        retired = project_end.sweep(self.state, self.app.topics)
        self.assertEqual(sorted(row["token"] for row in retired), sorted([tokens["done"], tokens["cancelled"], tokens["merged"]]))
        for name, reason in (("done", "project_done"), ("cancelled", "project_cancelled"), ("merged", "project_merged")):
            saved = self.question(tokens[name])
            self.assertEqual((saved["status"], saved["cancel_reason"]), ("cancelled", reason), name)
            self.assertEqual(find_job_record(self.state, keys[name])["status"], "continued", name)
        self.assertEqual(self.question(tokens["on"])["status"], "pending")
        self.assertEqual(find_job_record(self.state, keys["on"])["status"], "waiting_user")
        self.assertEqual(self.waits(), [tokens["on"]])
        self.assertEqual(paint.call_count, 3)
        self.assertEqual(project_end.sweep(self.state, self.app.topics), [])  # Once.

    def test_the_ledgers_reconcile_sweeps_before_it_counts(self):
        from covey.app.panels import owner_ledger

        done = self.ended("444444444444", projects.DONE, "做完")
        token = "9" * 16
        self.put_ask(token, topic=done)
        self.painted()
        runtime = mock.Mock()
        runtime.access.owner_chat.return_value = ""
        runtime.access.owner_space.return_value = ""
        runtime.access.notify_chat.return_value = ""
        runtime.access.agent_groups = ()
        owner_ledger.Reconcile(runtime, self.env).tick(self.ctx)
        self.assertEqual(self.question(token)["cancel_reason"], "project_done")



class LateAskTest(LeadAsksCase):
    """What the lead's turn asked with project_ask before its project ended, when that turn was still running at the end:
    整理专项's merge ends the project merged away without stopping its lead, and a downgrade stops the lead's turns only after
    the end. ``put_away`` cannot see that ask (it is in the turn's checkpoint, made into a card at the turn's end), so the
    card came after the end and stood in 等你 until the 对账 (app/turns/runs.py, project_end.ended_lead)."""

    def ask_in_turn(self):
        self.assertTrue(self.tool("project_ask", questions=[{"id": "q1", "question": "范围要扩吗？", "kind": "other"}])["ok"])
        return checkpoint_file(self.state, "lead-job")

    def turn_ends(self):
        """The lead's turn ``lead-job`` ending done (app/turns/runs.py ``_leave_checkpoint_question``): whether it asked."""
        claude = self.app.topics.apps["claude"]
        ctx = dataclasses.replace(claude.harness.context, topic_id=LEAD,
                                  history_path=topic_file(self.state, LEAD).parent / "history.jsonl")
        job = mock.Mock(checkpoint_path=str(checkpoint_file(self.state, "lead-job")), job_id=1, message_id="lead-job",
                        topic_id=LEAD, chat_id=CHAT)
        with mock.patch.object(claude.runs.questions, "defer_checkpoint_question") as defer:
            claude.runs._leave_checkpoint_question(ctx, job, mock.Mock(outcome=None, is_error=False, text="好"))
        return defer.called

    def test_a_turn_ending_after_a_merge_or_a_downgrade_asks_nothing(self):
        for reason in (projects.MERGED, projects.DOWNGRADED):
            with self.subTest(reason=reason):
                write_json(projects.record_path(self.state, PID), {**self.reload(), "state": projects.ACTIVE, "state_reason": ""})
                cp = self.ask_in_turn()
                # As tidy_apply.py's merge and project_clicks.downgrade end it, the lead's turn still running.
                project_end.end(self.state, PID, projects.CANCELLED, reason, topics=self.app.topics)
                self.assertTrue(checkpoint.read_checkpoint(cp).get("requires_user"))  # put_away could not see it.
                self.assertFalse(self.turn_ends())
                self.assertFalse(checkpoint.read_checkpoint(cp).get("requires_user"))
                self.assertEqual(self.waits(), [])

    def test_a_turn_of_a_project_still_on_asks_as_ever(self):
        cp = self.ask_in_turn()
        self.assertTrue(self.turn_ends())
        self.assertTrue(checkpoint.read_checkpoint(cp).get("requires_user"))

    def test_ended_lead_names_only_an_ended_projects_lead(self):
        self.assertEqual(project_end.ended_lead(self.state, LEAD), "")
        self.assertEqual(project_end.ended_lead(self.state, "not-a-topic"), "")
        project_end.end(self.state, PID, projects.DONE, "做完")
        self.assertEqual(project_end.ended_lead(self.state, LEAD), project_end.DONE)


class FrozenTopicTest(LeadAsksCase):
    """A topic frozen at a start (core/migrate.py retire_topics: its Harness or its provider was removed) kept what it asked:
    the freeze writes only topic.json, and from then on a click, the web page and the butler all refuse the topic, so the
    owner could neither answer nor close the card until the daily close of a week-old one. The 对账 puts it away
    (app/binding.py put_away_frozen), keeping the waiting turn's updated_at."""

    def frozen(self):
        topic = "frozen-topic"
        # 豆包 was a Harness until 2026-11-03 (core/roster.py RETIRED): the start's retired-topics step freezes its topics.
        write_topic(self.state, topic_id=topic, chat_id=CHAT, harness_id="doubao", root_id="om_frozen_root")
        key, cp = self.put_ask("f" * 16, topic=topic, job_id=31)
        path = self.state / "jobs" / f"{key}.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "updated_at": "2026-10-01T00:00:00Z"}))
        return topic, key

    def reconcile(self):
        from covey.app.panels import owner_ledger

        runtime = mock.Mock()
        runtime.access.owner_chat.return_value = ""
        runtime.access.owner_space.return_value = ""
        runtime.access.notify_chat.return_value = ""
        runtime.access.agent_groups = ()
        owner_ledger.Reconcile(runtime, self.env).tick(self.ctx)

    def test_the_reconcile_puts_away_a_frozen_topics_questions_and_keeps_the_turns_time(self):
        from covey.core import migrate

        topic, key = self.frozen()
        self.reconcile()
        self.assertEqual(self.question("f" * 16)["status"], "pending")  # Not frozen yet: it waits as any.
        self.assertEqual(migrate.retire_topics(self.state), (1, []))  # The step the start runs.
        self.assertEqual(self.waits(), ["f" * 16])  # Frozen, and still in 等你: nothing else closes it now.
        self.reconcile()
        saved = self.question("f" * 16)
        self.assertEqual((saved["status"], saved["cancel_reason"]), ("cancelled", "retired"))
        self.assertIn("话题已停用，问题自动收起", question_cards.settled_title(saved))
        job = find_job_record(self.state, key)
        self.assertEqual((job["status"], job["updated_at"]), ("cancelled", "2026-10-01T00:00:00Z"))
        self.assertEqual(self.waits(), [])
        from covey.app import binding
        self.assertEqual(binding.put_away_frozen(self.state), [])  # Once.

class CloseAskTest(LeadAsksCase):
    def test_the_state_pack_lists_the_leads_cards_and_close_takes_one_away_without_an_approval(self):
        token = "c" * 16
        four = [deploy_question("dep"), {"id": "q2", "header": "目标目录树", "question": "目录树按方案 A 吗？", "kind": "other"},
                {"id": "q3", "header": "版本边界", "question": "锁在 v2.0 吗？", "kind": "other"},
                {"id": "q4", "header": "分工", "question": "按三步推进吗？", "kind": "other"}]
        key, _ = self.put_ask(token, questions=four)
        paint = self.painted()
        for full in (True, False):
            pack = project_lead.state_pack(self.state, self.reload(), "lead-job", full=full)
            self.assertIn(f"token={token}", pack)
            self.assertIn("目标目录树", pack)
        refused = self.refused("project_ask", questions=[{"id": "q5", "question": "新问题？", "kind": "other"}])
        self.assertIn("project_ask_close", refused)  # Four still waiting: the way out is named.
        closed = self.tool("project_ask_close", reason="用户已在私聊定了目录树")
        self.assertTrue(closed["ok"], closed)
        saved = self.question(token)
        self.assertEqual((saved["status"], saved["cancel_reason"], saved["cancel_note"]),
                         ("cancelled", "lead_closed", "用户已在私聊定了目录树"))
        self.assertIn("负责人收起了这组问题：用户已在私聊定了目录树", question_cards.settled_title(saved))
        self.assertNotIn("answers", saved)
        self.assertEqual(find_job_record(self.state, key)["status"], "continued")
        self.assertEqual(self.waits(), [])
        self.assertEqual(self.reload().get("approvals") or [], [])
        self.assertIn("close_ask", [what for row in self.reload()["acted"] for what in row["whats"]])
        self.assertEqual(paint.call_count, 1)
        self.assertNotIn(f"token={token}", project_lead.state_pack(self.state, self.reload(), "lead-job", full=False))
        self.assertTrue(self.tool("project_ask", questions=[{"id": "q5", "question": "新问题？", "kind": "other"}])["ok"])

    def test_two_cards_need_a_token_and_another_topics_or_an_answered_card_is_not_the_leads_to_close(self):
        one, two, other, answered = "1" * 16, "2" * 16, "3" * 16, "4" * 16
        k1, _ = self.put_ask(one, job_id=11)
        k2, _ = self.put_ask(two, job_id=12)
        self.put_ask(other, topic="e" * 64, job_id=13)
        self.put_ask(answered, job_id=14, status="answered")
        self.painted()
        self.assertIn("写 token", self.refused("project_ask_close", reason="过时了"))
        self.assertIn("没有", self.refused("project_ask_close", token=other, reason="越权"))
        self.assertIn("没有", self.refused("project_ask_close", token=answered, reason="答过了"))
        self.assertTrue(self.tool("project_ask_close", token=f"ask:{one}", reason="第一张定了")["ok"])
        self.assertEqual((self.question(one)["status"], find_job_record(self.state, k1)["status"]), ("cancelled", "continued"))
        self.assertEqual((self.question(two)["status"], find_job_record(self.state, k2)["status"]), ("pending", "waiting_user"))
        self.assertEqual(self.question(other)["status"], "pending")
        self.assertTrue(self.tool("project_ask_close", reason="第二张也过时了")["ok"])
        self.assertEqual(self.tool("project_ask_close", reason="再收一次")["data"]["closed"], 0)

    def test_an_ended_project_has_none_to_close(self):
        self.tool("project_finish", summary="做完了")
        self.assertIn("自动收起", self.refused("project_ask_close", reason="x"))


COVEY = Path(__file__).resolve().parents[1] / "covey"
ENDING = {"DONE", "CANCELLED"}


def ending_writes(tree) -> list:
    """Lines of ``tree`` that write a project's state done or cancelled themselves: ``projects.set_state(…, DONE|CANCELLED …)``,
    ``x["state"] = …DONE|CANCELLED`` (a tuple assignment too) or ``….update(state=…DONE|CANCELLED)``."""
    def ending(node):
        return isinstance(node, ast.Attribute) and node.attr in ENDING and isinstance(node.value, ast.Name) \
            and node.value.id == "projects"
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "set_state" and any(ending(arg) for arg in node.args):
                found.append(node.lineno)
            if node.func.attr == "update" and any(k.arg == "state" and ending(k.value) for k in node.keywords):
                found.append(node.lineno)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                pairs = list(zip(target.elts, node.value.elts)) if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple) \
                    else [(target, node.value)]
                for left, right in pairs:
                    if (isinstance(left, ast.Subscript) and isinstance(left.slice, ast.Constant)
                            and left.slice.value == "state" and ending(right)):
                        found.append(node.lineno)
    return sorted(found)


class OneEndTest(unittest.TestCase):
    def test_every_end_of_a_project_goes_through_project_end(self):
        """A new way to end a project that wrote the state itself would leave its lead's cards in 等你 again."""
        allowed = {COVEY / "app" / "project" / "project_end.py", COVEY / "core" / "projects.py"}
        offenders = []
        for path in sorted(COVEY.rglob("*.py")):
            if path in allowed:
                continue
            offenders += [f"{path.relative_to(COVEY)}:{line}" for line in ending_writes(ast.parse(path.read_text()))]
        self.assertEqual(offenders, [])

    def test_the_check_finds_the_three_ways_it_looks_for(self):
        source = ("projects.set_state(s, p, projects.CANCELLED, 'x')\n"
                  "data['state'], data['state_reason'] = projects.DONE, 'y'\n"
                  "projects.update(s, p, lambda d: d.update(state=projects.DONE))\n"
                  "projects.set_state(s, p, projects.PAUSED, 'z')\n")
        self.assertEqual(ending_writes(ast.parse(source)), [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
