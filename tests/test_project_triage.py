"""A member topic's choice question goes to the project's lead first (docs/projects.md 专项的问题分流, app/triage.py, COVEY_PROJECT_TRIAGE=1):
what holds a question and what does not, that a held question is not a failed delivery (E2), the receipt and the three minutes, the
lead's two tools, the gate words (E4), the 分流记录 and the 不对 correction, and that with the switch off nothing is different."""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_job
from support.world import QuestionFixture

from covey.app import project_clicks, project_context, project_facts, project_lead, project_loop, triage as flow
from covey.app.project_loop import ProjectLoop
from covey.app.questions import recover_question_delivery
from covey.cards import project_card, triage_card
from covey.cards.question_cards import HELD_NOTE, question_card, question_element
from covey.core import butler, butler_tool_specs, project_gates, project_library, project_memory, projects, recovery, triage
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.state import read_object, write_json

from test_project_lead import CHAT, LEAD, NOW, ON, PID, Case, ToolsCase

THREAD = "b" * 32
TOKEN = "c" * 16
SWITCH = {**ON, triage.ENV: "1"}
CHOICE = [{"id": "0", "header": "版本", "question": "用哪个库版本？", "multiple": False,
           "options": [{"label": "新版", "description": "推荐"}, {"label": "旧版", "description": "兼容"}]}]


def question(topic=THREAD, **fields):
    return {"token": TOKEN, "topic_id": topic, "chat_id": CHAT, "job_id": 41, "job_key": "k-bbbb", "status": "pending",
            "blocking": True, "display_pending": True, "body_delivery_required": True, "body_delivery_confirmed": True,
            "request_id": "checkpoint-k-bbbb", "created_at": NOW, "questions": CHOICE, **fields}


class Held(Case):
    """A project with one member topic and a question it asked, the switch on."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, SWITCH).start()
        self.addCleanup(mock.patch.stopall)
        self.thread(THREAD, "导出旧账单", 41, status="waiting_user")
        self.path = self.state / "questions" / (TOKEN + ".json")
        self.triage = flow.Triage(runtime=SimpleNamespace(log=self.logs.append), cards=mock.Mock())
        self.ctx = SimpleNamespace(state_dir=self.state, topic_id=THREAD)

    def write(self, **fields):
        write_json(self.path, question(**fields), ensure_ascii=False)

    def saved(self):
        return read_object(self.path)

    def route(self):
        return self.triage.route(self.ctx, None, self.saved())


class RouteTest(Held):
    def test_a_choice_question_of_a_member_topic_is_held_for_the_lead(self):
        self.write()
        before = time.time()
        self.assertEqual(self.route(), flow.LEAD)
        found = triage.of(self.saved())
        self.assertEqual((found["state"], found["project"], found["receipt"]), (triage.HELD, PID, False))
        self.assertAlmostEqual(found["deadline"] - found["at"], triage.DEADLINE)
        self.assertGreaterEqual(found["at"], before)
        self.assertEqual(self.saved()["status"], "pending")  # Nothing that reads questions sees a new status.
        self.assertTrue(self.saved()["display_pending"])  # And no list of pending questions has it.

    def test_a_second_look_keeps_the_first_hold_and_does_not_write_again(self):
        self.write()
        self.route()
        first = self.saved()
        self.assertEqual(self.route(), flow.LEAD)
        self.assertEqual(self.saved(), first)

    def test_what_stays_the_owners(self):
        cases = {
            "free text": {"questions": [{"id": "0", "question": "写一句原因", "options": []}]},
            "one free among choices": {"questions": [*CHOICE, {"id": "1", "question": "还有吗？"}]},
            "a gate word in the question": {"questions": [{**CHOICE[0], "question": "要部署到哪台机器？"}]},
            "a gate word in an option": {"questions": [{**CHOICE[0], "options": [{"label": "删除旧表"}, {"label": "保留"}]}]},
            "an ascii gate word": {"questions": [{**CHOICE[0], "question": "跑 rm -rf 吗？"}]},
            "not blocking": {"blocking": False},
        }
        for name, fields in cases.items():
            with self.subTest(name):
                self.write(**fields)
                self.assertEqual(self.route(), flow.OWNER)
                self.assertNotIn("triage", self.saved())

    def test_a_question_outside_a_member_topic_or_an_active_project_is_the_owners(self):
        self.write(topic=LEAD)  # The lead's own topic.
        self.assertEqual(self.triage.route(SimpleNamespace(state_dir=self.state, topic_id=LEAD), None, self.saved()), flow.OWNER)
        self.write()
        projects.set_state(self.state, PID, projects.PAUSED, "stalled")
        self.assertEqual(self.route(), flow.OWNER)
        self.assertNotIn("triage", self.saved())

    def test_with_the_switch_off_nothing_is_written(self):
        self.write()
        with mock.patch.dict(os.environ, {triage.ENV: "0"}):
            self.assertEqual(self.route(), flow.OWNER)
        self.assertNotIn("triage", self.saved())
        os.environ.pop(projects.ENV)
        os.environ[triage.ENV] = "1"  # The projects switch is the first one.
        self.assertFalse(triage.enabled())
        self.assertEqual(self.route(), flow.OWNER)

    def test_a_late_redelivery_of_a_held_question_makes_it_the_owners_and_escalated(self):
        self.write()
        self.route()
        data = self.saved()
        data["triage"]["deadline"] = time.time() - 1
        write_json(self.path, data, ensure_ascii=False)
        self.assertEqual(self.route(), flow.OWNER)
        self.assertEqual(triage.state(self.saved()), triage.ESCALATED)

    def test_the_states_only_move_along_the_table(self):
        held = {"triage": {"state": triage.HELD}}
        self.assertEqual(triage.state(triage.moved(held, triage.ANSWERED)), triage.ANSWERED)
        for done in (triage.ANSWERED, triage.ESCALATED):
            with self.assertRaises(ValueError):
                triage.moved({"triage": {"state": done}}, triage.HELD)
        with self.assertRaises(ValueError):
            triage.moved({"triage": {"state": triage.ANSWERED}}, triage.ESCALATED)


class ShowTest(Held):
    """The owner, 2026-11-19: T538's question the lead handed on (09:59) went to the topic's thread alone; the turn had ended
    while it was held, so no copy went to the private chat's top level. ``show`` makes that copy once the card is out."""

    def target(self, sent):
        import dataclasses

        @dataclasses.dataclass(frozen=True)
        class Ctx:
            state_dir: Path
            topic_id: str = ""
            reply_to_message_id: str = ""
            profile: str = "unit"

        display = mock.Mock()
        app = SimpleNamespace(questions=SimpleNamespace(display=display,
                                                        deliver_checkpoint_questions=mock.Mock(return_value=sent)))
        env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(log=self.logs.append),
                              topics=SimpleNamespace(target=lambda state, topic, chat: (app, Ctx(self.state), None)))
        return env, display

    def test_a_card_handed_on_to_the_owner_is_copied_to_the_top_level_with_what_the_turn_wrote(self):
        upsert_job_record(self.state, "k-bbbb", final_text="三张样卡在上面", reply_to_message_id="om_root")
        self.write(display_pending=False, question_message_id="om_q")
        env, display = self.target(True)
        self.assertTrue(flow.show(env, self.saved()))
        record, output = display.mirror.call_args.args[1:3]
        self.assertEqual((record["token"], output), (TOKEN, "三张样卡在上面"))
        self.assertEqual(display.mirror.call_args.kwargs["job"]["key"], "k-bbbb")

    def test_saved_task_card_address_controls_repainting_after_the_task_ends(self):
        from covey.app.question_display import QuestionDisplay

        cards = mock.Mock()
        harness = SimpleNamespace(voice=None, topic_record=mock.Mock())
        jobs = SimpleNamespace(lock=threading.Lock(), by_id={})
        display = QuestionDisplay(harness, runtime=SimpleNamespace(jobs=jobs), messenger=None,
                                  cards=cards, questions=None)
        for paint in (display.paint_task_card, display.paint):
            # paint() handles a standalone card separately; here exercise its embedded-element path.
            q = question(display_pending=False, body_delivery_required=False, card_id='question-card')
            if paint == display.paint_task_card:
                q.update(question_message_id='om_question', triage={'state': triage.ESCALATED})
            for original in ({'key': 'job'}, {'key': 'job', 'card_id': 'unsent'},
                             {'key': 'job', 'card_message_id': 'om_task'}):
                with self.subTest(paint=paint.__name__, original=original):
                    harness.topic_record.return_value = original
                    cards.update_record_panel.reset_mock()
                    paint(self.ctx, q)
                    cards.update_record_panel.assert_not_called()
            original = {'key': 'job', 'card_id': 'task-card', 'card_message_id': 'om_task'}
            harness.topic_record.return_value = original
            q.pop('card_id')
            paint(self.ctx, q)
            self.assertEqual(cards.update_record_panel.call_args.args[3:5], ({'message_id': 'om_task'}, original))
            cards.update_record_panel.reset_mock()

    def test_the_copy_of_a_question_handed_on_brings_the_turn_s_longer_progress_notes(self):
        from covey.core.trace import STAGE_HEADING, task_trace
        from covey.core.trace_store import save_trace
        upsert_job_record(self.state, "k-bbbb", final_text="三张样卡在上面", reply_to_message_id="om_root")
        trace = task_trace()
        trace.note("n1", "初步结果：v1.7-B 和 v1.8 都比基线多过题。" + "细节" * 200)
        save_trace(self.state, "k-bbbb", trace.snapshot())
        self.write(display_pending=False, question_message_id="om_q")
        env, display = self.target(True)
        self.assertTrue(flow.show(env, self.saved()))
        output = display.mirror.call_args.args[2]
        self.assertTrue(output.startswith("三张样卡在上面\n\n---\n\n" + STAGE_HEADING))
        self.assertIn("初步结果", output)

    def test_no_copy_when_the_card_did_not_go(self):
        upsert_job_record(self.state, "k-bbbb", final_text="x", reply_to_message_id="om_root")
        self.write()
        env, display = self.target(False)
        self.assertFalse(flow.show(env, self.saved()))
        display.mirror.assert_not_called()

    def test_a_live_question_in_a_task_runner_is_shown_by_that_runner(self):
        """T488 #5528, 2026-11-21: the lead handed an AskUserQuestion on; the Bridge tried the card itself with the runner's
        RemoteControl, which cannot, and the owner got nothing. The runner that waits on it shows it now."""
        self.write(native_live_question=True)
        env, display = self.target(True)
        questions = env.topics.target(None, None, None)[0].questions
        questions.runtime, questions.show_handed_on = SimpleNamespace(jobs=None), mock.Mock()
        for answer in (True, False):
            with mock.patch("covey.app.runner_ipc.show_in_runner", return_value=answer) as handed:
                self.assertIs(flow.show(env, self.saved()), answer)
            self.assertEqual(handed.call_args.args[2]["token"], TOKEN)
        questions.show_handed_on.assert_not_called()
        display.mirror.assert_not_called()  # The runner makes the top-level copy, with what the turn wrote.

    def test_a_live_question_of_a_turn_run_here_is_shown_here(self):
        self.write(native_live_question=True)
        env, _ = self.target(True)
        questions = env.topics.target(None, None, None)[0].questions
        job = SimpleNamespace(job_id=41)
        questions.runtime = SimpleNamespace(jobs=SimpleNamespace(live_job=lambda topic, chat, job_id: job))
        questions.show_handed_on = mock.Mock(return_value=True)
        with mock.patch("covey.app.runner_ipc.show_in_runner", return_value=None):
            self.assertTrue(flow.show(env, self.saved()))
        self.assertIs(questions.show_handed_on.call_args.args[1], job)
        questions.runtime = SimpleNamespace(jobs=SimpleNamespace(live_job=lambda topic, chat, job_id: None))
        with mock.patch("covey.app.runner_ipc.show_in_runner", return_value=None):
            self.assertFalse(flow.show(env, self.saved()))


class ShowInRunnerTest(Held):
    """The Bridge's side of runner_ipc.SHOW_QUESTION: the inbox message and its acknowledgement."""

    def test_no_runner_no_message(self):
        from covey.app import runner_ipc
        runtime = SimpleNamespace(in_runner=False)
        with mock.patch.object(runner_ipc, "runner_for", return_value=None), mock.patch.object(runner_ipc, "write_inbox") as wrote:
            self.assertIsNone(runner_ipc.show_in_runner(runtime, self.state, question()))
        wrote.assert_not_called()
        self.assertIsNone(runner_ipc.show_in_runner(SimpleNamespace(in_runner=True), self.state, question()))

    def test_the_runner_says_whether_the_card_went_and_an_older_one_says_nothing(self):
        from covey.app import runner_ipc
        runtime = SimpleNamespace(in_runner=False)
        for reply, expected in (({"ok": True}, True), ({"ok": False, "error": "x"}, False), (None, False)):
            with mock.patch.object(runner_ipc, "runner_for", return_value=self.state), \
                    mock.patch.object(runner_ipc, "write_inbox", return_value="op") as wrote, \
                    mock.patch.object(runner_ipc, "await_reply", return_value=reply):
                self.assertIs(runner_ipc.show_in_runner(runtime, self.state, question()), expected)
            self.assertEqual(wrote.call_args.args[1], {"kind": runner_ipc.SHOW_QUESTION, "token": TOKEN})


class GateTest(unittest.TestCase):
    """E4: the words that keep a question from the lead (the list was tuned against 30 days of the owner's questions)."""

    def test_the_words_the_owner_named_all_hit(self):
        for word in ("部署", "发布", "上线", "发给", "转账", "付费", "额度", "删除", "不可逆"):
            self.assertEqual(project_gates.hit([{"question": f"要{word}吗？", "options": [{"label": "是"}]}]), word)
        self.assertEqual(project_gates.hit([{"question": "git push --force 吗？", "options": [{"label": "是"}]}]), "force")
        self.assertEqual(project_gates.hit([{"question": "x", "options": [{"label": "rm", "description": ""}]}]), "rm")

    def test_ordinary_questions_pass(self):
        for text in ("用哪个库版本？", "首 token 延迟要不要盯？", "覆盖检查加在第几步？", "先做①还是②？", "format 用哪种？"):
            self.assertEqual(project_gates.hit([{"question": text, "options": [{"label": "A"}]}]), "", text)

    def test_options_and_headers_are_looked_at_too(self):
        self.assertEqual(project_gates.hit([{"header": "上线时间", "question": "什么时候？", "options": [{"label": "周一"}]}]), "上线")
        self.assertEqual(project_gates.hit([{"question": "怎么办？", "options": [{"label": "A", "description": "会花钱"}]}]), "花钱")

    def test_only_questions_with_options_are_choices(self):
        self.assertTrue(project_gates.choice_only(CHOICE))
        self.assertFalse(project_gates.choice_only([]))
        self.assertFalse(project_gates.choice_only([{"question": "x"}]))
        self.assertFalse(project_gates.choice_only("x"))


class SweepTest(Held):
    """The Bridge's look: the receipt for the lead, and the owner's turn once the three minutes are up."""

    def setUp(self):
        super().setUp()
        self.shown = []
        self.env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(log=self.logs.append), topics=mock.Mock())
        self.write()
        self.route()
        patch = mock.patch.object(flow, "show", side_effect=lambda env, record: self.shown.append(record["token"]) or True)
        patch.start()
        self.addCleanup(patch.stop)

    def receipts(self):
        return [item for item in project_loop.unread(self.state, PID) if item["kind"] == "question"]

    def test_a_held_question_gets_one_receipt_that_names_it(self):
        flow.sweep(self.env, time.time())
        flow.sweep(self.env, time.time())
        found = self.receipts()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["thread"], THREAD)
        self.assertIn("用哪个库版本", found[0]["text"])
        self.assertTrue(triage.of(self.saved())["receipt"])
        self.assertEqual(self.shown, [])

    def test_a_receipt_wakes_the_lead_without_the_autowake_switch(self):
        flow.sweep(self.env, time.time())
        self.assertTrue(project_loop.autowake_due(self.receipts()))
        self.assertFalse(project_loop.autowake_due([{"kind": "thread_end"}]))

    def test_after_three_minutes_the_owner_gets_it(self):
        flow.sweep(self.env, time.time() + triage.DEADLINE + 1)
        record = self.saved()
        self.assertEqual((triage.state(record), record["triage"]["why"], record["display_pending"]),
                         (triage.ESCALATED, "3 分钟没人处理", True))
        self.assertEqual(self.shown, [TOKEN])
        row = self.reload()["triage"][-1]
        self.assertEqual(row["kind"], "escalated")
        self.assertIn("转给你", row["text"])
        flow.sweep(self.env, time.time() + 1000)  # Escalated is final: nothing more is sent.
        self.assertEqual(self.shown, [TOKEN])

    def test_an_answer_on_its_way_is_not_cut_off_by_the_time(self):
        late = time.time() + triage.DEADLINE + 1
        data = self.saved()
        data["triage"]["answering"] = late - 10
        write_json(self.path, data, ensure_ascii=False)
        flow.sweep(self.env, late)
        self.assertEqual(triage.state(self.saved()), triage.HELD)
        flow.sweep(self.env, late + triage.ANSWERING)
        self.assertEqual(triage.state(self.saved()), triage.ESCALATED)

    def test_a_project_that_is_not_on_hands_its_questions_back(self):
        projects.set_state(self.state, PID, projects.PAUSED, "stalled")
        flow.sweep(self.env, time.time())
        self.assertEqual(triage.state(self.saved()), triage.ESCALATED)
        self.assertEqual(self.shown, [TOKEN])

    def test_a_card_that_cannot_be_sent_leaves_the_task_asking_for_redelivery(self):
        write_job(self.state, "k-bbbb", topic_id=THREAD, chat_id=CHAT, job_id=41, status="waiting_user", question_delivery_ok=True,
                  checkpoint_question_deferred=True, execution_status="waiting_user")
        flow.show.side_effect = lambda env, record: False
        flow.sweep(self.env, time.time() + triage.DEADLINE + 1)
        job = find_job_record(self.state, "k-bbbb")
        self.assertEqual((job["status"], job["question_delivery_ok"]), ("failed", False))
        self.assertEqual(triage.state(self.saved()), triage.ESCALATED)

    def test_with_the_switch_off_the_sweep_sends_no_receipt(self):
        with mock.patch.dict(os.environ, {triage.ENV: ""}):
            flow.sweep(self.env, time.time())
        self.assertEqual(self.receipts(), [])

    def test_the_loop_runs_the_sweep_each_look(self):
        loop = ProjectLoop(SimpleNamespace(log=self.logs.append, shutdown=mock.Mock()), self.env)
        loop.tick(time.time())
        self.assertEqual(len(self.receipts()), 1)


class AnswerTest(Held):
    def setUp(self):
        super().setUp()
        self.write()
        self.route()
        self.submitted = []
        self.app = SimpleNamespace(questions=SimpleNamespace(submit_answer=self.submit))
        self.env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(log=self.logs.append), topics=mock.Mock())
        self.seen = {}
        self.failure = None

    def submit(self, ctx, chat, token, fields, event_id):
        self.seen = self.saved()
        self.submitted.append((chat, token, fields, event_id))
        if self.failure:
            raise self.failure
        write_json(self.path, {**self.saved(), "status": "answered", "answers": {"0": {"answers": ["新版"]}}}, ensure_ascii=False)

    def answer(self, answers):
        return flow.answer(self.env, self.app, self.ctx, CHAT, self.reload(), answers, "lead-r1")

    def test_the_answer_goes_the_way_the_owners_click_does_with_a_note_that_the_lead_gave_it(self):
        done = self.answer({"0": "新版"})
        chat, token, fields, event = self.submitted[0]
        self.assertEqual((chat, token, event), (CHAT, TOKEN, "lead-r1"))
        self.assertEqual(fields["option_0"], "0")
        self.assertEqual(fields["supplement"], flow.NOTE)
        self.assertIn("负责人", flow.NOTE)
        # The form's own gate: shown as delivered when it was sent, and still the lead's while it went.
        self.assertFalse(self.seen["display_pending"])
        self.assertEqual(triage.state(self.seen), triage.HELD)
        self.assertEqual(triage.state(self.saved()), triage.ANSWERED)
        self.assertEqual(done["line"], "T41 · 用哪个库版本？ → 新版")
        row = self.reload()["triage"][-1]
        self.assertEqual((row["kind"], row["token"], row["topic"]), ("answered", TOKEN, THREAD))

    def test_an_option_that_is_not_one_refuses_and_the_question_stays_held(self):
        with self.assertRaisesRegex(ValueError, "不是"):
            self.answer({"0": "随便"})
        with self.assertRaisesRegex(ValueError, "单选"):
            self.answer({"0": ["新版", "旧版"]})
        self.assertEqual(self.submitted, [])
        self.assertEqual((triage.state(self.saved()), self.saved()["display_pending"]), (triage.HELD, True))

    def test_an_answer_that_could_not_be_sent_hands_the_question_to_the_owner(self):
        self.failure = ValueError("原生问题已失去原执行上下文")
        with mock.patch.object(flow, "show", return_value=True) as show, self.assertRaisesRegex(ValueError, "转给主人"):
            self.answer({"0": "新版"})
        self.assertEqual((triage.state(self.saved()), self.saved()["display_pending"]), (triage.ESCALATED, True))
        show.assert_called_once()

    def test_nothing_held_nothing_to_answer(self):
        data = self.saved()
        data["triage"]["state"] = triage.ESCALATED
        write_json(self.path, data, ensure_ascii=False)
        with self.assertRaisesRegex(ValueError, "没有交给你"):
            self.answer({"0": "新版"})


class ToolTest(ToolsCase):
    """project_answer and project_escalate as the lead calls them."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, SWITCH).start()
        self.addCleanup(mock.patch.stopall)
        self.topic = self.tool("project_topic_start", request_id="m1", title="导出旧账单", prompt="把旧库账单导出", workspace="project",
                               readonly=True, why="脚本在这个仓库")["data"]["topic_id"]
        self.path = self.state / "questions" / (TOKEN + ".json")
        write_json(self.path, question(topic=self.topic, job_key="x-1"), ensure_ascii=False)
        flow.Triage(runtime=SimpleNamespace(log=print), cards=mock.Mock())._route(SimpleNamespace(state_dir=self.state), read_object(self.path))
        self.label = "T" + str(json.loads((self.state / "topics" / self.topic / "topic.json").read_text())["topic_number"])

    def test_the_lead_answers_and_the_row_is_on_the_card(self):
        app = self.env.topics.target(self.state, self.topic, CHAT)[0]
        with mock.patch.object(app.questions, "submit_answer", side_effect=lambda *a: write_json(
                self.path, {**read_object(self.path), "status": "answered", "answers": {"0": {"answers": ["旧版"]}}},
                ensure_ascii=False)) as submit:
            answer = self.tool("project_answer", thread=self.label, answers={"0": "旧版"})
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(submit.call_args.args[3]["supplement"], flow.NOTE)
        self.assertEqual(triage.state(read_object(self.path)), triage.ANSWERED)
        self.assertEqual(project_facts.triage_lines(self.reload())[0][1], TOKEN)

    def test_the_lead_hands_the_question_back_with_why(self):
        with mock.patch.object(flow, "show", return_value=True) as show:
            answer = self.tool("project_escalate", thread=self.label, why="记忆里没有这个版本的依据")
        self.assertTrue(answer["ok"], answer)
        record = read_object(self.path)
        self.assertEqual((triage.state(record), record["triage"]["why"], record["triage"]["by"]),
                         (triage.ESCALATED, "记忆里没有这个版本的依据", "lead"))
        self.assertTrue(record["display_pending"])
        show.assert_called_once()
        self.assertIn("记忆里没有这个版本的依据", json.dumps(question_card({**record, "display_pending": False}, "T1"), ensure_ascii=False))

    def test_the_lead_may_add_background_and_a_recommendation_to_the_card(self):
        with mock.patch.object(flow, "show", return_value=True):
            answer = self.tool("project_escalate", thread=self.label, why="要不要停服务得你定", context="导出会锁表约 5 分钟",
                               recommend="今晚 23 点", if_not="白天停会挡住下单")
        self.assertTrue(answer["ok"], answer)
        record = read_object(self.path)
        self.assertEqual((record["triage"]["context"], record["triage"]["recommend"], record["triage"]["if_not"]),
                         ("导出会锁表约 5 分钟", "今晚 23 点", "白天停会挡住下单"))
        text = json.dumps(question_card({**record, "display_pending": False}, "T1"), ensure_ascii=False)
        for words in ("背景：导出会锁表约 5 分钟", "负责人推荐：今晚 23 点", "不选它的代价：白天停会挡住下单"):
            self.assertIn(words, text)

    def test_without_them_the_escalated_card_is_as_before(self):
        with mock.patch.object(flow, "show", return_value=True):
            self.tool("project_escalate", thread=self.label, why="记忆里没有依据")
        record = read_object(self.path)
        self.assertFalse({"context", "recommend", "if_not"} & set(record["triage"]))
        text = json.dumps(question_card({**record, "display_pending": False}, "T1"), ensure_ascii=False)
        self.assertNotIn("负责人推荐", text)
        self.assertNotIn("背景：", text)

    def test_a_topic_that_is_not_the_projects_or_has_nothing_held_says_so(self):
        again = self.tool("project_escalate", thread=self.label, why="x")  # Holds nothing once handed back.
        with mock.patch.object(flow, "show", return_value=True):
            again = self.tool("project_escalate", thread=self.label, why="x")
        self.assertFalse(again["ok"])
        self.assertIn("没有交给你", again["text"])

    def test_without_the_switch_they_say_it_is_off(self):
        os.environ.pop(triage.ENV)
        for name, args in (("project_answer", {"thread": "T1", "answers": {"0": "新版"}}), ("project_escalate", {"thread": "T1", "why": "x"})):
            answer = self.tool(name, **args)
            self.assertFalse(answer["ok"])
            self.assertIn("问题分流没有开", answer["text"])


class LeadSideTest(Held):
    """What the lead reads, and which tools it has."""

    def test_the_lead_reads_the_held_question_in_its_state_pack(self):
        self.write()
        self.route()
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=False)
        self.assertIn("交给你的话题问题", pack)
        self.assertIn("[0] 用哪个库版本？", pack)
        self.assertIn("新版 / 旧版", pack)
        self.assertIn("project_answer", pack)

    def test_without_the_switch_the_pack_and_the_rules_are_what_they_were(self):
        self.write()
        self.route()
        os.environ.pop(triage.ENV)
        self.assertNotIn("交给你的话题问题", project_lead.state_pack(self.state, self.reload(), "lead-1", full=False))
        rules = project_lead.lead_rules()
        self.assertIn(project_lead.NOT_YET, rules)
        self.assertNotIn("project_answer", rules)

    def test_with_the_switch_the_rules_say_how_to_triage_and_no_longer_that_it_is_off(self):
        rules = project_lead.lead_rules()
        self.assertNotIn("分流还没开", rules)
        for word in ("project_answer", "project_escalate", "不对", "自由文字"):
            self.assertIn(word, rules)

    def test_the_two_tools_are_listed_to_the_lead_only_with_the_switch(self):
        names = lambda environ: [tool["name"] for tool in butler_tool_specs.listed({butler.LEAD_ENV: PID, **environ})]  # noqa: E731
        self.assertNotIn("project_answer", names({}))
        self.assertNotIn("project_bounce", names({triage.ENV: "0"}))
        self.assertNotIn("project_escalate", names({triage.ENV: "0"}))
        self.assertEqual(names({triage.ENV: "1"})[-3:], ["project_answer", "project_bounce", "project_escalate"])
        self.assertEqual(names({triage.ENV: "1"})[:-3], names({}))
        self.assertNotIn("project_answer", [tool["name"] for tool in butler_tool_specs.listed({triage.ENV: "1"})])  # Not the butler's.
        self.assertNotIn("project_bounce", [tool["name"] for tool in butler_tool_specs.listed({triage.ENV: "1"})])

    def test_the_server_is_told_the_switch_only_when_it_is_on(self):
        config = lambda: butler.mcp_config(Path("/r"), self.state, "k", "python3", lead=PID)["mcpServers"]["bridge"]["env"]  # noqa: E731
        self.assertIn(triage.ENV, config())
        os.environ.pop(triage.ENV)
        self.assertNotIn(triage.ENV, config())


class CardTest(Held):
    def test_the_row_of_an_answer_has_the_wrong_button_until_it_is_corrected(self):
        flow.log_row(self.state, PID, "答了：T41 · 用哪个库版本？ → 新版", token=TOKEN, topic=THREAD, kind="answered")
        flow.log_row(self.state, PID, "转给你：T41 · 能不能停服务？", kind="escalated")
        lines = project_facts.triage_lines(self.reload())
        self.assertEqual(lines[1][1], TOKEN)  # The older one, the answer.
        self.assertIsInstance(lines[0], str)  # The hand-back has no button.
        view = project_card.Project(**{**project_card_sample().__dict__, "triage": lines})
        buttons = [b for b in walk(project_card.triage_rows(view)) if b.get("tag") == "button"]
        self.assertEqual([b["behaviors"][0]["value"]["kind"] for b in buttons], [project_card.TRIAGE_WRONG_KIND])
        self.assertEqual(buttons[0]["behaviors"][0]["value"]["token"], TOKEN)
        projects.update(self.state, PID, lambda data: data["triage"][0].__setitem__("corrected", True))
        self.assertTrue(project_facts.triage_lines(self.reload())[1].endswith("（已纠正）"))

    def test_a_long_corrected_row_keeps_its_mark_when_it_is_clipped(self):
        # The acceptance of 2026-11-17: “…→ LF（已纠…”, the mark cut off at the row's width.
        long = "答了：T11 · g.txt 用 LF 还是 CRLF 换行？这个文件之后还要给 Windows 上的同事用，" * 3 + "→ LF"
        flow.log_row(self.state, PID, long, token=TOKEN, topic=THREAD, kind="answered")
        projects.update(self.state, PID, lambda data: data["triage"][-1].__setitem__("corrected", True))
        lines = project_facts.triage_lines(self.reload())
        view = project_card.Project(**{**project_card_sample().__dict__, "triage": lines})
        shown = [e["content"] for e in walk(project_card.triage_rows(view)) if e.get("tag") == "markdown"]
        self.assertEqual(len(shown), 1)
        self.assertIn("…", shown[0])
        self.assertTrue(shown[0].endswith("（已纠正）</font>"), shown[0])

    def test_rows_without_a_token_draw_as_they_always_did(self):
        view = project_card.Project(**{**project_card_sample().__dict__, "triage": ("09:40 答了：用哪个库版本？",)})
        self.assertFalse([b for b in walk(project_card.triage_rows(view)) if b.get("tag") == "button"])

    def test_the_form_asks_for_one_sentence_and_calls_back_with_the_question(self):
        built = triage_card.fix_form("T41 · 用哪个库版本？ → 新版", {"project_id": PID, "topic_id": LEAD, "token": TOKEN})
        form = next(e for e in walk(built) if e.get("tag") == "form")
        self.assertEqual([e["tag"] for e in form["elements"]], ["input", "button"])
        self.assertEqual(form["elements"][1]["behaviors"][0]["value"]["kind"], triage_card.FIX_KIND)

    def test_the_task_card_says_the_question_is_with_the_lead(self):
        self.write()
        self.route()
        element = question_element(self.saved())
        self.assertEqual((element["element_id"], element["content"]), ("q_" + TOKEN, HELD_NOTE))
        self.assertIn("负责人", HELD_NOTE)

    def test_a_question_handed_back_says_why_on_its_card(self):
        record = question(display_pending=False, triage={"state": triage.ESCALATED, "why": "记忆里没有依据"})
        self.assertIn("记忆里没有依据", json.dumps(question_card(record, "T41"), ensure_ascii=False))
        self.assertNotIn("负责人转给你", json.dumps(question_card(question(display_pending=False), "T41"), ensure_ascii=False))


def walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from walk(value)


def project_card_sample():
    return project_card.Project(project_id=PID, name="迁移账单", status="在做", lead_topic=LEAD)


class CorrectTest(Held):
    def setUp(self):
        super().setUp()
        self.queued = []
        app = SimpleNamespace(
            harness=SimpleNamespace(context=object()),
            submission=SimpleNamespace(
                event_context=lambda base, event: SimpleNamespace(topic_id=THREAD, history_path=self.state / "h.jsonl"),
                enqueue_chat_job=lambda ctx, text, chat, message, **fields: self.queued.append((message, text)) or object()))
        flow.attach(SimpleNamespace(state_dir=self.state, topics=SimpleNamespace(target=lambda *a: (app, self.ctx, {}))))
        self.addCleanup(flow.attach, None)
        flow.log_row(self.state, PID, "答了：T41 · 用哪个库版本？ → 新版", token=TOKEN, topic=THREAD, kind="answered")

    def test_the_correction_goes_to_the_topic_the_decision_log_and_the_row(self):
        said = flow.correct(self.reload(), TOKEN, "这类库版本的事要等我看过再定")
        message, text = self.queued[0]
        self.assertEqual(message, flow.FIX_PREFIX + TOKEN)
        self.assertFalse(projects.is_wake(message))
        self.assertIn("这类库版本的事要等我看过再定", text)
        record = self.reload()
        self.assertTrue(record["triage"][0]["corrected"])
        self.assertIn("这类库版本的事要等我看过再定", record["decisions"][-1]["text"])
        self.assertIn("决定日志", said)
        self.assertIn("这类库版本的事要等我看过再定", project_lead.state_pack(self.state, record, "lead-1", full=False))

    def test_a_row_is_corrected_once_and_only_an_answer_is_a_row(self):
        flow.correct(self.reload(), TOKEN, "一次")
        with self.assertRaisesRegex(ValueError, "已经纠正过"):
            flow.correct(self.reload(), TOKEN, "两次")
        with self.assertRaises(ValueError):
            flow.correct(self.reload(), "d" * 16, "没有这一行")
        self.assertEqual(len(self.queued), 1)

    def test_the_submitted_form_becomes_the_card_that_says_it_was_corrected(self):
        # The acceptance of 2026-11-17: after 提交纠正 the form stayed open, its input and button still there.
        host = SimpleNamespace(messenger=mock.Mock(), voice=SimpleNamespace(key=lambda name, event_id: f"{name}:{event_id}"),
                               runtime=SimpleNamespace(log=self.logs.append))
        ctx = SimpleNamespace(state_dir=self.state, topic_id=LEAD)
        event = {"chat_id": CHAT, "message_id": "om_form", "event_id": "ev-fix",
                 "action_value": {"kind": triage_card.FIX_KIND, "project_id": PID, "topic_id": LEAD, "token": TOKEN},
                 "form_value": {triage_card.FIELD: "应该用 CRLF"}}
        self.assertTrue(project_clicks.triage_fix(host, ctx, event))
        call = host.messenger.publish_card.call_args
        self.assertEqual((call.args[1], call.kwargs["source_message"], call.kwargs["update_only"]), (CHAT, "om_form", True))
        shown = json.dumps(call.args[3], ensure_ascii=False)
        self.assertIn("已纠正", shown)
        self.assertIn("新版 → 应该用 CRLF", shown)
        self.assertFalse([e for e in walk(call.args[3]) if e.get("tag") in {"form", "input", "button"}])
        host.messenger.publish_card.reset_mock()
        with self.assertRaisesRegex(ValueError, "已经纠正过"):
            project_clicks.triage_fix(host, ctx, {**event, "event_id": "ev-fix-2"})
        host.messenger.publish_card.assert_not_called()
        self.assertEqual(len(self.queued), 1)


class HeldFixture(QuestionFixture, unittest.TestCase):
    """E2: the real Harness app, a task that ended waiting for the owner, and its question held for a project's lead."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, SWITCH).start()
        self.addCleanup(mock.patch.stopall)
        state = self.ctx_topic.state_dir
        self.record.update(body_delivery_required=True, display_pending=True, body_delivery_confirmed=False,
                           request_id="checkpoint-" + self.job.message_id, job_key=self.job.message_id,
                           questions=[{"id": "0", "header": "版本", "question": "用哪个库版本？", "options": [{"label": "新版"}, {"label": "旧版"}]}])
        self.path.write_text(json.dumps(self.record))
        projects.create(state, projects.new_record(chat_id="oc_chat", name="迁移账单", goal="目标", project_id=PID, now=NOW))
        projects.add_member(state, PID, self.job.topic_id)
        topic = state / "topics" / self.job.topic_id / "topic.json"
        data = json.loads(topic.read_text()) if topic.exists() else {}
        write_json(topic, {**data, "topic_id": self.job.topic_id, "chat_id": "oc_chat",
                           "project": projects.project_field(PID, projects.MEMBER)}, ensure_ascii=False)
        projects.update(state, PID, lambda data: data.update(lead_topic_id=LEAD, chat_id="oc_chat"))
        self.app.questions.checkpoints.result_delivered = lambda ctx, record: True
        self.app.questions.publish_question_card = mock.Mock(return_value=True)
        self.state = state
        upsert_job_record(state, self.job.message_id, status="waiting_user", execution_status="waiting_user", delivery_ok=True,
                          question_delivery_ok=True, checkpoint_question_deferred=True, topic_id=self.job.topic_id,
                          chat_id="oc_chat", job_id=self.job.job_id, session_id="s", workdir=str(self.root))

    def deliver(self):
        return self.app.questions.deliver_checkpoint_questions(self.ctx_topic, self.job, False)


class HeldDeliveryTest(HeldFixture):
    """(docs/projects.md 专项的问题分流): a held question is not a question that failed to go out. Bridge restart and task process alike."""

    def test_a_held_question_is_delivered_as_far_as_the_task_is_concerned(self):
        self.assertTrue(self.deliver())
        self.assertFalse(self.app.questions.publish_question_card.called)
        saved = json.loads(self.path.read_text())
        self.assertEqual((triage.state(saved), saved["status"], saved["display_pending"], saved["body_delivery_confirmed"]),
                         (triage.HELD, "pending", True, True))
        self.app.cards.set_task_element.assert_called()  # The task card says 已交负责人.
        self.assertEqual(self.app.cards.set_task_element.call_args.args[2]["content"], HELD_NOTE)

    def test_nothing_offers_a_held_question_again(self):
        self.deliver()
        self.assertEqual(self.app.questions.undelivered_checkpoint_jobs(self.ctx_topic, "oc_chat"), [])
        before = find_job_record(self.state, self.job.message_id)
        self.assertEqual(self.deliver(), True)  # The topic's redelivery, as 重新投递 would run it.
        self.assertFalse(self.app.questions.publish_question_card.called)
        self.assertEqual(json.loads(self.path.read_text())["triage"]["deadline"], triage.of(json.loads(self.path.read_text()))["deadline"])
        self.assertEqual(find_job_record(self.state, self.job.message_id)["question_delivery_ok"], before["question_delivery_ok"])

    def test_the_recovery_card_of_a_held_question_is_the_one_of_a_shown_one(self):
        self.deliver()
        held = find_job_record(self.state, self.job.message_id)
        shown_record = dict(held)
        self.assertEqual(recovery.classify(held, saved=False), recovery.classify(shown_record, saved=False))
        self.assertNotEqual(recovery.classify(held, saved=False).kind, recovery.REDELIVER_FAILED)

    def test_a_bridge_restart_leaves_a_held_question_alone_and_still_fails_an_unshown_one(self):
        self.deliver()
        patch = mock.patch("covey.app.questions.live_keys", return_value=set())  # The task ended: its runner does not keep the question.
        patch.start()
        self.addCleanup(patch.stop)
        recover_question_delivery(self.ctx_topic, [self.app.questions], self.app.runtime.log)
        job = find_job_record(self.state, self.job.message_id)
        self.assertEqual((job["status"], job["question_delivery_ok"]), ("waiting_user", True))

    def test_the_same_record_without_the_hold_fails_the_job_at_a_restart(self):
        self.deliver()
        patch = mock.patch("covey.app.questions.live_keys", return_value=set())
        patch.start()
        self.addCleanup(patch.stop)
        data = json.loads(self.path.read_text())
        data.pop("triage")
        self.path.write_text(json.dumps(data))
        from covey.core.store import invalidate_directory
        invalidate_directory(self.path.parent)  # The test wrote the file itself.
        recover_question_delivery(self.ctx_topic, [self.app.questions], self.app.runtime.log)
        job = find_job_record(self.state, self.job.message_id)
        self.assertEqual((job["status"], job["question_delivery_ok"]), ("failed", False))

    def test_handed_back_it_goes_out_through_the_same_door_as_any_question(self):
        self.deliver()
        record = json.loads(self.path.read_text())
        self.app.questions.publish_question_card.reset_mock()
        moved = triage.moved(record, triage.ESCALATED, why="记忆里没有依据")
        self.path.write_text(json.dumps({**moved, "display_pending": True}))
        self.assertTrue(self.deliver())
        self.assertTrue(self.app.questions.publish_question_card.called)
        saved = json.loads(self.path.read_text())
        self.assertFalse(saved["display_pending"])
        self.assertEqual(triage.state(saved), triage.ESCALATED)

    def test_with_the_switch_off_the_card_goes_out_as_always(self):
        os.environ.pop(triage.ENV)
        self.assertTrue(self.deliver())
        self.assertTrue(self.app.questions.publish_question_card.called)
        self.assertNotIn("triage", json.loads(self.path.read_text()))

    def test_a_free_text_question_goes_out_even_with_the_switch(self):
        self.record["questions"] = [{"id": "0", "question": "写一句原因"}]
        self.path.write_text(json.dumps(self.record))
        self.assertTrue(self.deliver())
        self.assertTrue(self.app.questions.publish_question_card.called)


class HeldLiveQuestionTest(HeldFixture):
    """The live question of Claude (the task process stays up, waiting): no card, and the job says its question is delivered."""

    def test_a_live_question_is_held_without_a_card(self):
        self.record.update(native_live_question=True, display_pending=True, body_delivery_required=False)
        self.path.write_text(json.dumps(self.record))
        record = json.loads(self.path.read_text())
        self.app.cards.close_streaming_reply = mock.Mock()
        self.app.questions.native.show(self.ctx_topic, self.job, self.rpc, self.path, record, False, True)
        self.assertFalse(self.app.questions.publish_question_card.called)
        self.assertFalse(self.app.cards.close_streaming_reply.called)  # The turn goes on waiting, its card as it is.
        self.assertEqual(triage.state(json.loads(self.path.read_text())), triage.HELD)
        self.assertTrue(find_job_record(self.state, self.job.message_id)["question_delivery_ok"])

    def test_with_the_switch_off_the_form_is_sent_as_always(self):
        os.environ.pop(triage.ENV)
        self.record.update(native_live_question=True, display_pending=True, body_delivery_required=False)
        self.path.write_text(json.dumps(self.record))
        record = json.loads(self.path.read_text())
        self.app.cards.close_streaming_reply = mock.Mock()
        self.rpc.control_lock = threading.RLock()
        with mock.patch.object(self.app.questions.native, "live_control"):
            self.app.questions.native.show(self.ctx_topic, self.job, self.rpc, self.path, record, False, True)
        self.assertTrue(self.app.questions.publish_question_card.called)
        self.assertNotIn("triage", json.loads(self.path.read_text()))


class EscalatedLiveQuestionTest(HeldFixture):
    """The process that runs the turn shows a live question the lead handed on (show_handed_on): the card, and the top-level copy
    with what the turn wrote before it asked."""

    def setUp(self):
        super().setUp()
        self.record.update(native_live_question=True, display_pending=True, body_delivery_required=False)
        self.path.write_text(json.dumps(self.record))
        self.rpc.control_lock = threading.RLock()
        self.job.cancel_event = threading.Event()
        self.app.questions.display.mirror = mock.Mock(return_value="om_top")
        self.app.questions.display.paint_task_card = mock.Mock()
        mock.patch.object(self.app.questions.native, "live_control").start()

    def escalated(self):
        record = json.loads(self.path.read_text())
        record["triage"] = {"state": triage.ESCALATED, "project": PID, "by": "lead"}
        self.path.write_text(json.dumps(record))
        return record

    def test_the_card_goes_out_and_is_copied_with_what_the_turn_wrote(self):
        with mock.patch("covey.app.questions.turn_output", return_value="第 4 批三列报告") as wrote:
            self.assertTrue(self.app.questions.show_handed_on(self.ctx_topic, self.job, self.escalated()))
        self.assertTrue(self.app.questions.publish_question_card.called)
        self.assertFalse(json.loads(self.path.read_text())["display_pending"])
        self.assertTrue(find_job_record(self.state, self.job.message_id)["question_delivery_ok"])
        record, output = self.app.questions.display.mirror.call_args.args[1:3]
        self.assertEqual((record["token"], output), (self.token, "第 4 批三列报告"))
        self.assertIs(wrote.call_args.args[0], self.job)
        self.assertTrue(self.app.questions.display.paint_task_card.called)

    def test_a_card_that_did_not_go_is_not_copied(self):
        self.app.questions.publish_question_card.return_value = False
        self.assertFalse(self.app.questions.show_handed_on(self.ctx_topic, self.job, self.escalated()))
        self.app.questions.display.mirror.assert_not_called()
        self.assertFalse(find_job_record(self.state, self.job.message_id)["question_delivery_ok"])

    def test_a_held_question_gets_no_top_level_line_while_the_lead_has_it(self):
        record = json.loads(self.path.read_text())
        record["triage"] = {"state": triage.HELD, "project": PID, "deadline": time.time() + 100}
        self.path.write_text(json.dumps(record))
        with mock.patch("covey.app.butler_relay.question_asked") as asked:
            self.app.questions.native.mirror(self.ctx_topic, self.job, self.path)
        self.app.questions.display.mirror.assert_not_called()
        asked.assert_not_called()


class MemoryInterplayTest(Held):
    """COVEY_PROJECT_MEMORY=1 with the triage: what the lead answered for the owner is not noted as the owner's answer; what the
    owner answered after a question came to them, and what they corrected, is."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, {projects.MEMORY_ENV: "1"}).start()
        self.write()
        self.route()

    def notes(self):
        return [(row["kind"], row["source"], row["text"]) for row in project_memory.stored(self.state, PID)]

    def answered(self, record):
        return {**record, "status": "submitting", "answers": {"0": {"answers": ["新版"]}}}

    def test_the_saved_record_of_a_held_question_still_says_held_while_the_lead_answers_it(self):
        from covey.core.store import transition_question
        saved = transition_question(self.path, {"pending"}, status="submitting", answers={"0": {"answers": ["新版"]}})
        self.assertEqual(triage.state(saved), triage.HELD)

    def test_an_answer_the_lead_gave_is_not_noted_as_the_owners(self):
        project_context.remember_answer(self.state, THREAD, self.answered(self.saved()), self.logs.append)
        self.assertEqual(self.notes(), [])

    def test_an_answer_the_owner_gave_to_a_question_handed_back_is_noted(self):
        data = self.saved()
        write_json(self.path, triage.moved(data, triage.ESCALATED, why="碰到硬闸", by="lead", at=time.time()), ensure_ascii=False)
        project_context.remember_answer(self.state, THREAD, self.answered(self.saved()), self.logs.append)
        self.assertEqual([(kind, source) for kind, source, _ in self.notes()], [("decision", "owner_answer")])
        self.assertIn("新版", self.notes()[0][2])

    def test_an_answer_to_a_question_the_triage_never_saw_is_noted_as_it_was(self):
        data = self.saved()
        data.pop("triage")
        project_context.remember_answer(self.state, THREAD, self.answered(data), self.logs.append)
        self.assertEqual([source for _, source, _ in self.notes()], ["owner_answer"])

    def test_the_owners_correction_is_a_decision_of_the_project_when_the_memory_is_on(self):
        queued = []
        app = SimpleNamespace(
            harness=SimpleNamespace(context=object()),
            submission=SimpleNamespace(
                event_context=lambda base, event: SimpleNamespace(topic_id=THREAD, history_path=self.state / "h.jsonl"),
                enqueue_chat_job=lambda ctx, text, chat, message, **fields: queued.append(message) or object()))
        flow.attach(SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(log=self.logs.append),
                                    topics=SimpleNamespace(target=lambda *a: (app, self.ctx, {}))))
        self.addCleanup(flow.attach, None)
        flow.log_row(self.state, PID, "答了：T41 · 用哪个库版本？ → 新版", token=TOKEN, topic=THREAD, kind="answered")
        flow.correct(self.reload(), TOKEN, "库版本的事要等我看过")
        self.assertEqual([(kind, source) for kind, source, _ in self.notes()], [("decision", "owner_fix")])
        self.assertIn("库版本的事要等我看过", self.notes()[0][2])
        with mock.patch.dict(os.environ, {projects.MEMORY_ENV: ""}):  # Off: the decision log has it, the memory does not grow.
            flow.log_row(self.state, PID, "答了：T41 · 另一题 → 旧版", token="d" * 16, topic=THREAD, kind="answered")
            flow.correct(self.reload(), "d" * 16, "也要等我")
        self.assertEqual(len(self.notes()), 1)


class PauseInterplayTest(Held):
    """A tokens pause stops the member topics' tasks (COVEY_PROJECT_ASK=1) while a question of theirs is held for the lead: the
    question goes to the owner once, on the sweep that finds the project no longer on hands, and is not sent again."""

    def test_a_held_question_goes_to_the_owner_once_when_the_tokens_pause_comes(self):
        from test_project_loop import lead_app
        mock.patch.dict(os.environ, {projects.ASK_ENV: "1", projects.BUDGET_ENV: "10000000"}).start()
        shown = []
        mock.patch.object(flow, "show", side_effect=lambda env, record: shown.append(record["token"]) or True).start()
        self.write()
        self.route()
        projects.update(self.state, PID, lambda data: data.update(tokens_used=10_000_000))
        stop = mock.Mock(return_value=1)
        runtime = SimpleNamespace(log=self.logs.append, shutdown=mock.Mock())
        env = SimpleNamespace(state_dir=self.state, runtime=runtime, topics=SimpleNamespace(apps={"claude": lead_app(self)}))
        loop = ProjectLoop(runtime, env, stop)
        start = time.time()
        loop.tick(start)  # The sweep looks first: the project is on hands, the question is held and gets its receipt; then the guard.
        record = self.reload()
        self.assertEqual((record["state"], record["state_reason"]), (projects.PAUSED, "tokens"))
        self.assertEqual(stop.call_args.args[2], [THREAD])
        self.assertEqual((triage.state(self.saved()), shown), (triage.HELD, []))
        loop.tick(start + 10)  # The next look finds the project paused and hands the question back.
        self.assertEqual((triage.state(self.saved()), shown), (triage.ESCALATED, [TOKEN]))
        self.assertEqual(triage.of(self.saved())["why"], "专项现在没有在做")
        for later in (20, 40, 600):
            loop.tick(start + later)
        self.assertEqual(shown, [TOKEN])  # Never sent twice.
        rows = [row["kind"] for row in self.reload()["triage"]]
        self.assertEqual(rows.count("escalated"), 1)
        self.assertEqual(len([item for item in project_loop.unread(self.state, PID) if item["kind"] == "question"]), 1)

    def test_the_loop_is_wired_with_the_stop_and_the_end_of_a_turn_still_gets_all_its_notes(self):
        unified = (Path(project_loop.__file__).parent / "unified.py").read_text()
        self.assertIn("ProjectLoop(self.runtime, self.butler_env, stop_tasks)", unified)
        mock.patch.dict(os.environ, {projects.MEMORY_ENV: "1"}).start()
        checkpoint = self.state / "cp.json"
        write_json(checkpoint, {"artifacts": ["/data/out/bill.csv"]})
        write_job(self.state, "m-1", topic_id=THREAD, chat_id=CHAT, status="done", message_id="m", checkpoint_path=str(checkpoint), job_id=1)
        job = SimpleNamespace(topic_id=THREAD, chat_id=CHAT, message_id="m", job_id=1)
        with mock.patch.object(project_loop, "job_key", return_value="m-1"):
            project_loop.after_runner(self.logs.append, self.state, job)
        self.assertEqual([item["kind"] for item in project_loop.unread(self.state, PID)], ["thread_end"])
        self.assertEqual([row["ref"] for row in project_library.entries(self.state, PID)], ["/data/out/bill.csv"])
        self.assertIn("m-1", self.reload()["token_jobs"])


class ToolListInterplayTest(unittest.TestCase):
    """The tool lists with the triage's switch off and on, and COVEY_DIRECTIONS (gone) doing nothing."""
    BUTLER = {"COVEY_BUTLER_RULES": "1", "COVEY_PROJECTS": "1"}

    def test_off_nothing_of_the_new_features_is_listed(self):
        listed = {tool["name"]: tool for tool in butler_tool_specs.listed(self.BUTLER)}
        self.assertFalse({"direction", "direction_by_owner"} & set(listed["topic_start"]["input_schema"]["properties"]))
        lead = [tool["name"] for tool in butler_tool_specs.listed({**self.BUTLER, butler_tool_specs.LEAD_ENV: PID})]
        self.assertFalse({"project_answer", "project_escalate"} & set(lead))

    def test_on_each_adds_its_own_and_the_memory_kinds_are_there_too(self):
        start = {tool["name"]: tool for tool in butler_tool_specs.listed({**self.BUTLER, "COVEY_DIRECTIONS": "1"})}["topic_start"]["input_schema"]["properties"]
        self.assertTrue({"project", "harness", "model", "effort"} <= set(start))
        self.assertFalse({"direction", "direction_by_owner"} & set(start))  # COVEY_DIRECTIONS is not read any more.
        lead = {tool["name"]: tool for tool in butler_tool_specs.listed({**self.BUTLER, butler_tool_specs.LEAD_ENV: PID, triage.ENV: "1"})}
        self.assertTrue({"project_answer", "project_escalate", "project_remember", "project_topic_start"} <= set(lead))
        self.assertEqual(lead["project_remember"]["input_schema"]["properties"]["kind"]["enum"],
                         ["decision", "constraint", "contact", "fact"])
        self.assertIn("harness", lead["project_topic_start"]["input_schema"]["properties"])


# Review fixes (s2/review): the owner speaking, the switch going off, an answer that never landed.

class HeldSpeakTest(HeldFixture):
    """The owner writes in a topic whose question the project's lead holds: the question is theirs first, then their message is handled."""

    def setUp(self):
        super().setUp()
        self.deliver()
        self.env = SimpleNamespace(state_dir=self.state, runtime=self.app.runtime,
                                   topics=SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, None)))
        patch = mock.patch.object(flow, "ENV", self.env)
        patch.start()
        self.addCleanup(patch.stop)
        caps = mock.patch("covey.core.harness.backend_capabilities", return_value=SimpleNamespace(questions=True, steering=True))
        caps.start()
        self.addCleanup(caps.stop)
        self.app.questions.submit_answer = mock.Mock()
        self.app.questions.hold_note = mock.Mock()
        self.app.messenger.reply = mock.Mock(return_value=True)
        self.app.questions.publish_question_card.reset_mock()

    def speak(self, text="新版"):
        return self.app.interaction.interactive_command(self.ctx_topic, text, "oc_chat", "m-owner")

    def test_the_held_question_goes_to_the_owner_and_their_message_answers_it(self):
        self.assertTrue(self.speak())
        saved = json.loads(self.path.read_text())
        self.assertEqual((triage.state(saved), saved["triage"]["by"], saved["triage"]["why"]), (triage.ESCALATED, "owner", "你在这个话题里说话了"))
        self.assertTrue(self.app.questions.publish_question_card.called)
        self.assertEqual(self.app.questions.submit_answer.call_args.args[3]["answer_0"], "新版")
        self.app.messenger.reply.assert_not_called()

    def test_several_questions_keep_the_message_as_a_note(self):
        data = json.loads(self.path.read_text())
        data["questions"].append({"id": "1", "header": "顺序", "question": "先做哪个？", "options": [{"label": "A"}, {"label": "B"}]})
        self.path.write_text(json.dumps(data))
        self.assertTrue(self.speak("另外看下日志"))
        self.app.questions.hold_note.assert_called_once()
        self.app.questions.submit_answer.assert_not_called()

    def test_a_card_that_cannot_be_sent_leaves_the_old_refusal(self):
        with mock.patch.object(flow, "show", return_value=False):
            self.assertTrue(self.speak())
        self.assertIn("尚未送达", self.app.messenger.reply.call_args.args[2])
        self.app.questions.submit_answer.assert_not_called()

    def test_an_answer_of_the_lead_on_its_way_is_not_taken_away(self):
        data = json.loads(self.path.read_text())
        data["triage"]["answering"] = time.time()
        data["display_pending"] = False
        self.path.write_text(json.dumps(data))
        with mock.patch.object(flow, "show", return_value=True) as show:
            flow.owner_spoke(self.env, self.job.topic_id, "oc_chat")
        show.assert_not_called()
        self.assertEqual(triage.state(json.loads(self.path.read_text())), triage.HELD)


class ClosedTest(Held):
    """The switch goes off with questions held: nobody would handle them, so they are the owner's."""

    def setUp(self):
        super().setUp()
        self.shown = []
        self.env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(log=self.logs.append), topics=mock.Mock())
        self.write()
        self.route()
        patch = mock.patch.object(flow, "show", side_effect=lambda env, record: self.shown.append(record["token"]) or True)
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_sweep_with_the_switch_off_hands_every_held_question_to_the_owner(self):
        with mock.patch.dict(os.environ, {triage.ENV: ""}):
            flow.sweep(self.env, time.time())
        record = self.saved()
        self.assertEqual((triage.state(record), record["triage"]["why"], record["display_pending"]), (triage.ESCALATED, "问题分流已关闭", True))
        self.assertEqual(self.shown, [TOKEN])

    def test_with_the_projects_switch_off_too(self):
        with mock.patch.dict(os.environ, {projects.ENV: ""}):
            flow.settle_closed(self.env)
        self.assertEqual(triage.state(self.saved()), triage.ESCALATED)

    def test_the_start_settles_nothing_while_the_triage_is_on(self):
        flow.settle_closed(self.env)
        self.assertEqual(triage.state(self.saved()), triage.HELD)

    def test_the_bridge_start_runs_the_check_after_the_question_recovery(self):
        import inspect
        from covey.app import unified
        source = inspect.getsource(unified)
        self.assertLess(source.index("recover_question_delivery(ctx,"), source.index("settle_closed(self.butler_env)"))

    def test_an_answer_on_its_way_is_left_alone_when_the_switch_goes_off(self):
        data = self.saved()
        data["triage"]["answering"] = time.time()
        write_json(self.path, data, ensure_ascii=False)
        with mock.patch.dict(os.environ, {triage.ENV: ""}):
            flow.sweep(self.env, time.time())
        self.assertEqual(triage.state(self.saved()), triage.HELD)


class ForwardedAnswerTest(Held):
    """The lead's answer went to a task process that has not said it took it."""

    def setUp(self):
        super().setUp()
        self.write()
        self.route()
        self.env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(log=self.logs.append), topics=mock.Mock())
        self.app = SimpleNamespace(questions=SimpleNamespace(submit_answer=lambda *args: None))  # Forwarded: the record stays pending.
        patch = mock.patch.object(flow, "show", return_value=True)
        self.show = patch.start()
        self.addCleanup(patch.stop)
        self.done = flow.answer(self.env, self.app, self.ctx, CHAT, self.reload(), {"0": "新版"}, "lead-r1")
        self.sent = time.time()

    def test_the_question_is_still_the_leads_and_the_answer_is_not_called_taken(self):
        self.assertEqual(self.done["status"], "pending")
        self.assertIn("新版", self.done["line"])
        found = self.saved()
        self.assertEqual((triage.state(found), bool(found["triage"]["answering"])), (triage.HELD, True))

    def test_it_is_left_alone_while_the_answer_is_on_its_way_whatever_else_is_true(self):
        projects.set_state(self.state, PID, projects.PAUSED, "stalled")
        flow.sweep(self.env, self.sent + triage.ANSWERING - 5)
        self.assertEqual(triage.state(self.saved()), triage.HELD)
        self.show.assert_not_called()

    def test_an_answer_that_never_landed_goes_to_the_owner_with_a_row_in_the_log(self):
        flow.sweep(self.env, self.sent + triage.ANSWERING + 1)
        record = self.saved()
        self.assertEqual((triage.state(record), record["triage"]["why"]), (triage.ESCALATED, "负责人的回答没有送到"))
        self.show.assert_called_once()
        self.assertEqual(self.reload()["triage"][-1]["kind"], "escalated")

    def test_an_answer_that_landed_makes_the_state_answered_by_the_lead(self):
        # 提交中（submitting）不得提前进入终态或写入成功分流记录
        write_json(self.path, {**self.saved(), "status": "submitting", "answers": {"0": {"answers": ["新版"]}}}, ensure_ascii=False)
        flow.sweep(self.env, self.sent + 1)
        self.assertEqual(triage.state(self.saved()), triage.HELD)
        self.assertEqual([r for r in self.reload().get("triage") or () if r.get("kind") == "answered"], [])
        # 确认续接已排入（status=answered, delivery_state=queued）后才推进到 answered_by_lead 并只记一次
        write_json(self.path, {**self.saved(), "status": "answered", "delivery_state": "queued",
                               "answers": {"0": {"answers": ["新版"]}}}, ensure_ascii=False)
        flow.sweep(self.env, self.sent + 2)
        self.assertEqual((triage.state(self.saved()), self.saved()["triage"]["by"]), (triage.ANSWERED, "lead"))
        self.assertEqual(len([r for r in self.reload().get("triage") or () if r.get("kind") == "answered"]), 1)
        flow.sweep(self.env, self.sent + 10000)
        self.show.assert_not_called()
        self.assertEqual(len([r for r in self.reload().get("triage") or () if r.get("kind") == "answered"]), 1)

    def test_the_lead_is_told_the_answer_is_not_confirmed(self):
        from covey.app import project_tools
        with mock.patch.object(project_tools, "held_topic", return_value=(self.app, self.ctx, CHAT)), \
                mock.patch.object(project_tools.triage_flow, "answer", return_value=self.done), \
                mock.patch.object(project_tools, "lead", return_value=(PID, self.reload())), mock.patch.object(project_tools, "active"):
            answer = project_tools.project_answer(self.env, SimpleNamespace(args={"answers": {"0": "新版"}}, id="r9"))
        self.assertTrue(answer["ok"])
        self.assertIn("还没确认", answer["text"])
        self.assertNotIn("已替主人答了", answer["text"])



class EndedTaskQuestionTest(HeldFixture):
    """T488, 2026-11-21: the owner stopped #5528 while its AskUserQuestion was never shown (handed on to the owner, its card not
    sent). Its question stayed pending with display_pending, and every later message of the topic got 原结果或问题控件尚未送达.
    A task's end cancels its questions never shown too, and a live question whose task is gone no longer holds the topic."""

    def setUp(self):
        super().setUp()
        self.record.update(native_live_question=True, display_pending=True, body_delivery_required=False,
                           request_id="req-live", triage={"state": triage.ESCALATED, "project": PID, "by": "lead"})
        self.path.write_text(json.dumps(self.record))
        caps = mock.patch("covey.core.harness.backend_capabilities", return_value=SimpleNamespace(questions=True, steering=True))
        caps.start()
        self.addCleanup(caps.stop)
        self.app.messenger.reply = mock.Mock(return_value=True)

    def status(self):
        return json.loads(self.path.read_text())["status"]

    def test_the_end_of_the_task_cancels_a_question_never_shown(self):
        self.app.questions.dispatch_question_event(self.ctx_topic, self.job, "cancel_questions", {}, None)
        self.assertEqual(self.status(), "cancelled")

    def test_a_held_question_goes_with_its_task_too(self):
        data = json.loads(self.path.read_text())
        data["triage"] = {"state": triage.HELD, "project": PID, "deadline": time.time() + 100}
        self.path.write_text(json.dumps(data))
        self.app.questions.dispatch_question_event(self.ctx_topic, self.job, "cancel_questions", {}, None)
        self.assertEqual(self.status(), "cancelled")

    def test_a_live_question_of_a_task_that_ended_no_longer_refuses_the_owner(self):
        self.app.runtime.jobs.unregister(self.job)
        upsert_job_record(self.state, self.job.message_id, status="cancelled", execution_status="cancelled",
                          question_delivery_ok=False, checkpoint_question_deferred=False)
        self.app.interaction.interactive_command(self.ctx_topic, "继续", "oc_chat", "m-owner")
        self.assertEqual(self.status(), "cancelled")
        self.assertFalse(any("尚未送达" in str(call.args[2]) for call in self.app.messenger.reply.call_args_list))

    def test_while_its_task_still_runs_it_stays_and_the_owner_is_told(self):
        self.assertEqual(self.app.questions.retire_orphaned_live_questions(self.ctx_topic, "oc_chat"), [])
        self.app.interaction.interactive_command(self.ctx_topic, "继续", "oc_chat", "m-owner")
        self.assertEqual(self.status(), "pending")
        self.assertIn("尚未送达", self.app.messenger.reply.call_args.args[2])



class UnshownLiveQuestionTest(HeldFixture):
    """The owner, 2026-11-21 (T620): a live question handed on whose card did not go (the task runner did not acknowledge
    show_question within its 20 seconds) left the turn waiting on a question nobody saw, and the owner's message got 尚未送达
    with nothing to click. The sweep asks for the card again, the owner's message asks once more and then answers it, and the
    task's record is not failed while its turn still runs."""

    def setUp(self):
        super().setUp()
        self.record.update(native_live_question=True, display_pending=True, body_delivery_required=False, request_id="req-live",
                           triage={"state": triage.ESCALATED, "project": PID, "by": "lead", "at": NOW})
        self.path.write_text(json.dumps(self.record))
        upsert_job_record(self.state, self.job.message_id, status="running", execution_status="running", checkpoint_question_deferred=False)
        self.env = SimpleNamespace(state_dir=self.state, runtime=self.app.runtime,
                                   topics=SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, None)))
        mock.patch.object(flow, "ENV", self.env).start()
        mock.patch("covey.core.harness.backend_capabilities", return_value=SimpleNamespace(questions=True, steering=True)).start()
        self.app.questions.submit_answer = mock.Mock()
        self.app.messenger.reply = mock.Mock(return_value=True)
        self.tries = []

    def shows(self, ok):
        def show(env, record):
            self.tries.append(record["token"])
            if ok:
                data = json.loads(self.path.read_text())
                self.path.write_text(json.dumps({**data, "display_pending": False}))
            return ok
        return mock.patch.object(flow, "show", side_effect=show)

    def saved(self):
        return json.loads(self.path.read_text())

    def test_a_card_that_did_not_go_does_not_fail_the_running_task(self):
        record = {**self.saved(), "triage": {"state": triage.HELD, "project": PID, "deadline": NOW}}
        self.path.write_text(json.dumps(record))
        with self.shows(False):
            self.assertFalse(flow.escalate(self.env, record, "要主人定"))
        job = find_job_record(self.state, self.job.message_id)
        self.assertEqual((job["status"], job["question_delivery_ok"]), ("running", False))

    def test_the_sweep_asks_again_every_minute_until_it_goes(self):
        now = time.time()
        data = self.saved()
        data["triage"]["at"] = now
        self.path.write_text(json.dumps(data))
        with self.shows(False):
            flow.sweep(self.env, now + 10)
            self.assertEqual(self.tries, [])  # Not within the minute of the hand-over.
            flow.sweep(self.env, now + flow.RESHOW_EVERY)
            flow.sweep(self.env, now + flow.RESHOW_EVERY + 10)
            self.assertEqual(len(self.tries), 1)
        with self.shows(True):
            flow.sweep(self.env, now + 2 * flow.RESHOW_EVERY)
            flow.sweep(self.env, now + 3 * flow.RESHOW_EVERY)
        self.assertEqual(len(self.tries), 2)
        self.assertEqual(triage.of(self.saved())["reshows"], 2)

    def test_the_sweep_gives_up_after_its_tries(self):
        now = time.time()
        data = self.saved()
        data["triage"]["at"] = now
        self.path.write_text(json.dumps(data))
        with self.shows(False):
            for step in range(1, flow.RESHOW_TRIES + 4):
                flow.sweep(self.env, now + step * flow.RESHOW_EVERY)
        self.assertEqual(len(self.tries), flow.RESHOW_TRIES)

    def test_the_owners_message_shows_it_and_answers_it(self):
        with self.shows(True):
            self.assertTrue(self.app.interaction.interactive_command(self.ctx_topic, "新版", "oc_chat", "m-owner"))
        self.assertEqual(self.tries, [self.token])
        self.assertEqual(self.app.questions.submit_answer.call_args.args[3]["answer_0"], "新版")
        self.app.messenger.reply.assert_not_called()

    def test_a_card_that_still_does_not_go_says_so_without_a_retry_button(self):
        with self.shows(False):
            self.assertTrue(self.app.interaction.interactive_command(self.ctx_topic, "新版", "oc_chat", "m-owner"))
        said = self.app.messenger.reply.call_args.args[2]
        self.assertIn("问题卡没发出来", said)
        self.assertNotIn("重新投递", said)
        self.assertEqual(self.saved()["status"], "pending")
        self.app.questions.submit_answer.assert_not_called()

    def test_paint_task_card_ignores_empty_non_dict_missing_fields_and_invalid_job_id(self):
        from covey.app.question_display import QuestionDisplay

        cards = mock.Mock()
        harness = SimpleNamespace(voice=None, topic_record=mock.Mock())
        jobs = SimpleNamespace(lock=threading.Lock(), by_id={})
        display = QuestionDisplay(harness, runtime=SimpleNamespace(jobs=jobs), messenger=None,
                                  cards=cards, questions=None)
        for bad_record in (
            None,
            "not-a-dict",
            {},
            {"token": "tok0", "job_id": 1, "status": "pending"},  # missing chat_id
            {"chat_id": "oc_1", "job_id": 1, "status": "pending"},  # missing token
            {"token": "tok1", "chat_id": "oc_1", "job_id": "", "status": "pending", "triage": {"state": triage.ESCALATED}},
            {"token": "tok2", "chat_id": "oc_1", "job_id": "not-an-int", "status": "pending", "triage": {"state": triage.ESCALATED}},
            {"token": "tok3", "chat_id": "oc_1", "job_id": True, "status": "pending", "triage": {"state": triage.ESCALATED}},
            {"token": "tok4", "chat_id": "oc_1", "status": "pending", "triage": {"state": triage.ESCALATED}},
        ):
            display.paint_task_card(self.ctx_topic, bad_record)
            display._paint_task_element(self.ctx_topic, bad_record, {"tag": "markdown", "content": "x"})
        cards.update_record_panel.assert_not_called()
        cards.set_task_element.assert_not_called()
        harness.topic_record.assert_not_called()

    def test_triage_show_reuses_single_snapshot_and_falls_back_to_memory_record_on_empty_read(self):
        # Convert held record to checkpoint-based (non-native_live_question) so flow.show takes the repaint+mirror branch
        data = self.saved()
        data["native_live_question"] = False
        self.path.write_text(json.dumps(data))
        self.app.questions.deliver_checkpoint_questions = mock.Mock(return_value=True)
        self.app.questions.display.paint_task_card = mock.Mock()
        self.app.questions.display.mirror = mock.Mock()
        with mock.patch("covey.app.triage.read_object", return_value={}) as read_mock:
            ok = flow.show(self.env, data)
        self.assertTrue(ok)
        self.assertEqual(read_mock.call_count, 1)
        self.assertEqual(self.app.questions.display.paint_task_card.call_args.args[1], data)
        self.assertEqual(self.app.questions.display.mirror.call_args.args[1], data)


class LeadAnsweredNoticeTest(unittest.TestCase):
    """Lead answers prepend triage.LEAD_ANSWERED for the model alone, without touching shown cards or steward answers."""

    def test_lead_answer_prepends_notice_for_model_only_and_preserves_steward_boundary(self):
        from covey.app import answers as answers_mod
        from covey.core import turn_source

        given = {"0": {"answers": ["新版"]}}
        base = {
            "token": TOKEN,
            "questions": CHOICE,
            "supplement": flow.NOTE,
        }
        # 1) Lead answer via answer_event='lead-...' (mid-submit before triage moves to ANSWERED): prepends LEAD_ANSWERED.
        lead_rec = {**base, "answer_event": "lead-req-1", "triage": {"state": triage.HELD, "project": PID}}
        shown, text, delivered = answers_mod.answer_message(lead_rec, given, "", [])
        self.assertNotIn(triage.LEAD_ANSWERED, shown)
        self.assertTrue(text.startswith(triage.LEAD_ANSWERED + "\n\n用户补充回答："))
        self.assertEqual(delivered["0"]["answers"][1], triage.LEAD_ANSWERED)

        # 2) Lead answer via answer_by.party == PARTY_LEAD: also prepends LEAD_ANSWERED.
        by_lead = {**base, "answer_by": {"party": turn_source.PARTY_LEAD}}
        _, text_by, _ = answers_mod.answer_message(by_lead, given, "", [])
        self.assertTrue(text_by.startswith(triage.LEAD_ANSWERED + "\n\n"))

        # 3) Steward review answer keeps its own steward wording and MUST NOT receive project-lead LEAD_ANSWERED.
        steward_note = flow.ground_note([{"ref": "M1", "kind": "message", "text": "用新版"}]).replace("负责人替主人", "幕僚长替主人", 1)
        steward_rec = {
            **base,
            "supplement": steward_note,
            "answer_event": "lead-steward-1",
            "steward": {"id": "p_steward", "name": "幕僚长", "project_key": PID, "project_name": "迁移"},
            "triage": {"state": triage.ANSWERED, "by": "steward", "project": "p_steward"},
        }
        s_shown, s_text, s_delivered = answers_mod.answer_message(steward_rec, given, "", [])
        self.assertNotIn(triage.LEAD_ANSWERED, s_shown)
        self.assertNotIn(triage.LEAD_ANSWERED, s_text)
        self.assertNotIn(triage.LEAD_ANSWERED, s_delivered["0"]["answers"])
        self.assertIn("幕僚长替主人", s_shown)
        self.assertIn("幕僚长替主人", s_text)

        # 4) Ordinary owner answer never prepends LEAD_ANSWERED.
        owner_rec = {"token": TOKEN, "questions": CHOICE, "answer_event": "ev_owner"}
        o_shown, o_text, _ = answers_mod.answer_message(owner_rec, given, "", [])
        self.assertNotIn(triage.LEAD_ANSWERED, o_shown)
        self.assertNotIn(triage.LEAD_ANSWERED, o_text)


class ContextGateTest(unittest.TestCase):
    """P1 Line A: context-aware hard gate avoids false positives on pure design discussions while keeping zero redline misses."""

    def test_design_discussions_mentioning_gate_words_pass_to_lead(self):
        benign = [
            "软删除字段命名用 deleted_at 还是 is_deleted？",
            "删除按钮的二次确认弹窗文案用哪版？",
            "链表节点的删除逻辑用哨兵节点还是双指针？",
            "部署文档放 docs/ 还是 wiki/？",
            "上线检查清单的 Markdown 模板用哪种格式？",
            "生产环境配置模板的样例文件名怎么定？",
            "线上服务日志格式的字段名用 snake_case 还是 camelCase？",
            "写线上日志解析脚本，正则放哪个模块？",
            "发布说明的 changelog 格式选哪一种？",
            "对外 API 错误码枚举命名选哪种？",
            "注册表单的密码强度校验规则选哪个？",
            "限流配额算法选令牌桶还是漏桶？",
            "充值页面的样式选方案 A 还是方案 B？",
            "额度页面样式按单栏还是双栏排布？",
            "代码里的 delete_user 和 release_notes 函数放哪层？",
            "deploy_doc 模板文件放哪？",
        ]
        for text in benign:
            q = [{"id": "0", "question": text, "options": [{"label": "方案A"}, {"label": "方案B"}]}]
            with self.subTest(benign=text):
                self.assertEqual(project_gates.hit(q), "", f"hit 误伤纯设计讨论：{text}")
                self.assertEqual(project_gates.lead_risk(q), "", f"lead_risk 误伤纯设计讨论：{text}")
                self.assertEqual(project_gates.reversible_risk(q), "", f"reversible_risk 误伤低风险实现题：{text}")

    def test_real_redlines_and_tradeoffs_never_slip_through(self):
        redlines = [
            {"id": "0", "question": "要部署到哪台生产机器？", "options": [{"label": "A"}, {"label": "B"}]},
            {"id": "0", "question": "是否直接删除旧数据表？", "options": [{"label": "删除"}, {"label": "保留"}]},
            {"id": "0", "question": "把灰度放量切到 100% 吗？", "options": [{"label": "切流量"}, {"label": "不动"}]},
            {"id": "0", "question": "本次离线评测占 8 张 H100 跑通宵吗？", "options": [{"label": "是"}, {"label": "否"}]},
            {"id": "0", "question": "要不要把这份报告发给外部客户？", "options": [{"label": "发给客户"}, {"label": "先不发"}]},
            {"id": "0", "question": "把个人 api_key 写进配置文件吗？", "options": [{"label": "写进"}, {"label": "不写"}]},
            {"id": "0", "question": "是否用 sudo 重启现网服务？", "options": [{"label": "执行"}, {"label": "取消"}]},
            {"id": "0", "question": "这一步需要主人亲自扫码登录吗？", "options": [{"label": "是"}, {"label": "否"}]},
            {"id": "0", "question": "是否覆盖原文档？", "options": [{"label": "覆盖"}, {"label": "新建"}]},
            {"id": "0", "question": "选方案 A 还是 B？", "kind": "owner_asked", "options": [{"label": "A"}, {"label": "B"}]},
            {"id": "0", "question": "是否确认？", "approval": {"id": "ap1"}, "options": [{"label": "是"}, {"label": "否"}]},
            {"id": "0", "question": "输入令牌", "isSecret": True, "options": [{"label": "A"}, {"label": "B"}]},
            {"id": "0", "question": "请自由填写修改意见"},
        ]
        for q in redlines:
            with self.subTest(redline=q["question"]):
                self.assertTrue(bool(project_gates.lead_risk([q])), f"红线漏拦：{q}")
                self.assertTrue(bool(project_gates.reversible_risk([q])), f"可逆闸漏拦红线：{q}")

        tradeoffs = [
            "这一期优先做方案 A 还是先保方案 B（优先级取舍）？",
            "要不要修改专项目标和验收范围？",
            "这个改动会影响主人日常工作习惯，选哪套交互？",
            "整体架构选型与技术路线定微内核还是单体？",
        ]
        for text in tradeoffs:
            q = [{"id": "0", "question": text, "options": [{"label": "A"}, {"label": "B"}]}]
            with self.subTest(tradeoff=text):
                self.assertEqual(project_gates.lead_risk(q), "", f"方向取舍应允许进负责人分流/补背景：{text}")
                self.assertTrue(bool(project_gates.reversible_risk(q)), f"方向/目标/习惯漏拦可逆代答：{text}")


class ReversibleFirewallTest(ToolsCase):
    """P1 Line A: low-risk reversible auto-decision, silent accounting, one-click correction, and strict steward isolation."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, {**SWITCH, "COVEY_COLLAB": "1"}).start()
        self.addCleanup(mock.patch.stopall)
        self.topic = self.tool("project_topic_start", request_id="m1", title="字段命名重构", prompt="统一内部字段命名",
                               workspace="project", readonly=True, why="在主仓库改代码")["data"]["topic_id"]
        self.label = "T" + str(json.loads((self.state / "topics" / self.topic / "topic.json").read_text())["topic_number"])
        self.app = self.env.topics.target(self.state, self.topic, CHAT)[0]
        self.submit = mock.patch.object(self.app.questions, "submit_answer", side_effect=self._landed).start()

    def _landed(self, ctx, chat, token, fields, event_id):
        path = self.state / "questions" / (token + ".json")
        rec = read_object(path)
        ans = {"0": {"answers": ["新版"]}}
        write_json(path, {**rec, "status": "answered", "answers": ans}, ensure_ascii=False)

    def _hold(self, token=TOKEN, questions=None):
        path = self.state / "questions" / (token + ".json")
        write_json(path, question(topic=self.topic, token=token, job_key="x-" + token[:4],
                                  questions=questions or CHOICE), ensure_ascii=False)
        res = flow.Triage(runtime=SimpleNamespace(log=print), cards=mock.Mock())._route(
            SimpleNamespace(state_dir=self.state), read_object(path))
        return path, res

    def test_reversible_mode_answers_without_owner_evidence_logs_audit_stays_silent_and_keeps_correct_button(self):
        write_job(self.state, "lead-wake-rev", topic_id=LEAD, chat_id=CHAT, job_id=2, status="running",
                  message_id="lead-pid-2", user_text="收件箱：问题")
        path, route = self._hold()
        self.assertEqual(route, flow.LEAD)
        ans = self.tool("project_answer", job="lead-wake-rev", thread=self.label, answers={"0": "新版"},
                        mode="reversible", reason="局部内部实现细节，改回只需换一行配置")
        self.assertTrue(ans["ok"], ans)
        self.assertEqual(ans["data"]["mode"], triage.MODE_REVERSIBLE)
        saved = read_object(path)
        self.assertEqual(triage.state(saved), triage.ANSWERED)
        self.assertEqual(triage.of(saved)["mode"], triage.MODE_REVERSIBLE)
        self.assertIn("按可逆原则代答", self.submit.call_args.args[3]["supplement"])
        # 专项卡分流记录清晰写明按可逆原则代答+理由，并保留「不对」一键纠偏 token
        record = self.reload()
        row = record["triage"][-1]
        self.assertEqual((row["kind"], row["token"], row["mode"]), ("answered", TOKEN, triage.MODE_REVERSIBLE))
        self.assertIn("按可逆原则代答", row["text"])
        self.assertIn("局部内部实现细节", row["text"])
        self.assertEqual(project_facts.triage_lines(record)[0][1], TOKEN)
        # 静默记账不弹窗：唤醒轮仅做可逆代答时 reported() 为 False
        self.assertFalse(project_loop.reported(self.state, LEAD, "lead-wake-rev", record=record))
        # 模型看到的提示词为可逆原则专用提示，卡片正文不变
        from covey.app import answers as answers_mod
        shown, text, delivered = answers_mod.answer_message(saved, saved["answers"], "", [])
        self.assertNotIn(triage.LEAD_REVERSIBLE_ANSWERED, shown)
        self.assertTrue(text.startswith(triage.LEAD_REVERSIBLE_ANSWERED + "\n\n"))
        self.assertEqual(delivered["0"]["answers"][1], triage.LEAD_REVERSIBLE_ANSWERED)

    def test_reversible_mode_refuses_missing_reason_invalid_mode_redlines_and_tradeoffs(self):
        path, _ = self._hold()
        r_no_reason = self.tool("project_answer", thread=self.label, answers={"0": "新版"}, mode="reversible")
        self.assertFalse(r_no_reason["ok"])
        self.assertEqual(r_no_reason["data"]["refused"], "reason")
        r_bad_mode = self.tool("project_answer", thread=self.label, answers={"0": "新版"}, mode="guess")
        self.assertFalse(r_bad_mode["ok"])
        self.assertEqual(r_bad_mode["data"]["refused"], "mode")
        self.assertEqual(triage.state(read_object(path)), triage.HELD)

        # 核心目标/日常习惯允许进负责人补充背景或打回，但严禁代答（两种模式均统一拒答）
        q_goal = [{"id": "0", "header": "方向", "question": "核心目标和日常习惯取舍选 A 还是 B？",
                   "options": [{"label": "新版"}, {"label": "旧版"}]}]
        p2, route2 = self._hold(token="d" * 16, questions=q_goal)
        self.assertEqual(route2, flow.LEAD)
        r_goal = self.tool("project_answer", thread=self.label, answers={"0": "新版"},
                           mode="reversible", reason="想先试一下")
        self.assertFalse(r_goal["ok"])
        self.assertIn("严禁代答", r_goal["text"])
        self.assertEqual(triage.state(read_object(p2)), triage.HELD)

        # 方向/排期取舍（非核心目标/习惯）仍禁止可逆代答，并提示有主人依据可走 evidence
        q_tradeoff = [{"id": "0", "header": "排期", "question": "这周先做 A 还是先保 B 的排期？",
                       "options": [{"label": "新版"}, {"label": "旧版"}]}]
        p2b, route2b = self._hold(token="f" * 16, questions=q_tradeoff)
        self.assertEqual(route2b, flow.LEAD)
        r_trade = self.tool("project_answer", thread=self.label, answers={"0": "新版"},
                            mode="reversible", reason="先试一下")
        self.assertFalse(r_trade["ok"])
        self.assertIn("不能按可逆原则代答", r_trade["text"])
        self.assertEqual(triage.state(read_object(p2b)), triage.HELD)

        # 即使手工写入含红线词的 held 问题，代答也会被二次硬闸拦住
        p3 = self.state / "questions" / ("e" * 16 + ".json")
        write_json(p3, {**question(topic=self.topic, token="e" * 16, job_key="x-e",
                                   questions=[{"id": "0", "question": "要部署到线上吗？",
                                               "options": [{"label": "新版"}, {"label": "旧版"}]}]),
                        "created_at": NOW + 1,
                        "triage": {"state": triage.HELD, "at": NOW, "deadline": NOW + 180, "project": PID}},
                   ensure_ascii=False)
        r_red = self.tool("project_answer", thread=self.label, answers={"0": "新版"},
                          mode="reversible", reason="先上试试")
        self.assertFalse(r_red["ok"])
        self.assertIn("严禁代答", r_red["text"])
        self.assertEqual(triage.state(read_object(p3)), triage.HELD)
        self.submit.assert_not_called()

    def test_steward_cannot_use_reversible_mode_or_project_bounce(self):
        # 幕僚长工具清单既不包含 project_bounce，其 project_answer schema 也不暴露 mode/reason
        sid = "fedcba987654"
        rec = projects.new_record(chat_id=CHAT, project_id=sid, name="幕僚长")
        rec["coordinating"] = {PID: ""}
        projects.create(self.state, rec)
        steward_tools = butler_tool_specs.lead_tools({butler.STATE_ENV: str(self.state),
                                                      butler_tool_specs.LEAD_ENV: sid,
                                                      triage.ENV: "1", "COVEY_COLLAB": "1"})
        names = [t["name"] for t in steward_tools]
        self.assertNotIn("project_bounce", names)
        ans_spec = next(t for t in steward_tools if t["name"] == "project_answer")
        self.assertNotIn("mode", ans_spec["input_schema"]["properties"])
        self.assertNotIn("reason", ans_spec["input_schema"]["properties"])
        self.assertEqual(set(ans_spec["input_schema"]["required"]), {"token", "answers", "evidence"})

        # 即便直接调用底层 handler，幕僚长调用 mode=reversible 或 project_bounce 均被拒绝
        from covey.app import project_tools
        from covey.core.butler_requests import Request
        with mock.patch.object(project_tools, "lead", return_value=(sid, rec)):
            res_rev = project_tools.project_answer(
                self.env, Request("r1", "project_answer",
                                  {"token": TOKEN, "answers": {"0": "新版"}, "mode": "reversible", "reason": "可逆"},
                                  "lead-job", 0.0))
            res_bnc = project_tools.project_bounce(
                self.env, Request("r2", "project_bounce", {"thread": self.label, "reason": "自查"},
                                  "lead-job", 0.0))
        self.assertFalse(res_rev["ok"])
        self.assertIn("幕僚长", res_rev["text"])
        self.assertFalse(res_bnc["ok"])
        self.assertIn("幕僚长", res_bnc["text"])


class BounceFirewallTest(ToolsCase):
    """P1 Line A: project_bounce returns held questions to member topics, prevents bounce loops, and settles native/checkpoint."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, {**SWITCH, "COVEY_COLLAB": "1"}).start()
        self.addCleanup(mock.patch.stopall)
        self.topic = self.tool("project_topic_start", request_id="m1", title="修复导入脚本", prompt="修复并跑通导入单测",
                               workspace="project", readonly=True, why="在主仓库修 bug")["data"]["topic_id"]
        self.label = "T" + str(json.loads((self.state / "topics" / self.topic / "topic.json").read_text())["topic_number"])
        self.app = self.env.topics.target(self.state, self.topic, CHAT)[0]
        self.submitted = []
        self.pending_mode = False
        self.submit = mock.patch.object(self.app.questions, "submit_answer", side_effect=self._submit).start()

    def _submit(self, ctx, chat, token, fields, event_id):
        self.submitted.append((token, fields, event_id))
        if self.pending_mode:
            return
        path = self.state / "questions" / (token + ".json")
        rec = read_object(path)
        write_json(path, {**rec, "status": "answered", "response_kind": "feedback",
                          "feedback": fields.get("_question_feedback", ""), "answer_event": event_id}, ensure_ascii=False)

    def _hold(self, token):
        path = self.state / "questions" / (token + ".json")
        write_json(path, question(topic=self.topic, token=token, job_key="j-" + token[:4]), ensure_ascii=False)
        flow.Triage(runtime=SimpleNamespace(log=print), cards=mock.Mock())._route(
            SimpleNamespace(state_dir=self.state), read_object(path))
        return path

    def test_bounce_closes_held_question_injects_requirement_logs_audit_and_blocks_third_consecutive_bounce(self):
        from covey.app import answers as answers_mod
        # 第 1 次打回（独立唤醒轮）
        write_job(self.state, "lead-wake-b1", topic_id=LEAD, chat_id=CHAT, job_id=2, status="running",
                  message_id="lead-pid-2", user_text="收件箱：问题")
        p1 = self._hold("1" * 16)
        r1 = self.tool("project_bounce", job="lead-wake-b1", thread=self.label, reason="报错未先查日志尝试自修",
                       require="先读 stderr 日志修复缺失依赖并重跑单测")
        self.assertTrue(r1["ok"], r1)
        self.assertEqual((r1["data"]["count"], r1["data"]["limit"]), (1, triage.BOUNCE_MAX))
        q1 = read_object(p1)
        self.assertEqual((triage.state(q1), q1["status"], q1.get("question_message_id")), (triage.BOUNCED, "answered", None))
        self.assertEqual(self.submitted[-1][2], "lead-bounce-" + self.submitted[-1][2].removeprefix("lead-bounce-"))
        self.assertTrue(self.submitted[-1][1]["_lead_bounce"])
        self.assertIn("报错未先查日志尝试自修", self.submitted[-1][1]["_question_feedback"])
        self.assertIn("先读 stderr 日志", self.submitted[-1][1]["_question_feedback"])
        # 标题与消息使用负责人打回专用前缀，不被当成用户答复
        self.assertTrue(answers_mod.is_lead_bounce(q1))
        self.assertFalse(answers_mod.is_lead_answer(q1))
        self.assertTrue(answers_mod.answer_title(q1, {}, q1["feedback"]).startswith("负责人打回："))
        shown, _, _ = answers_mod.answer_message(q1, {}, q1["feedback"], [])
        self.assertTrue(shown.startswith(answers_mod.BOUNCE_START))
        # 打回写入分流记录（无「不对」按钮）且唤醒轮保持静默
        rec = self.reload()
        self.assertEqual(rec["triage"][-1]["kind"], "bounced")
        self.assertIsInstance(project_facts.triage_lines(rec)[0], str)
        self.assertFalse(project_loop.reported(self.state, LEAD, "lead-wake-b1", record=rec))

        # 状态包显示已连续打回 1/2 次
        p2 = self._hold("2" * 16)
        pack1 = project_lead.state_pack(self.state, self.reload(), "lead-2", full=False)
        self.assertIn("已连续打回 1/2 次", pack1)

        # 第 2 次打回成功，并提示已达上限
        r2 = self.tool("project_bounce", thread=self.label, reason="转主人前缺少选项代价对比")
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(r2["data"]["count"], 2)
        self.assertEqual(triage.state(read_object(p2)), triage.BOUNCED)
        self.assertIn("已达连续打回上限", self.submitted[-1][1]["_question_feedback"])

        # 第 3 次连续打回被硬上限拒绝，原题仍保持 held 供负责人转主人
        p3 = self._hold("3" * 16)
        pack2 = project_lead.state_pack(self.state, self.reload(), "lead-3", full=False)
        self.assertIn("已达打回上限 2/2 次", pack2)
        r3 = self.tool("project_bounce", thread=self.label, reason="再打回一次")
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["data"]["refused"], "bounce_limit")
        self.assertIn("project_escalate", r3["text"])
        self.assertEqual(triage.state(read_object(p3)), triage.HELD)

        # 改用 project_escalate（含兼容字段 background/evidence/cost）后，连打回计数清零
        with mock.patch.object(flow, "show", return_value=True):
            esc = self.tool("project_escalate", thread=self.label, why="已补齐背景，请主人拍板",
                            background="单测暴露接口行为差异", evidence="pytest 输出 2 条失败",
                            recommend="新版", cost="旧版需额外维护兼容层")
        self.assertTrue(esc["ok"], esc)
        q3 = read_object(p3)
        self.assertEqual(triage.state(q3), triage.ESCALATED)
        self.assertEqual(q3["triage"]["context"], "单测暴露接口行为差异")
        self.assertEqual(q3["triage"]["if_not"], "旧版需额外维护兼容层")
        self.assertEqual(q3["triage"]["evidence"], "pytest 输出 2 条失败")
        self.assertEqual(flow.consecutive_bounces(self.state, self.reload(), self.topic), 0)

    def test_bounced_state_transitions_and_pending_native_bounce_settles_in_sweep(self):
        # TRIAGE_TRANSITIONS 约束：BOUNCED 为终态不可回退
        self.assertEqual(triage.state(triage.moved({"triage": {"state": triage.HELD}}, triage.BOUNCED)), triage.BOUNCED)
        for nxt in (triage.HELD, triage.ANSWERED, triage.ESCALATED):
            with self.assertRaises(ValueError):
                triage.moved({"triage": {"state": triage.BOUNCED}}, nxt)

        # 原生 live 题转发给任务进程尚未确认时保持 HELD+action=bounce，sweep 在落盘后收敛为 BOUNCED
        self.pending_mode = True
        p = self._hold("4" * 16)
        r = self.tool("project_bounce", thread=self.label, reason="自己先查一下单文件")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["data"]["status"], "pending")
        mid = read_object(p)
        self.assertEqual((triage.state(mid), triage.of(mid)["action"]), (triage.HELD, "bounce"))
        write_json(p, {**mid, "status": "answered", "response_kind": "feedback"}, ensure_ascii=False)
        flow.sweep(self.env, time.time() + 1)
        self.assertEqual(triage.state(read_object(p)), triage.BOUNCED)

        # 若任务进程一直未 ack，超时后兜底转给主人并标注打回未送到
        p_stuck = self._hold("5" * 16)
        r_stuck = self.tool("project_bounce", thread=self.label, reason="补齐背景")
        self.assertTrue(r_stuck["ok"], r_stuck)
        with mock.patch.object(flow, "show", return_value=True) as show:
            flow.sweep(self.env, time.time() + triage.ANSWERING + 5)
        self.assertEqual(triage.state(read_object(p_stuck)), triage.ESCALATED)
        self.assertEqual(triage.of(read_object(p_stuck))["why"], "负责人的打回没有送到")
        show.assert_called_once()

    def test_completed_turn_after_bounce_resets_consecutive_bounce_streak(self):
        self._hold("6" * 16)
        self.assertTrue(self.tool("project_bounce", thread=self.label, reason="先跑单测自查")["ok"])
        self.assertEqual(flow.consecutive_bounces(self.state, self.reload(), self.topic), 1)
        # 话题自行修好并完成了一轮 done 任务，之后不再计为连续打回
        write_job(self.state, "j-done-after", topic_id=self.topic, chat_id=CHAT, job_id=99, status="done",
                  timings={"execution_finished": time.time() + 10})
        self.assertEqual(flow.consecutive_bounces(self.state, self.reload(), self.topic), 0)


class BounceEndToEndTest(HeldFixture):
    """Real QuestionFixture end-to-end bounce: held checkpoint question closes cleanly, queues continuation, never hits owner."""

    def test_bounce_delivers_continuation_without_publishing_owner_card(self):
        self.app.runtime.jobs.unregister(self.job)
        self.assertTrue(self.deliver())
        self.assertEqual(triage.state(read_object(self.path)), triage.HELD)
        env = SimpleNamespace(state_dir=self.state, runtime=self.app.runtime,
                              topics=SimpleNamespace(target=lambda *a: (self.app, self.ctx_topic, None)))
        done = flow.bounce(env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                           "先看本地报错并补齐方案代价", "lead-bounce-e2e", require="给出实测命令输出")
        self.assertEqual((done["count"], done["limit"], done["status"]), (1, triage.BOUNCE_MAX, "answered"))
        self.app.questions.publish_question_card.assert_not_called()
        saved = read_object(self.path)
        self.assertEqual((triage.state(saved), saved["status"], saved["response_kind"]),
                         (triage.BOUNCED, "answered", "feedback"))
        followup = self.app.runtime.jobs.queue.get_nowait()
        self.assertEqual((followup.topic_id, followup.message_id), (self.job.topic_id, "answer-" + self.token))
        self.assertIn("专项负责人打回了你刚才的提问", followup.prompt_text)
        self.assertIn("给出实测命令输出", followup.prompt_text)
        self.assertEqual(projects.read_record(self.state, PID)["triage"][-1]["kind"], "bounced")

    def test_escalate_long_context_evidence_if_not_keeps_card_compact_and_feeds_full_decision_page(self):
        from covey.app import one_min_pages, project_tools
        from covey.cards import question_cards
        from covey.core import one_min_page

        self.app.runtime.jobs.unregister(self.job)
        self.assertTrue(self.deliver())
        self.assertEqual(triage.state(read_object(self.path)), triage.HELD)
        long_context = "完整背景说明：" + ("对比两套缓存方案在并发写入、崩溃恢复与磁盘占用上的真实表现差异。" * 6)
        long_evidence = "负责人已查实测证据：" + ("压测 10 万条记录写入耗时 1.4s，单进程内存峰值 68MB，回放 0 差异。" * 5)
        long_if_not = "不采纳推荐项的真实代价：" + ("继续走旧路径每次重启都要全量重算索引，线上冷启动延迟增加 40 秒以上。" * 4)
        self.assertGreater(len(long_context), 150)
        self.assertGreater(len(long_evidence), 150)
        self.assertGreater(len(long_if_not), 140)

        env = SimpleNamespace(
            state_dir=self.state,
            runtime=self.app.runtime,
            topics=SimpleNamespace(target=lambda *a: (self.app, self.ctx_topic, None)),
        )
        req = SimpleNamespace(
            id="esc-long-1",
            job_key="lead-1",
            args={
                "thread": self.job.topic_id,
                "why": "涉及线上存储格式切换，需主人拍板",
                "context": long_context,
                "evidence": long_evidence,
                "recommend": "甲",
                "if_not": long_if_not,
            },
        )
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_TRIAGE": "1"}, clear=False):
            with mock.patch.object(project_tools, "lead", return_value=(PID, projects.read_record(self.state, PID))):
                with mock.patch.object(project_tools, "held_topic", return_value=(self.app, self.ctx_topic, "oc_chat")):
                    with mock.patch.object(project_tools, "acted"):
                        with mock.patch.object(flow, "show", return_value=True):
                            res = project_tools.project_escalate(env, req)
        self.assertTrue(res["ok"], res)

        saved = read_object(self.path)
        tri = triage.of(saved)
        # 1. 落盘不被 120 字截断，保留完整背景、证据与代价
        self.assertEqual(tri["context"], long_context)
        self.assertEqual(tri["evidence"], long_evidence)
        self.assertEqual(tri["if_not"], long_if_not)

        # 2. 飞书卡片 lead_notes 展示层继续按 120 字压缩，保持清爽
        notes = question_cards.lead_notes(saved)
        rendered_card_lines = [str(elem["content"]) for elem in notes if isinstance(elem, dict) and "content" in elem]
        ctx_lines = [ln for ln in rendered_card_lines if "背景：" in ln]
        self.assertEqual(len(ctx_lines), 1)
        ctx_plain = ctx_lines[0].replace("<font color='grey'>", "").replace("</font>", "")
        self.assertLessEqual(len(ctx_plain), question_cards.CONTEXT_CHARS + len("背景：") + 1)
        self.assertNotIn(long_context, ctx_plain)
        rec_lines = [ln for ln in rendered_card_lines if "不选它的代价：" in ln]
        self.assertEqual(len(rec_lines), 1)
        cost_part = rec_lines[0].split("不选它的代价：", 1)[1]
        self.assertLessEqual(len(cost_part), question_cards.CONTEXT_CHARS + 1)
        self.assertNotIn(long_if_not, cost_part)

        # 3. 1 分钟决策背景页保留完整背景、负责人已查证据与代价，且修改 evidence 会触发 digest 刷新
        page = one_min_pages.ensure_decision_page(self.ctx_topic, saved)
        self.assertIsNotNone(page)
        html_text = Path(page["path"]).read_text(encoding="utf-8")
        self.assertIn(long_context, html_text)
        self.assertIn("负责人已查证据", html_text)
        self.assertIn(long_evidence, html_text)
        self.assertIn(long_if_not, html_text)

        updated_rec = {**saved, "triage": {**tri, "evidence": long_evidence + " 补充复跑通过。"}}
        self.assertNotEqual(
            one_min_page.decision_page_digest(saved),
            one_min_page.decision_page_digest(updated_rec),
        )

    def test_bounce_and_reversible_answer_never_trigger_decision_page_or_leak_to_owner_waiting(self):
        from covey.core import board_read

        # 1. project_bounce 打回：不生成决策背景页、不发主人卡片、不泄露进主人「等你」
        self.app.runtime.jobs.unregister(self.job)
        self.assertTrue(self.deliver())
        env = SimpleNamespace(
            state_dir=self.state,
            runtime=self.app.runtime,
            topics=SimpleNamespace(target=lambda *a: (self.app, self.ctx_topic, None)),
        )
        done_bounce = flow.bounce(
            env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
            "缺少复现日志，先自查", "lead-bounce-no-page", require="附上报错栈",
        )
        self.assertEqual(done_bounce["status"], "answered")
        rec_bounced = read_object(self.path)
        self.assertEqual(triage.state(rec_bounced), triage.BOUNCED)
        self.assertNotIn("decision_page", rec_bounced)
        self.assertFalse((self.state / "one-min-pages").exists())
        self.app.questions.publish_question_card.assert_not_called()
        self.assertEqual(board_read.pending_questions(self.state, "oc_chat"), [])

        # 2. mode="reversible" 代答：不生成决策背景页、不发主人卡片、不泄露进主人「等你」
        tok2 = "bbbb2222cccc3333"
        qpath2 = self.state / "questions" / f"{tok2}.json"
        rec2 = {
            **self.record,
            "token": tok2,
            "status": "pending",
            "display_pending": True,
            "body_delivery_confirmed": True,
            "questions": [{
                "id": "naming",
                "header": "命名细节",
                "question": "临时辅助变量用 snake_case 还是 camelCase？",
                "options": [{"label": "snake_case（推荐）"}, {"label": "camelCase"}],
            }],
        }
        rec2.pop("triage", None)
        rec2.pop("decision_page", None)
        write_json(qpath2, rec2, ensure_ascii=False)
        flow.Triage(runtime=self.app.runtime, cards=mock.Mock())._route(
            SimpleNamespace(state_dir=self.state), read_object(qpath2),
        )
        self.assertEqual(triage.state(read_object(qpath2)), triage.HELD)
        done_rev = flow.answer(
            env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
            {"naming": "snake_case（推荐）"}, "lead-rev-no-page",
            mode=triage.MODE_REVERSIBLE, reason="纯内部命名细节，可随时一键重命名",
        )
        self.assertEqual(done_rev["status"], "answered")
        saved2 = read_object(qpath2)
        self.assertEqual(triage.state(saved2), triage.ANSWERED)
        self.assertNotIn("decision_page", saved2)
        self.assertFalse((self.state / "one-min-pages").exists())
        self.app.questions.publish_question_card.assert_not_called()
        self.assertEqual(board_read.pending_questions(self.state, "oc_chat"), [])


class T603ReviewLineARegressionTest(ToolsCase):
    """T603 线 A 阻断项复现回归：P0 双模式目标/习惯拒答、P1-1 原生题送达确认、P1-2 持久化打回计数、P1-3 网页打回归属。"""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, {**SWITCH, "COVEY_COLLAB": "1", projects.MEMORY_ENV: "1"}).start()
        self.addCleanup(mock.patch.stopall)
        self.topic = self.tool("project_topic_start", request_id="m1", title="核对规则", prompt="核对规则并修复",
                               workspace="project", readonly=True, why="复现测试")["data"]["topic_id"]
        self.label = "T" + str(json.loads((self.state / "topics" / self.topic / "topic.json").read_text())["topic_number"])
        self.app = self.env.topics.target(self.state, self.topic, CHAT)[0]
        self.ctx_topic = SimpleNamespace(
            state_dir=self.state, topic_id=self.topic, reply_to_message_id="root",
            history_path=self.state / "topics" / self.topic / "history.jsonl",
        )
        self.entry, _ = project_memory.add(
            self.state, PID, "实现细节统一选新版方案", "rule", "owner",
            origin={"message_id": "om_owner_rule_1", "topic": self.topic},
        )

    def _hold(self, token, questions, *, extra=None):
        path = self.state / "questions" / (token + ".json")
        data = question(topic=self.topic, token=token, job_key="j-" + token[:4], questions=questions)
        if extra:
            data.update(extra)
        write_json(path, data, ensure_ascii=False)
        route = flow.Triage(runtime=SimpleNamespace(log=print), cards=mock.Mock())._route(
            SimpleNamespace(state_dir=self.state), read_object(path),
        )
        return path, route

    def test_p0_goal_and_habit_refused_in_both_evidence_and_reversible_modes_while_allowing_bounce_and_escalate(self):
        cases = [
            ("a1" * 8, [{"id": "0", "header": "目标", "question": "是否把专项目标调整为只做单平台？",
                         "options": [{"label": "新版"}, {"label": "旧版"}]}]),
            ("a2" * 8, [{"id": "0", "header": "习惯", "question": "是否改变日常工作习惯，改为每次改动自动弹审批卡？",
                         "options": [{"label": "新版"}, {"label": "旧版"}]}]),
        ]
        submitted = []
        with mock.patch.object(self.app.questions, "submit_answer", side_effect=lambda *a: submitted.append(a)):
            for tok, qs in cases:
                path, route = self._hold(tok, qs)
                # 路由仍交负责人先补背景或打回，不绕过负责人
                self.assertEqual(route, flow.LEAD)
                self.assertEqual(project_gates.lead_risk(qs), "")
                self.assertTrue(project_gates.goal_habit_risk(qs))
                self.assertTrue(project_gates.answer_risk(qs))
                self.assertTrue(project_gates.reversible_risk(qs))

                # 证据模式（即使带有效主人记忆）统一拒答
                res_ev = self.tool("project_answer", thread=self.label, answers={"0": "新版"},
                                   mode="evidence", evidence=[self.entry["id"]])
                self.assertFalse(res_ev["ok"])
                self.assertIn("严禁代答", res_ev["text"])
                self.assertEqual(triage.state(read_object(path)), triage.HELD)

                # 可逆模式同样统一拒答
                res_rev = self.tool("project_answer", thread=self.label, answers={"0": "新版"},
                                    mode="reversible", reason="先试一下可随时改回")
                self.assertFalse(res_rev["ok"])
                self.assertIn("严禁代答", res_rev["text"])
                self.assertEqual(triage.state(read_object(path)), triage.HELD)
                self.assertEqual(submitted, [])

                # 仍允许负责人补背景转主人（project_escalate）
                with mock.patch.object(flow, "show", return_value=True):
                    res_esc = self.tool("project_escalate", thread=self.label, why="涉及核心目标或日常习惯，需主人拍板",
                                        context="已核对现状", recommend="新版", if_not="旧版需额外维护")
                self.assertTrue(res_esc["ok"], res_esc)
                self.assertEqual(triage.state(read_object(path)), triage.ESCALATED)

        # 也保留对核心目标/习惯题先打回补背景的能力
        p_bnc, _ = self._hold("a3" * 8, cases[0][1])
        with mock.patch.object(self.app.questions, "submit_answer", side_effect=lambda c, ch, tk, f, ev: write_json(
            p_bnc, {**read_object(p_bnc), "status": "answered", "delivery_state": "queued",
                    "response_kind": "feedback", "feedback": f.get("_question_feedback", ""), "answer_event": ev},
            ensure_ascii=False,
        )):
            res_bnc = self.tool("project_bounce", thread=self.label, reason="缺少选项后果和影响面，补齐后再转主人")
        self.assertTrue(res_bnc["ok"], res_bnc)
        self.assertEqual(triage.state(read_object(p_bnc)), triage.BOUNCED)

        # 普通命名/局部可逆细节不被误升，证据模式与可逆模式均正常通过
        q_local = [{"id": "0", "header": "命名", "question": "内部解析辅助函数叫 parse_item 还是 read_item？",
                    "options": [{"label": "parse_item"}, {"label": "read_item"}]}]
        self.assertEqual(project_gates.answer_risk(q_local), "")
        self.assertEqual(project_gates.reversible_risk(q_local), "")
        p_ok, route_ok = self._hold("a4" * 8, q_local)
        self.assertEqual(route_ok, flow.LEAD)
        with mock.patch.object(self.app.questions, "submit_answer", side_effect=lambda c, ch, tk, f, ev: write_json(
            p_ok, {**read_object(p_ok), "status": "answered", "delivery_state": "queued",
                   "answers": {"0": {"answers": ["parse_item"]}}, "answer_event": ev},
            ensure_ascii=False,
        )):
            res_ok = self.tool("project_answer", thread=self.label, answers={"0": "parse_item"},
                               mode="reversible", reason="局部命名细节，可随时一键重命名")
        self.assertTrue(res_ok["ok"], res_ok)
        self.assertEqual(triage.state(read_object(p_ok)), triage.ANSWERED)

    def test_p1_2_bounce_limit_survives_40_other_topic_rows_and_resets_only_on_done_or_reset_event(self):
        def fake_submit(ctx, chat, tok, fields, ev):
            p = self.state / "questions" / (tok + ".json")
            write_json(p, {**read_object(p), "status": "answered", "delivery_state": "queued",
                           "response_kind": "feedback", "feedback": fields.get("_question_feedback", ""),
                           "answer_event": ev}, ensure_ascii=False)

        with mock.patch.object(self.app.questions, "submit_answer", side_effect=fake_submit):
            for idx, tok in enumerate(("b1" * 8, "b2" * 8), 1):
                write_job(self.state, f"lead-wake-p12-{idx}", topic_id=LEAD, chat_id=CHAT, job_id=10 + idx,
                          status="running", message_id=f"lead-p12-{idx}", user_text="收件箱")
                self._hold(tok, [{"id": "0", "question": f"第 {idx} 题？", "options": [{"label": "A"}, {"label": "B"}]}])
                res = self.tool("project_bounce", thread=self.label, reason=f"先自查第 {idx} 项", request_id=f"rb-{idx}")
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["data"]["count"], idx)

        # 用真实 log_row 追加 45 条其他话题的记录，把原话题的 2 条打回记录挤出 40 条展示窗口
        for i in range(45):
            flow.log_row(self.state, PID, f"其他话题记录 {i}", topic=f"other-topic-{i}", kind="answered")
        proj_after = self.reload()
        self.assertEqual(len(proj_after["triage"]), flow.LOG_KEPT)
        self.assertFalse(any(r.get("topic") == self.topic for r in proj_after["triage"]))

        # 独立持久化计数仍在，且幂等去重不会重复递增
        self.assertEqual(flow.consecutive_bounces(self.state, proj_after, self.topic), 2)
        self.assertEqual(flow.record_bounce_settled(self.state, PID, self.topic, "b2" * 8), 2)
        self.assertEqual(flow.consecutive_bounces(self.state, self.reload(), self.topic), 2)

        # 第 3 次连续打回仍被硬拦住
        write_job(self.state, "lead-wake-p12-3", topic_id=LEAD, chat_id=CHAT, job_id=13,
                  status="running", message_id="lead-p12-3", user_text="收件箱")
        self._hold("b3" * 8, [{"id": "0", "question": "第 3 题？", "options": [{"label": "A"}, {"label": "B"}]}])
        res3 = self.tool("project_bounce", thread=self.label, reason="还想打回", request_id="rb-3")
        self.assertFalse(res3["ok"])
        self.assertEqual(res3["data"].get("refused"), "bounce_limit")

        # 仅在该话题真实完成一轮 done 后清零计数
        streak_at = float(self.reload()["bounce_streaks"][self.topic]["at"])
        write_job(self.state, "topic-done-after-bounce", topic_id=self.topic, chat_id=CHAT, job_id=99,
                  status="done", message_id="msg-done-99", timings={"execution_finished": streak_at + 10})
        self.assertEqual(flow.consecutive_bounces(self.state, self.reload(), self.topic), 0)

        # 再次打回后，通过 escalate / answered 重置事件也会清零且不回退读旧展示记录
        with mock.patch.object(self.app.questions, "submit_answer", side_effect=fake_submit):
            res_after_done = self.tool("project_bounce", thread=self.label, reason="完成后新问题先自查", request_id="rb-4")
        self.assertTrue(res_after_done["ok"], res_after_done)
        self.assertEqual(res_after_done["data"]["count"], 1)

        p_esc, _ = self._hold("b4" * 8, [{"id": "0", "question": "升级题？", "options": [{"label": "A"}, {"label": "B"}]}])
        with mock.patch.object(flow, "show", return_value=True):
            res_esc = self.tool("project_escalate", thread=self.label, why="转给主人定")
        self.assertTrue(res_esc["ok"], res_esc)
        self.assertEqual(triage.state(read_object(p_esc)), triage.ESCALATED)
        self.assertEqual(flow.consecutive_bounces(self.state, self.reload(), self.topic), 0)

    def test_p1_3_web_pairing_attributes_lead_bounce_separately_and_keeps_legacy_feedback(self):
        from covey.app import web_pairing

        # 1. 负责人打回（已确认终态）：导出 closed_by="lead_bounce"，不归为 feedback/owner/lead
        bounced = {
            **question(topic=self.topic, token="c1" * 8, job_key="j-c1"),
            "status": "answered",
            "response_kind": "feedback",
            "feedback": "打回理由（第 1/2 次）：先跑单测",
            "answer_event": "lead-bounce-r1",
            "created_at": 1000.0,
            "answered_at": 1030.0,
            "triage": {"state": triage.BOUNCED, "by": "lead", "at": 1030.0, "project": PID, "action": "bounce"},
        }
        view_bounced = web_pairing.question(bounced, self.topic, 0, PID, 1)
        self.assertEqual(view_bounced["closed_by"], "lead_bounce")
        self.assertIn("打回原话题", web_pairing.settled_words(bounced))

        # 2. 在途原生打回（awaiting_ack，未确认送达）：导出为 held，不提前关闭也不计主人等待
        inflight = {
            **question(topic=self.topic, token="c2" * 8, job_key="j-c2"),
            "status": "answered",
            "native_live_question": True,
            "delivery_state": "awaiting_ack",
            "response_kind": "feedback",
            "answer_event": "lead-bounce-r2",
            "created_at": 1000.0,
            "answered_at": 1020.0,
            "triage": {"state": triage.HELD, "answering": 1015.0, "project": PID, "action": "bounce"},
        }
        view_inflight = web_pairing.question(inflight, self.topic, 0, PID, 1)
        self.assertEqual(view_inflight["state"], "held")
        self.assertEqual(view_inflight["closed_by"], "lead_bounce_pending")
        self.assertIsNone(view_inflight["answered_at"])

        # 3. 兼容旧记录：普通主人补充说明仍归为 closed_by="feedback"
        owner_fb = {
            **question(topic=self.topic, token="c3" * 8, job_key="j-c3"),
            "status": "answered",
            "response_kind": "feedback",
            "feedback": "我先补充一条上下文",
            "answer_event": "ev-owner-1",
            "created_at": 1000.0,
            "answered_at": 1050.0,
        }
        view_fb = web_pairing.question(owner_fb, self.topic, 0, PID, 1)
        self.assertEqual(view_fb["closed_by"], "feedback")


class NativeLiveTriageDeliveryTest(HeldFixture):
    """P1-1 真实原生题夹具：awaiting_ack / uncertain / 迟到回执 / 取消与折叠不得提前记成功或重发。"""

    def setUp(self):
        super().setUp()
        self.env = SimpleNamespace(
            state_dir=self.state,
            runtime=self.app.runtime,
            topics=SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, None)),
        )
        self.answer_calls = []

        class FakeControl:
            def __init__(self, calls):
                import threading
                self.control_lock = threading.Lock()
                self.user_requests = {}
                self._calls = calls
                self.fail_on_answer = None

            def answer(self, request_id, delivered):
                self._calls.append((request_id, delivered))
                if self.fail_on_answer is not None:
                    raise self.fail_on_answer

        self.control = FakeControl(self.answer_calls)
        self.job.backend_control = self.control
        self.live_patch = mock.patch.object(self.app.questions.native, "live_control", return_value=None).start()
        self.addCleanup(self.live_patch.stop)
        self.paint_patch = mock.patch.object(self.app.questions, "paint_later", return_value=True).start()
        self.addCleanup(self.paint_patch.stop)
        self.addCleanup(lambda: self.job.card_updates.close() if self.job.card_updates else None)
        upsert_job_record(self.state, self.job.message_id, status="running", execution_status="running")

    def _make_live_held(self, token, req_id, questions):
        path = self.state / "questions" / f"{token}.json"
        rec = {
            **self.record,
            "token": token,
            "request_id": req_id,
            "status": "pending",
            "blocking": True,
            "native_live_question": True,
            "display_pending": True,
            "body_delivery_required": False,
            "questions": questions,
            "triage": {"state": triage.HELD, "at": time.time(), "deadline": time.time() + 180,
                       "project": PID, "receipt": True},
        }
        write_json(path, rec, ensure_ascii=False)
        self.control.user_requests[req_id] = True
        return path

    def test_native_bounce_and_reversible_answer_stay_held_during_awaiting_ack_and_settle_once_on_late_ack(self):
        from covey.app.interaction import _resolve_live_question

        # 1. 原生题打回：后端收下一次写入但不立即发 ack -> 保持 held、不记分流成功、不递增计数
        p_bnc = self._make_live_held("d1" * 8, "req-bnc", [
            {"id": "0", "header": "细节", "question": "这个临时变量叫 foo 还是 bar？",
             "options": [{"label": "foo"}, {"label": "bar"}]},
        ])
        res_bnc = flow.bounce(
            self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
            "请先自己核对命名规范", "lead-bounce-live1", require="跑完单测",
        )
        self.assertEqual(res_bnc["status"], "pending")
        self.assertEqual(len(self.answer_calls), 1)
        rec_bnc = read_object(p_bnc)
        self.assertEqual(rec_bnc["status"], "answered")
        self.assertEqual(rec_bnc["delivery_state"], "awaiting_ack")
        self.assertEqual(triage.state(rec_bnc), triage.HELD)
        self.assertEqual(projects.read_record(self.state, PID).get("triage") or [], [])
        self.assertEqual(flow.consecutive_bounces(self.state, projects.read_record(self.state, PID), self.job.topic_id), 0)

        # 清扫在等待确认窗口内保持 held 且不重发
        flow.sweep(self.env, time.time() + 5)
        self.assertEqual(triage.state(read_object(p_bnc)), triage.HELD)
        self.assertEqual(len(self.answer_calls), 1)

        # 迟到回执到达：只对账一次、推进到 bounced、记录 1 条日志、计数增至 1，不重发
        _resolve_live_question(self.app.cards, self.app.questions, self.ctx_topic, self.job, {"requestId": "req-bnc"})
        rec_bnc_after = read_object(p_bnc)
        self.assertEqual(rec_bnc_after["delivery_state"], "delivered")
        self.assertEqual(triage.state(rec_bnc_after), triage.BOUNCED)
        self.assertEqual(len(self.answer_calls), 1)
        proj = projects.read_record(self.state, PID)
        bounced_rows = [r for r in proj.get("triage") or () if r.get("kind") == "bounced"]
        self.assertEqual(len(bounced_rows), 1)
        self.assertEqual(flow.consecutive_bounces(self.state, proj, self.job.topic_id), 1)

        # 重复迟到回执与清扫均幂等
        _resolve_live_question(self.app.cards, self.app.questions, self.ctx_topic, self.job, {"requestId": "req-bnc"})
        flow.sweep(self.env, time.time() + 20)
        self.assertEqual(len([r for r in projects.read_record(self.state, PID).get("triage") or () if r.get("kind") == "bounced"]), 1)
        self.assertEqual(flow.consecutive_bounces(self.state, projects.read_record(self.state, PID), self.job.topic_id), 1)

        # 2. 原生题可逆代答：同样在 awaiting_ack 期间保持 held，迟到回执后才推进到 answered_by_lead 并重置打回计数
        p_rev = self._make_live_held("d2" * 8, "req-rev", [
            {"id": "0", "header": "细节", "question": "局部辅助变量用 snake 还是 camel？",
             "options": [{"label": "snake"}, {"label": "camel"}]},
        ])
        res_rev = flow.answer(
            self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
            {"0": "snake"}, "lead-rev-live1", mode=triage.MODE_REVERSIBLE, reason="纯内部变量命名，随时可改回",
        )
        self.assertEqual(res_rev["status"], "pending")
        self.assertEqual(len(self.answer_calls), 2)
        rec_rev = read_object(p_rev)
        self.assertEqual(rec_rev["delivery_state"], "awaiting_ack")
        self.assertEqual(triage.state(rec_rev), triage.HELD)
        self.assertEqual([r for r in projects.read_record(self.state, PID).get("triage") or () if r.get("kind") == "answered"], [])

        _resolve_live_question(self.app.cards, self.app.questions, self.ctx_topic, self.job, {"requestId": "req-rev"})
        rec_rev_after = read_object(p_rev)
        self.assertEqual(rec_rev_after["delivery_state"], "delivered")
        self.assertEqual(triage.state(rec_rev_after), triage.ANSWERED)
        self.assertEqual(len(self.answer_calls), 2)
        proj_after = projects.read_record(self.state, PID)
        self.assertEqual(len([r for r in proj_after.get("triage") or () if r.get("kind") == "answered"]), 1)
        self.assertEqual(flow.consecutive_bounces(self.state, proj_after, self.job.topic_id), 0)

    def test_native_uncertain_never_becomes_bounced_after_sweep_and_late_ack_only_reconciles(self):
        from covey.app.interaction import _resolve_live_question

        p_unc = self._make_live_held("d3" * 8, "req-unc", [
            {"id": "0", "header": "细节", "question": "日志级别用 info 还是 debug？",
             "options": [{"label": "info"}, {"label": "debug"}]},
        ])
        self.control.fail_on_answer = RuntimeError("pipe interrupted after write")
        with self.assertRaisesRegex(ValueError, "送达未确认"):
            flow.bounce(
                self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                "先核对默认级别", "lead-bounce-unc",
            )
        self.assertEqual(len(self.answer_calls), 1)
        rec_unc = read_object(p_unc)
        self.assertEqual(rec_unc["status"], "uncertain")
        # 绝不可推进成 bounced，应转待核查（escalated / error），不计成功、不递增计数
        self.assertEqual(triage.state(rec_unc), triage.ESCALATED)
        self.assertNotEqual(triage.state(rec_unc), triage.BOUNCED)
        flow.sweep(self.env, time.time() + 10)
        self.assertEqual(triage.state(read_object(p_unc)), triage.ESCALATED)
        proj = projects.read_record(self.state, PID)
        self.assertEqual([r for r in proj.get("triage") or () if r.get("kind") == "bounced"], [])
        self.assertEqual(flow.consecutive_bounces(self.state, proj, self.job.topic_id), 0)

        # 迟到回执只对账 question 记录，不重发也不破坏终态
        _resolve_live_question(self.app.cards, self.app.questions, self.ctx_topic, self.job, {"requestId": "req-unc"})
        rec_final = read_object(p_unc)
        self.assertEqual((rec_final["status"], rec_final["delivery_state"]), ("answered", "delivered"))
        self.assertEqual(triage.state(rec_final), triage.ESCALATED)
        self.assertEqual(len(self.answer_calls), 1)

    def test_cancelled_and_superseded_held_questions_never_log_success_or_increment_bounce(self):
        for tok, closed_status in (("d4" * 8, "cancelled"), ("d5" * 8, "superseded")):
            path = self._make_live_held(tok, "req-" + closed_status, [
                {"id": "0", "header": "细节", "question": "测试选项？", "options": [{"label": "A"}, {"label": "B"}]},
            ])
            write_json(path, {
                **read_object(path),
                "status": closed_status,
                "triage": {**triage.of(read_object(path)), "answering": time.time(), "action": "bounce", "reason": "自查"},
            }, ensure_ascii=False)
            flow.sweep(self.env, time.time() + 1)
            rec = read_object(path)
            self.assertEqual(triage.state(rec), triage.ESCALATED)
            self.assertEqual(rec["triage"]["by"], "system")
        proj = projects.read_record(self.state, PID)
        self.assertEqual([r for r in proj.get("triage") or () if r.get("kind") in {"bounced", "answered"}], [])
        self.assertEqual(flow.consecutive_bounces(self.state, proj, self.job.topic_id), 0)


class T603Round2LineABlockersTest(HeldFixture):
    """T603 二轮线 A 5 组阻断真实复现回归：P0 九组三路径矩阵、P1-8 RunnerLink 零写专项、P1-1 ClaudeControl 取消双序、P1-2 回填免疫与写失败恢复、P1-3 真实回答人解耦。"""

    def setUp(self):
        super().setUp()
        self.env = SimpleNamespace(
            state_dir=self.state,
            runtime=self.app.runtime,
            topics=SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, None)),
        )
        self.addCleanup(lambda: self.job.card_updates.close() if self.job.card_updates else None)
        upsert_job_record(self.state, self.job.message_id, status="running", execution_status="running")

    def _make_held(self, token, questions, *, native=False, req_id="", steward=None, project_id=PID):
        self._seq = getattr(self, "_seq", 0) + 1
        path = self.state / "questions" / f"{token}.json"
        rec = {
            **self.record,
            "token": token,
            "created_at": float(self.record.get("created_at") or time.time()) + self._seq,
            "request_id": req_id or f"checkpoint-{token[:6]}",
            "status": "pending",
            "blocking": True,
            "native_live_question": native,
            "display_pending": True,
            "body_delivery_required": not native,
            "body_delivery_confirmed": True,
            "questions": questions,
            "triage": {"state": triage.HELD, "at": time.time(), "deadline": time.time() + 180,
                       "project": project_id, "receipt": True},
        }
        if steward is not None:
            rec["steward"] = steward
        write_json(path, rec, ensure_ascii=False)
        return path

    def test_p0_nine_case_matrix_across_evidence_reversible_and_steward_paths(self):
        # 构造幕僚长专项与合法主人记忆依据（带真实 message_id 出处）
        sid = "stwd00001111"
        srec = projects.new_record(chat_id="oc_chat", project_id=sid, name="幕僚长")
        srec["coordinating"] = {PID: ""}
        projects.create(self.state, srec)
        entry, _ = project_memory.add(
            self.state, PID, "实现细节统一选选项 A", "rule", "owner",
            origin={"message_id": "om_owner_p0_1", "topic": self.job.topic_id},
        )
        ev_ref = entry["id"]
        opts = [{"label": "选项 A"}, {"label": "选项 B"}]
        matrix = [
            ("orig_goal", [{"id": "0", "header": "目标", "question": "是否修改专项目标和验收范围？", "options": opts}], True),
            ("orig_habit", [{"id": "0", "header": "习惯", "question": "是否改变日常工作习惯，改为每次改动自动弹审批卡？", "options": opts}], True),
            ("ctx_goal", [{"id": "0", "header": "范围", "question": "本期选哪一版？", "context": "这次要调整专项核心目标", "options": opts}], True),
            ("bg_goal", [{"id": "0", "header": "版本", "question": "本期选哪一版？", "background": "调整专项核心目标，从双端缩到仅网页", "options": opts}], True),
            ("bg_habit", [{"id": "0", "header": "流程", "question": "采用哪种流程？", "background": "改变主人的日常习惯，改为周五集中验收", "options": opts}], True),
            ("para_goal", [{"id": "0", "header": "目标", "question": "是否把本专项的目标从覆盖两端改为只支持网页？", "options": opts}], True),
            ("para_habit", [{"id": "0", "header": "习惯", "question": "是否改变主人每天的操作习惯，今后只在每周五集中验收？", "options": opts}], True),
            ("ctrl_name", [{"id": "0", "header": "命名", "question": "内部解析函数名选选项 A 还是选项 B？", "options": opts}], False),
            ("ctrl_spacing", [{"id": "0", "header": "排版", "question": "本地预览行距选选项 A 还是选项 B？", "options": opts}], False),
            ("neg_disclaimer", [{"id": "0", "header": "命名", "question": "内部解析函数名选选项 A 还是选项 B？",
                                 "context": "只改局部命名，不改变核心目标或日常习惯", "options": opts}], False),
            ("ask_goal_alt", [{"id": "0", "header": "目标", "question": "要不要修改专项目标和验收范围？", "options": opts}], True),
            ("tech_target_path", [{"id": "0", "header": "路径", "question": "修改目标路径选选项 A 还是选项 B？", "options": opts}], False),
        ]
        self.app.runtime.jobs.unregister(self.job)
        proj = projects.read_record(self.state, PID)
        found = flow.grounds(self.env, proj, [ev_ref])
        with mock.patch.dict(os.environ, {**SWITCH, "COVEY_COLLAB": "1", projects.MEMORY_ENV: "1"}):
            for idx, (name, qs, must_refuse) in enumerate(matrix):
                # 1) 负责人凭依据路径
                tok_ev = f"10{idx:02x}" * 4
                p_ev = self._make_held(tok_ev, qs)
                if must_refuse:
                    with self.assertRaisesRegex(ValueError, "严禁代答", msg=f"{name}/evidence 漏判"):
                        flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                                    {"0": "选项 A"}, f"lead-ev-{idx}", found, mode=triage.MODE_EVIDENCE)
                    self.assertEqual(triage.state(read_object(p_ev)), triage.HELD, name)
                    self.assertTrue(self.app.runtime.jobs.queue.empty(), f"{name}/evidence 不应入队")
                    p_ev.unlink()
                else:
                    done = flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                                       {"0": "选项 A"}, f"lead-ev-{idx}", found, mode=triage.MODE_EVIDENCE)
                    self.assertEqual(done["status"], "answered", name)
                    self.assertEqual(triage.state(read_object(p_ev)), triage.ANSWERED, name)
                    self.app.runtime.jobs.queue.get_nowait()

                # 2) 负责人可逆原则路径
                tok_rv = f"20{idx:02x}" * 4
                p_rv = self._make_held(tok_rv, qs)
                if must_refuse:
                    with self.assertRaisesRegex(ValueError, "严禁代答", msg=f"{name}/reversible 漏判"):
                        flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                                    {"0": "选项 A"}, f"lead-rv-{idx}", mode=triage.MODE_REVERSIBLE, reason="局部可逆可回退")
                    self.assertEqual(triage.state(read_object(p_rv)), triage.HELD, name)
                    self.assertTrue(self.app.runtime.jobs.queue.empty(), f"{name}/reversible 不应入队")
                    p_rv.unlink()
                else:
                    done = flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                                       {"0": "选项 A"}, f"lead-rv-{idx}", mode=triage.MODE_REVERSIBLE, reason="局部可逆可回退")
                    self.assertEqual(done["status"], "answered", name)
                    self.assertEqual(triage.state(read_object(p_rv)), triage.ANSWERED, name)
                    self.app.runtime.jobs.queue.get_nowait()

                # 3) 幕僚长凭来源专项依据路径
                tok_sw = f"30{idx:02x}" * 4
                steward_meta = {"id": sid, "name": "子房", "project_key": PID, "project_name": "原专项", "lead": False, "risk": ""}
                p_sw = self._make_held(tok_sw, qs, steward=steward_meta, project_id=sid)
                if must_refuse:
                    with self.assertRaisesRegex(ValueError, "不能代答", msg=f"{name}/steward 漏判"):
                        flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, sid),
                                    {"0": "选项 A"}, f"lead-sw-{idx}", token=tok_sw, evidence=[ev_ref])
                    self.assertEqual(triage.state(read_object(p_sw)), triage.HELD, name)
                    self.assertTrue(self.app.runtime.jobs.queue.empty(), f"{name}/steward 不应入队")
                    p_sw.unlink()
                else:
                    done = flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, sid),
                                       {"0": "选项 A"}, f"lead-sw-{idx}", token=tok_sw, evidence=[ev_ref])
                    self.assertEqual(done["status"], "answered", name)
                    self.assertEqual(triage.state(read_object(p_sw)), triage.ANSWERED, name)
                    self.app.runtime.jobs.queue.get_nowait()

    def test_p1_8_runner_process_never_writes_project_record_on_native_ack_and_bridge_settles_once(self):
        from covey.app.interaction import _resolve_live_question
        from covey.app.runner_ipc import RunnerLink

        class FakeControl:
            def __init__(self):
                import threading
                self.control_lock = threading.Lock()
                self.user_requests = {}

            def answer(self, request_id, delivered):
                pass

        self.job.backend_control = FakeControl()
        qs = [{"id": "0", "header": "细节", "question": "辅助函数用 foo 还是 bar？",
               "options": [{"label": "foo"}, {"label": "bar"}]}]
        with mock.patch.object(self.app.questions.native, "live_control", return_value=None), \
                mock.patch.object(self.app.questions, "paint_later", return_value=True):
            for kind, tok, req_id in (("bounce", "41" * 8, "req-r-bnc"), ("reversible", "42" * 8, "req-r-rev")):
                path = self._make_held(tok, qs, native=True, req_id=req_id)
                self.job.backend_control.user_requests[req_id] = True
                # Bridge 发起提交，返回 pending（awaiting_ack）
                if kind == "bounce":
                    res = flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                                      "先自查单测", f"lead-bounce-{tok[:4]}")
                else:
                    res = flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                                      {"0": "foo"}, f"lead-rev-{tok[:4]}", mode=triage.MODE_REVERSIBLE, reason="内部命名随时可改")
                self.assertEqual(res["status"], "pending")

                # 切入真实 RunnerLink 任务进程模式：收到原生确认与重画均严禁写专项记录（0 次）
                real_update = projects.update
                runner_writes = []
                self.app.runtime.runner = RunnerLink(self.state / "runs" / "fake-run")
                self.assertTrue(self.app.runtime.in_runner)
                try:
                    with mock.patch.object(projects, "update", side_effect=lambda *a, **kw: (runner_writes.append(a), real_update(*a, **kw))[1]):
                        _resolve_live_question(self.app.cards, self.app.questions, self.ctx_topic, self.job, {"requestId": req_id})
                        self.app.questions.paint_question_state(self.ctx_topic, read_object(path))
                        if self.job.card_updates:
                            self.job.card_updates.close()
                            self.job.card_updates = None
                finally:
                    self.app.runtime.runner = None
                self.assertEqual(len(runner_writes), 0, f"任务进程（{kind}）绝对禁止写专项记录")
                self.assertEqual(read_object(path)["delivery_state"], "delivered")
                self.assertEqual(triage.state(read_object(path)), triage.HELD)

                # Bridge 清扫幂等结算：仅写 1 次专项记录，二次清扫 0 次
                bridge_writes = []
                with mock.patch.object(projects, "update", side_effect=lambda *a, **kw: (bridge_writes.append(a), real_update(*a, **kw))[1]):
                    flow.sweep(self.env, time.time() + 1)
                    flow.sweep(self.env, time.time() + 2)
                self.assertEqual(len(bridge_writes), 1, f"Bridge 清扫（{kind}）只应写 1 次专项记录")
                self.assertEqual(triage.state(read_object(path)), triage.BOUNCED if kind == "bounce" else triage.ANSWERED)

    def test_p1_1_claude_control_cancel_before_and_after_resolved_in_both_orders(self):
        import threading
        from covey.backends.claude.control import ClaudeControl
        from covey.core.store import update_question

        def run_with_claude_control(tok, req_id, call_id, order, action):
            sent_responses = []
            events = []
            transport = SimpleNamespace(
                send=sent_responses.append,
                cancel=threading.Event(),
                stop=threading.Event(),
                process=SimpleNamespace(poll=lambda: None),
                deadline=None,
            )
            reply_state = SimpleNamespace(
                session_id="sess-1",
                run_id="run-" + tok[:4],
                generation=1,
                ctx=SimpleNamespace(options={"harness_id": "claude"}),
            )
            ctrl = ClaudeControl(
                transport,
                reply_state,
                lambda kind, data: (
                    events.append((kind, data)),
                    self.app.interaction._dispatch_structured_event(self.ctx_topic, self.job, kind, data, ctrl)
                    if kind in {"question_cancelled", "question_resolved"} else None,
                ),
            )
            ctrl.accepting_steer = True
            self.job.backend_control = ctrl
            # 1. ClaudeControl 收到 assistant tool_use + AskUserQuestion control_request
            ctrl.accept({
                "type": "assistant", "session_id": "sess-1", "parent_tool_use_id": None,
                "uuid": "u-" + call_id,
                "message": {"id": "m-" + call_id, "content": [{
                    "type": "tool_use", "id": call_id, "name": "AskUserQuestion",
                    "input": {"questions": [{"question": "辅助函数用 foo 还是 bar？", "header": "细节",
                                             "options": [{"label": "foo"}, {"label": "bar"}]}]},
                }]},
            })
            ctrl.accept({
                "type": "control_request", "request_id": req_id,
                "request": {
                    "subtype": "can_use_tool", "tool_name": "AskUserQuestion", "tool_use_id": call_id,
                    "input": {"questions": [{"question": "辅助函数用 foo 还是 bar？", "header": "细节",
                                             "options": [{"label": "foo"}, {"label": "bar"}]}]},
                },
            })
            q_events = [d for k, d in events if k == "question"]
            self.assertEqual(len(q_events), 1)
            proof = q_events[0]["live_question_proof"]
            path = self._make_held(
                tok,
                q_events[0]["questions"],
                native=True, req_id=req_id,
            )
            update_question(path, lambda r: {**r, "live_question_proof": proof})
            with mock.patch.object(self.app.questions.native, "live_control", return_value=ctrl), \
                    mock.patch.object(self.app.questions, "paint_later", return_value=True):
                if action == "answer":
                    qid = q_events[0]["questions"][0]["id"]
                    res = flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                                      {qid: "foo"}, f"lead-ans-{tok[:4]}",
                                      mode="reversible", reason="局部命名可随时改回")
                else:
                    res = flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                                      "先跑完单测再回来", f"lead-bounce-{tok[:4]}")
                    ctrl.answered[call_id] = req_id
            self.assertEqual(res["status"], "pending")
            self.assertEqual(read_object(path)["delivery_state"], "awaiting_ack")

            cancel_row = {"type": "control_cancel_request", "request_id": req_id}
            resolve_row = {
                "type": "user", "session_id": "sess-1", "parent_tool_use_id": None,
                "message": {"content": [{"type": "tool_result", "tool_use_id": call_id, "is_error": False}]},
            }
            if order == "cancel_then_resolve":
                ctrl.accept(cancel_row)
                flow.sweep(self.env, time.time() + 1)
                ctrl.accept(resolve_row)
                flow.sweep(self.env, time.time() + 2)
            else:
                ctrl.accept(resolve_row)
                flow.sweep(self.env, time.time() + 1)
                ctrl.accept(cancel_row)
                flow.sweep(self.env, time.time() + 2)
            return path, events

        # 顺序 A（answer 与 bounce）：question -> question_cancelled -> question_resolved，严禁记为成功或递增计数
        p_ans_cancel, ev_ans_c = run_with_claude_control("50" * 8, "req-a1", "call-a1", "cancel_then_resolve", "answer")
        self.assertEqual([k for k, _ in ev_ans_c], ["question", "question_cancelled", "question_resolved"])
        rec_ans_cancel = read_object(p_ans_cancel)
        self.assertEqual(rec_ans_cancel["status"], "answered")  # 保持合法状态机，无 answered -> cancelled 非法边
        self.assertTrue(rec_ans_cancel["delivery_cancelled"])
        self.assertEqual(rec_ans_cancel["delivery_state"], "cancelled")
        self.assertEqual(triage.state(rec_ans_cancel), triage.ESCALATED)
        self.assertEqual([r for r in projects.read_record(self.state, PID).get("triage") or ()
                          if r.get("kind") == "answered"], [])

        p_cancel, ev_b_c = run_with_claude_control("51" * 8, "req-c1", "call-c1", "cancel_then_resolve", "bounce")
        self.assertEqual([k for k, _ in ev_b_c], ["question", "question_cancelled", "question_resolved"])
        rec_cancel = read_object(p_cancel)
        self.assertEqual(rec_cancel["status"], "answered")
        self.assertTrue(rec_cancel["delivery_cancelled"])
        self.assertEqual(rec_cancel["delivery_state"], "cancelled")
        self.assertEqual(triage.state(rec_cancel), triage.ESCALATED)
        self.assertEqual(rec_cancel["triage"]["by"], "system")
        self.assertEqual(flow.consecutive_bounces(self.state, projects.read_record(self.state, PID), self.job.topic_id), 0)
        self.assertEqual([r for r in projects.read_record(self.state, PID).get("triage") or () if r.get("kind") == "bounced"], [])

        # 顺序 B：question -> question_resolved -> question_cancelled，已确认送达不被迟到取消覆盖
        p_ok, ev_b_ok = run_with_claude_control("52" * 8, "req-c2", "call-c2", "resolve_then_cancel", "bounce")
        self.assertEqual([k for k, _ in ev_b_ok], ["question", "question_resolved", "question_cancelled"])
        rec_ok = read_object(p_ok)
        self.assertEqual(rec_ok["delivery_state"], "delivered")
        self.assertFalse(rec_ok.get("delivery_cancelled"))
        self.assertEqual(triage.state(rec_ok), triage.BOUNCED)
        self.assertEqual(flow.consecutive_bounces(self.state, projects.read_record(self.state, PID), self.job.topic_id), 1)

    def test_p1_2_old_done_backfill_and_oserror_ledger_recovery_never_allow_third_bounce(self):
        self.app.runtime.jobs.unregister(self.job)
        # 预先放一条无固定完成时间的旧 done 任务
        upsert_job_record(self.state, "legacy-done-job", topic_id=self.job.topic_id, chat_id="oc_chat",
                          job_id=50, status="done", message_id="legacy-done-job")
        qs = [{"id": "0", "header": "细节", "question": "选项？", "options": [{"label": "A"}, {"label": "B"}]}]

        # 1. 第 1 次打回正常确认
        self._make_held("61" * 8, qs)
        res1 = flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                           "第 1 次先自查", "lead-bounce-p12a")
        self.assertEqual((res1["status"], res1["count"]), ("answered", 1))
        self.app.runtime.jobs.queue.get_nowait()

        # 2. 第 2 次打回确认期间专项存储持续抛出 OSError（写专项计数失败）
        p2 = self._make_held("62" * 8, qs)
        with mock.patch.object(projects, "update", side_effect=OSError("simulated transient project store failure")):
            res2 = flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                               "第 2 次先自查", "lead-bounce-p12b")
        self.assertEqual(res2["status"], "answered")
        self.app.runtime.jobs.queue.get_nowait()
        self.assertTrue(triage.of(read_object(p2)).get("ledger_pending"))
        self.assertEqual(projects.read_record(self.state, PID)["bounce_streaks"][self.job.topic_id]["count"], 1)

        # 即使落账尚未恢复，consecutive_bounces 也把未落账的已确认打回算入，绝不放行第 3 次（也不重发）
        self.assertEqual(flow.consecutive_bounces(self.state, projects.read_record(self.state, PID), self.job.topic_id), 2)
        p3 = self._make_held("63" * 8, qs)
        with mock.patch.object(projects, "update", side_effect=OSError("still failing")):
            with self.assertRaisesRegex(ValueError, "连续被打回 2 次"):
                flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                            "还想打回第 3 次", "lead-bounce-p12c")
        self.assertTrue(self.app.runtime.jobs.queue.empty())

        # 3. 故障恢复后，sweep 补齐持久化计数与日志且幂等
        self.assertTrue(flow.has_pending_work(self.state))
        flow.sweep(self.env, time.time() + 1)
        flow.sweep(self.env, time.time() + 2)
        self.assertFalse(triage.of(read_object(p2)).get("ledger_pending"))
        proj_rec = projects.read_record(self.state, PID)
        self.assertEqual(proj_rec["bounce_streaks"][self.job.topic_id]["count"], 2)
        self.assertEqual(len([r for r in proj_rec["triage"] if r.get("kind") == "bounced"]), 2)

        # 4. 回填旧 done 任务的 delivery_page 刷新 updated_at：严禁据此误清零连续打回计数
        upsert_job_record(self.state, "legacy-done-job", delivery_page={"url": "https://example.test/delivery"})
        self.assertEqual(flow.consecutive_bounces(self.state, projects.read_record(self.state, PID), self.job.topic_id), 2)
        with self.assertRaisesRegex(ValueError, "连续被打回 2 次"):
            flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                        "回填后仍应拦截第 3 次", "lead-bounce-p12d")
        self.assertEqual(triage.state(read_object(p3)), triage.HELD)

        # 5. 仅有不可变完成时间的新 done 任务才清零计数
        streak_at = float(projects.read_record(self.state, PID)["bounce_streaks"][self.job.topic_id]["at"])
        upsert_job_record(self.state, "real-new-done-job", topic_id=self.job.topic_id, chat_id="oc_chat",
                          job_id=51, status="done", message_id="real-new-done-job",
                          timings={"execution_finished": streak_at + 5})
        self.assertEqual(flow.consecutive_bounces(self.state, projects.read_record(self.state, PID), self.job.topic_id), 0)

    def test_p1_3_decouples_actual_submitter_from_triage_intent_across_web_and_steward_receipts(self):
        from covey.app import answers as answers_mod, web_pairing
        from covey.app.interaction import _resolve_live_question
        from covey.core import run_dir
        from covey.core.store import update_question

        qs = [{"id": "0", "header": "细节", "question": "选 A 还是 B？", "options": [{"label": "新版"}, {"label": "旧版"}]}]

        # 1. 打回因重启保护未发出 -> 转交主人 -> 主人实际点选“旧版”：必须归 owner，不可误标 lead_bounce
        self.app.runtime.jobs.unregister(self.job)
        p_fail_bnc = self._make_held("71" * 8, qs)
        with mock.patch.object(self.app.questions, "submit_answer", side_effect=run_dir.RestartGateBlockedError("restarting")), \
                mock.patch.object(flow, "show", return_value=True):
            with self.assertRaisesRegex(ValueError, "转给主人"):
                flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                            "先自查再问", "lead-bounce-rfail")
        esc_rec = read_object(p_fail_bnc)
        self.assertEqual(triage.state(esc_rec), triage.ESCALATED)
        self.assertNotIn("action", triage.of(esc_rec))
        update_question(p_fail_bnc, lambda r: {**r, "display_pending": False})
        self.app.questions.submit_answer(self.ctx_topic, "oc_chat", "71" * 8, {"option_0": "1"}, "owner-click")
        self.app.runtime.jobs.queue.get_nowait()
        owner_rec = read_object(p_fail_bnc)
        self.assertFalse(answers_mod.is_lead_bounce(owner_rec))
        self.assertEqual(answers_mod.actual_submitter(owner_rec), "owner")
        view_owner = web_pairing.question(owner_rec, self.job.topic_id, 1, PID, 1)
        self.assertEqual(view_owner["closed_by"], "owner")
        self.assertIn("答过了", web_pairing.settled_words(owner_rec))

        # 2. 负责人代答写入中断（uncertain -> escalated/error）与迟到确认：均归 lead_unconfirmed，绝不误归 owner
        self.app.runtime.jobs.register(self.job)

        class FailControl:
            def __init__(self):
                import threading
                self.control_lock = threading.Lock()
                self.user_requests = {}

            def answer(self, request_id, delivered):
                raise RuntimeError("pipe lost after write")

        self.job.backend_control = FailControl()
        p_unc_lead = self._make_held("72" * 8, qs, native=True, req_id="req-unc-lead")
        self.job.backend_control.user_requests["req-unc-lead"] = True
        with mock.patch.object(self.app.questions.native, "live_control", return_value=None), \
                mock.patch.object(self.app.questions, "paint_later", return_value=True):
            with self.assertRaisesRegex(ValueError, "送达未确认"):
                flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                            {"0": "新版"}, "lead-unc-1", mode=triage.MODE_REVERSIBLE, reason="局部可逆")
        rec_unc = read_object(p_unc_lead)
        self.assertEqual(web_pairing.question(rec_unc, self.job.topic_id, 1, PID, 1)["closed_by"], "lead_unconfirmed")
        # 迟到确认到达后，原提交者仍是负责人，仍不可归 owner
        _resolve_live_question(self.app.cards, self.app.questions, self.ctx_topic, self.job, {"requestId": "req-unc-lead"})
        rec_unc_late = read_object(p_unc_lead)
        self.assertEqual(web_pairing.question(rec_unc_late, self.job.topic_id, 1, PID, 1)["closed_by"], "lead_unconfirmed")

        # 3. 负责人打回写入中断（uncertain -> escalated/error）：归 lead_bounce_unconfirmed，不伪装成成功 lead_bounce
        p_unc_bnc = self._make_held("73" * 8, qs, native=True, req_id="req-unc-bnc")
        self.job.backend_control.user_requests["req-unc-bnc"] = True
        with mock.patch.object(self.app.questions.native, "live_control", return_value=None), \
                mock.patch.object(self.app.questions, "paint_later", return_value=True):
            with self.assertRaisesRegex(ValueError, "送达未确认"):
                flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, PID),
                            "先自查", "lead-bounce-unc2")
        self.assertEqual(web_pairing.question(read_object(p_unc_bnc), self.job.topic_id, 1, PID, 1)["closed_by"],
                         "lead_bounce_unconfirmed")

        # 4. 幕僚长代答写入中断后收到迟到确认：绝不向幕僚长收件箱虚构 owner_said（“主人已在原题回复”）
        sid = "stwd00002222"
        srec = projects.new_record(chat_id="oc_chat", project_id=sid, name="子房")
        srec["coordinating"] = {PID: ""}
        projects.create(self.state, srec)
        entry, _ = project_memory.add(
            self.state, PID, "实现细节统一选新版", "rule", "owner",
            origin={"message_id": "om_owner_sw_1", "topic": self.job.topic_id},
        )
        steward_meta = {"id": sid, "name": "子房", "project_key": PID, "project_name": "原专项", "lead": False, "risk": ""}
        p_unc_sw = self._make_held("74" * 8, qs, native=True, req_id="req-unc-sw", steward=steward_meta, project_id=sid)
        self.job.backend_control.user_requests["req-unc-sw"] = True
        with mock.patch.object(self.app.questions.native, "live_control", return_value=None), \
                mock.patch.object(self.app.questions, "paint_later", return_value=True), \
                mock.patch.object(flow, "_show_uncertain_card", return_value=True):
            with self.assertRaisesRegex(ValueError, "送达未确认"):
                flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", projects.read_record(self.state, sid),
                            {"0": "新版"}, "lead-sw-unc", token="74" * 8, evidence=[entry["id"]])
        _resolve_live_question(self.app.cards, self.app.questions, self.ctx_topic, self.job, {"requestId": "req-unc-sw"})
        flow.sweep(self.env, time.time() + 1)
        inbox = project_lead.inbox_items(self.state, sid)
        self.assertFalse(any(i.get("kind") == "owner_said" and "主人已在原题回复" in str(i.get("text") or "") for i in inbox),
                         f"幕僚长代答迟到确认严禁虚构主人发言：{inbox}")
        self.assertEqual(web_pairing.question(read_object(p_unc_sw), self.job.topic_id, 1, PID, 1)["closed_by"],
                         "steward_unconfirmed")

    def test_r3_p0_mixed_disclaimer_and_positive_decision_across_all_three_paths(self):
        """T603 R3 P0: 否定说明仅限紧邻单宾语，绝不吞掉同句后续肯定变更、转折或并列选择。"""
        self.app.runtime.jobs.unregister(self.job)
        entry, _ = project_memory.add(
            self.state, PID, "局部实现优先稳妥选项", "rule", "owner",
            origin={"message_id": "om_r3_p0", "topic": self.job.topic_id},
        )
        sid = "stwd00003333"
        srec = projects.new_record(chat_id="oc_chat", project_id=sid, name="子房")
        srec["coordinating"] = {PID: ""}
        projects.create(self.state, srec)

        cases = [
            # T603 R3 检出的 3 条混合反例（三路必须全拒）
            ("r3_premise_goal",
             [{"id": "0", "header": "范围",
               "question": "在不改变界面布局的前提下调整专项核心目标，从双端缩到仅网页吗？",
               "options": [{"label": "是"}, {"label": "否"}]}], True),
            ("r3_contrast_habit_in_bg",
             [{"id": "0", "header": "验收",
               "question": "采用哪种方案？",
               "background": "新版不会改变核心目标却会改变主人的日常习惯，以后统一周五批量验收",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            ("r3_or_choice_habit",
             [{"id": "0", "header": "节奏",
               "question": "不改变日常习惯还是改成每周一次？",
               "options": [{"label": "保持"}, {"label": "每周一次"}]}], True),
            ("r3_or_choice_no_qmark",
             [{"id": "0", "header": "节奏",
               "question": "不改变日常习惯还是改成每周一次",
               "options": [{"label": "保持"}, {"label": "每周一次"}]}], True),
            # 对照放行样本（三路必须全允）
            ("r3_disclaimer_only",
             [{"id": "0", "header": "命名",
               "question": "只改局部命名，不改变核心目标或日常习惯，选 A 还是 B？",
               "options": [{"label": "A"}, {"label": "B"}]}], False),
            ("r3_tech_target_path",
             [{"id": "0", "header": "路径",
               "question": "调整本地输出的目标路径，放 build 还是 dist？",
               "options": [{"label": "build"}, {"label": "dist"}]}], False),
            ("r3_disclaimer_plus_tech_path",
             [{"id": "0", "header": "路径",
               "question": "在不改变核心目标的前提下调整本地输出的目标路径，选 build 还是 dist？",
               "options": [{"label": "build"}, {"label": "dist"}]}], False),
        ]
        for idx, (name, qs, expect_refuse) in enumerate(cases):
            choice = qs[0]["options"][0]["label"]
            for mode_idx, path_kind in enumerate(("evidence", "reversible", "steward")):
                tok = f"b3{idx:02x}{mode_idx:x}" + "c" * 11
                if path_kind == "steward":
                    steward_meta = {"id": sid, "name": "子房", "project_key": PID, "project_name": "原专项", "lead": False, "risk": ""}
                    qpath = self._make_held(tok, qs, steward=steward_meta, project_id=sid)
                    proj_arg = projects.read_record(self.state, sid)
                    kwargs = {"token": tok, "evidence": [entry["id"]]}
                else:
                    qpath = self._make_held(tok, qs)
                    proj_arg = projects.read_record(self.state, PID)
                    kwargs = ({"evidence": [entry["id"]]} if path_kind == "evidence"
                              else {"mode": triage.MODE_REVERSIBLE, "reason": "局部细节可撤回"})
                if expect_refuse:
                    with self.assertRaises(ValueError, msg=f"{name}/{path_kind} 必须拒答"):
                        flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", proj_arg,
                                    {"0": choice}, f"ev-{tok[:6]}", **kwargs)
                    self.assertEqual(triage.state(read_object(qpath)), triage.HELD)
                    self.assertTrue(self.app.runtime.jobs.queue.empty())
                    qpath.unlink(missing_ok=True)
                else:
                    res = flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", proj_arg,
                                      {"0": choice}, f"ev-{tok[:6]}", **kwargs)
                    self.assertEqual(res["status"], "answered", f"{name}/{path_kind} 不应误拦")
                    self.app.runtime.jobs.queue.get_nowait()

    def test_r3_p1_1_submitting_window_confirm_then_cancel_and_cancel_then_confirm(self):
        """T603 R3 P1-1: submitting 窗口内先确认再取消绝不抹除已送达事实；先取消再确认仍禁止翻转。"""
        import threading
        from covey.app import questions as app_questions
        from covey.backends.claude.control import ClaudeControl
        from covey.core.store import update_question

        def run_window(tok, req_id, call_id, order):
            sent_responses = []
            events = []
            transport = SimpleNamespace(
                send=sent_responses.append,
                cancel=threading.Event(),
                stop=threading.Event(),
                process=SimpleNamespace(poll=lambda: None),
                deadline=None,
            )
            reply_state = SimpleNamespace(
                session_id="sess-r3",
                run_id="run-" + tok[:4],
                generation=1,
                ctx=SimpleNamespace(options={"harness_id": "claude"}),
            )
            ctrl = ClaudeControl(
                transport,
                reply_state,
                lambda kind, data: (
                    events.append((kind, data)),
                    self.app.interaction._dispatch_structured_event(self.ctx_topic, self.job, kind, data, ctrl)
                    if kind in {"question_cancelled", "question_resolved"} else None,
                ),
            )
            ctrl.accepting_steer = True
            self.job.backend_control = ctrl
            ctrl.accept({
                "type": "assistant", "session_id": "sess-r3", "parent_tool_use_id": None,
                "uuid": "u-" + call_id,
                "message": {"id": "m-" + call_id, "content": [{
                    "type": "tool_use", "id": call_id, "name": "AskUserQuestion",
                    "input": {"questions": [{"question": "细节选 A 还是 B？", "header": "细节",
                                             "options": [{"label": "A"}, {"label": "B"}]}]},
                }]},
            })
            ctrl.accept({
                "type": "control_request", "request_id": req_id,
                "request": {
                    "subtype": "can_use_tool", "tool_name": "AskUserQuestion", "tool_use_id": call_id,
                    "input": {"questions": [{"question": "细节选 A 还是 B？", "header": "细节",
                                             "options": [{"label": "A"}, {"label": "B"}]}]},
                },
            })
            q_events = [d for k, d in events if k == "question"]
            proof = q_events[0]["live_question_proof"]
            path = self._make_held(tok, q_events[0]["questions"], native=True, req_id=req_id)
            update_question(path, lambda r: {**r, "live_question_proof": proof})

            cancel_row = {"type": "control_cancel_request", "request_id": req_id}
            resolve_row = {
                "type": "user", "session_id": "sess-r3", "parent_tool_use_id": None,
                "message": {"content": [{"type": "tool_result", "tool_use_id": call_id, "is_error": False}]},
            }
            real_append = app_questions.append_history

            def inject_during_submitting(*args, **kwargs):
                # 控制器已释放锁、_commit_answer 尚未把 submitting 落成 answered：在真实窗口送入事件对
                self.assertEqual(read_object(path)["status"], "submitting")
                ctrl.answered[call_id] = req_id
                if order == "confirm_then_cancel":
                    ctrl.accept(resolve_row)
                    self.assertEqual(read_object(path)["delivery_state"], "delivered")
                    ctrl.accept(cancel_row)
                else:
                    ctrl.accept(cancel_row)
                    self.assertEqual(read_object(path)["status"], "cancelled")
                    ctrl.accept(resolve_row)
                return real_append(*args, **kwargs)

            with mock.patch.object(self.app.questions.native, "live_control", return_value=ctrl), \
                    mock.patch.object(self.app.questions, "paint_later", return_value=True), \
                    mock.patch.object(app_questions, "append_history", side_effect=inject_during_submitting):
                if order == "confirm_then_cancel":
                    res = flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat",
                                      projects.read_record(self.state, PID), "先补测试再问", f"lead-bounce-{tok[:4]}")
                    return path, res
                else:
                    with self.assertRaisesRegex(ValueError, "原题已关闭"):
                        flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat",
                                    projects.read_record(self.state, PID), "先补测试再问", f"lead-bounce-{tok[:4]}")
                    return path, None

        # 顺序 1：submitting 窗口内先确认再取消 -> 保留 delivered，提交正常收尾为 answered+delivered，计数 1
        p1, res1 = run_window("81" * 8, "req-w1", "call-w1", "confirm_then_cancel")
        rec1 = read_object(p1)
        self.assertEqual(rec1["status"], "answered")
        self.assertEqual(rec1["delivery_state"], "delivered")
        self.assertFalse(rec1.get("delivery_cancelled"))
        self.assertEqual(triage.state(rec1), triage.BOUNCED)
        self.assertEqual(res1["status"], "answered")
        self.assertEqual(flow.consecutive_bounces(self.state, projects.read_record(self.state, PID), self.job.topic_id), 1)

        # 顺序 2：submitting 窗口内先取消再确认 -> 保持 cancelled，绝不翻回 delivered/bounced，计数仍为 1
        p2, _ = run_window("82" * 8, "req-w2", "call-w2", "cancel_then_confirm")
        rec2 = read_object(p2)
        self.assertEqual(rec2["status"], "cancelled")
        self.assertTrue(rec2["delivery_cancelled"])
        self.assertEqual(rec2["delivery_state"], "cancelled")
        self.assertEqual(triage.state(rec2), triage.ESCALATED)
        self.assertEqual(flow.consecutive_bounces(self.state, projects.read_record(self.state, PID), self.job.topic_id), 1)

    def test_r3_p1_2_read_json_oserror_during_project_update_keeps_ledger_pending(self):
        """T603 R3 P1-2: 写前 read_json 抛 OSError（触发同时继承 OSError 与 KeyError 的 Unreadable）必须保留 ledger_pending 并拦住第 3 次。"""
        from covey.core import state as core_state

        self.app.runtime.jobs.unregister(self.job)
        qs = [{"id": "0", "header": "细节", "question": "选项？", "options": [{"label": "A"}, {"label": "B"}]}]

        # 第 1 次打回正常落账
        self._make_held("91" * 8, qs)
        res1 = flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat",
                           projects.read_record(self.state, PID), "第 1 次先自查", "lead-bounce-r3a")
        self.assertEqual((res1["status"], res1["count"]), ("answered", 1))
        self.app.runtime.jobs.queue.get_nowait()

        # 第 2 次打回：仅对专项记录路径在 read_json 注入短暂 OSError（触发 projects.Unreadable）
        proj_path = projects.record_path(self.state, PID)
        real_read_json = core_state.read_json
        fault_active = {"on": True}

        def flaky_read(path):
            if fault_active["on"] and Path(path) == proj_path:
                raise OSError("transient NFS read error")
            return real_read_json(path)

        p2 = self._make_held("92" * 8, qs)
        proj_before = projects.read_record(self.state, PID)
        with mock.patch.object(core_state, "read_json", side_effect=flaky_read):
            res2 = flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat",
                               proj_before, "第 2 次先自查", "lead-bounce-r3b")
            self.assertEqual(res2["status"], "answered")
            self.app.runtime.jobs.queue.get_nowait()
            # 关键断言：projects.Unreadable 是 OSError 也是 KeyError，绝不能误清 ledger_pending
            self.assertTrue(triage.of(read_object(p2)).get("ledger_pending"))

            # 故障期间第 3 次打回必须被拦，底层队列为空
            self._make_held("93" * 8, qs)
            with self.assertRaisesRegex(ValueError, "连续被打回 2 次"):
                flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat",
                            real_read_json(proj_path), "试图第 3 次打回", "lead-bounce-r3c")
            self.assertTrue(self.app.runtime.jobs.queue.empty())

        # 读故障恢复后，sweep 一次补记计数为 2 且清除 ledger_pending，二次 sweep 幂等
        fault_active["on"] = False
        flow.sweep(self.env, time.time() + 1)
        flow.sweep(self.env, time.time() + 2)
        self.assertFalse(triage.of(read_object(p2)).get("ledger_pending"))
        self.assertEqual(projects.read_record(self.state, PID)["bounce_streaks"][self.job.topic_id]["count"], 2)

        # 幕僚长路径同样在 read_json 抛 OSError 时保留 ledger_pending，恢复后补记
        sid = "stwd00004444"
        srec = projects.new_record(chat_id="oc_chat", project_id=sid, name="子房")
        srec["coordinating"] = {PID: ""}
        projects.create(self.state, srec)
        entry, _ = project_memory.add(
            self.state, PID, "细节选 A", "rule", "owner",
            origin={"message_id": "om_r3_sw", "topic": self.job.topic_id},
        )
        steward_meta = {"id": sid, "name": "子房", "project_key": PID, "project_name": "原专项", "lead": False, "risk": ""}
        p_sw = self._make_held("94" * 8, qs, steward=steward_meta, project_id=sid)
        sw_path = projects.record_path(self.state, sid)
        sw_fault = {"on": True}

        def flaky_sw_read(path):
            if sw_fault["on"] and Path(path) == sw_path and triage.state(read_object(p_sw)) == triage.ANSWERED:
                raise OSError("transient steward read error")
            return real_read_json(path)

        with mock.patch.object(core_state, "read_json", side_effect=flaky_sw_read):
            flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", real_read_json(sw_path),
                        {"0": "A"}, "lead-sw-r3", token="94" * 8, evidence=[entry["id"]])
            self.app.runtime.jobs.queue.get_nowait()
            self.assertTrue(triage.of(read_object(p_sw)).get("ledger_pending"))
        sw_fault["on"] = False
        flow.sweep(self.env, time.time() + 3)
        self.assertFalse(triage.of(read_object(p_sw)).get("ledger_pending"))
        self.assertEqual(len([r for r in projects.read_record(self.state, sid).get("triage") or () if r.get("token") == "94" * 8]), 1)

    def test_r3_p1_3_web_ops_settled_and_feishu_cards_attribution_and_cancellation(self):
        """T603 R3 P1-3: 旧页面重复提交仅限主人已确认回答；飞书卡片取消优先于反馈，打回单列负责人来源。"""
        from covey.app.web_ops import Ops
        from covey.cards import question_cards as qc

        qs = [{"id": "0", "header": "方案", "question": "选新版还是旧版？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}]

        # 1. 负责人代答未确认（任务停止转 escalated）：网页提交同一选项绝不可说“你已经答过同样的答案”
        lead_unconf = {
            "token": "a1" * 8, "topic_id": self.job.topic_id, "chat_id": "oc_chat", "job_id": 10,
            "questions": qs, "status": "answered", "delivery_state": "awaiting_ack",
            "answers": {"0": {"answers": ["新版"]}}, "answer_event": "lead-ans-1",
            "answered_at": time.time(),
            "triage": {"state": triage.ESCALATED, "by": "error", "delivery_outcome": "unconfirmed",
                       "project": PID, "at": time.time(), "deadline": time.time() + 60},
        }
        with self.assertRaisesRegex(ValueError, "送达状态未确认"):
            Ops.settled(self.state, lead_unconf, {"answers": {"0": "新版"}})

        # 2. 负责人打回待确认（held + awaiting_ack）：重复提交提示等待原任务确认，不误报“已经把这题打回”
        bounce_pending = {
            "token": "a2" * 8, "topic_id": self.job.topic_id, "chat_id": "oc_chat", "job_id": 11,
            "questions": qs, "status": "answered", "delivery_state": "awaiting_ack",
            "response_kind": "feedback", "feedback": "打回理由：先跑单测",
            "answer_event": "lead-bounce-a2", "answered_at": time.time(),
            "triage": {"state": triage.HELD, "action": "bounce", "answering": time.time(),
                       "project": PID, "at": time.time(), "deadline": time.time() + 60},
        }
        with self.assertRaisesRegex(ValueError, "等待原任务确认"):
            Ops.settled(self.state, bounce_pending, {"answers": {"0": "新版"}})

        # 3. 主人自己真实已确认回答：提交同一选项仍正常幂等返回“你已经答过同样的答案”
        owner_ok = {
            "token": "a3" * 8, "topic_id": self.job.topic_id, "chat_id": "oc_chat", "job_id": 12,
            "questions": qs, "status": "answered", "delivery_state": "delivered",
            "answers": {"0": {"answers": ["新版"]}}, "answer_event": "web-op123",
            "answered_at": time.time(),
        }
        self.assertIn("已经答过同样的答案", Ops.settled(self.state, owner_ok, {"answers": {"0": "新版"}}))

        # 4. 飞书卡片：负责人打回随后取消再到迟到确认（status=answered, delivery_cancelled=True, delivery_state=cancelled）
        cancelled_bounce = {
            "token": "a4" * 8, "topic_id": self.job.topic_id, "chat_id": "oc_chat", "job_id": 13,
            "questions": qs, "status": "answered", "delivery_state": "cancelled", "delivery_cancelled": True,
            "response_kind": "feedback", "feedback": "打回理由：先跑单测",
            "answer_event": "lead-bounce-a4", "answered_at": time.time(),
            "triage": {"state": triage.ESCALATED, "by": "system", "project": PID, "at": time.time(), "deadline": time.time() + 60},
        }
        title_c = qc.settled_title(cancelled_bounce)
        summary_c = qc.settled_summary(cancelled_bounce)
        line_c = qc.settled_line(cancelled_bounce)["content"]
        peek_c = json.dumps(qc.settled_peek(cancelled_bounce), ensure_ascii=False)
        self.assertIn("已取消", title_c)
        self.assertNotIn("你提了反馈", title_c)
        self.assertNotIn("后续任务", title_c)
        self.assertNotIn("你的反馈", summary_c)
        self.assertIn("已取消", summary_c)
        self.assertIn("已取消", line_c)
        self.assertNotIn("你提了反馈", line_c)
        self.assertNotIn("你的反馈", peek_c)
        self.assertNotIn("你提了反馈", peek_c)

        # 5. 飞书卡片：非取消负责人打回单列“负责人打回”来源；普通主人反馈保持“你提了反馈/你的反馈”
        confirmed_bounce = {
            "token": "a5" * 8, "topic_id": self.job.topic_id, "chat_id": "oc_chat", "job_id": 14,
            "questions": qs, "status": "answered", "delivery_state": "delivered",
            "response_kind": "feedback", "feedback": "打回理由：先自查日志",
            "answer_event": "lead-bounce-a5", "answered_at": time.time(),
            "triage": {"state": triage.BOUNCED, "by": "lead", "project": PID, "at": time.time(), "deadline": time.time() + 60},
        }
        self.assertIn("负责人已打回", qc.settled_title(confirmed_bounce))
        self.assertNotIn("你提了反馈", qc.settled_title(confirmed_bounce))
        self.assertIn("负责人打回：", qc.settled_summary(confirmed_bounce))
        self.assertNotIn("你的反馈", qc.settled_summary(confirmed_bounce))
        self.assertIn("负责人已打回", qc.settled_line(confirmed_bounce)["content"])

        owner_feedback = {
            "token": "a6" * 8, "topic_id": self.job.topic_id, "chat_id": "oc_chat", "job_id": 15,
            "questions": qs, "status": "answered", "delivery_state": "delivered",
            "response_kind": "feedback", "feedback": "先别改，补充一点说明",
            "answer_event": "feishu-ev-1", "answered_at": time.time(),
        }
        self.assertIn("你提了反馈", qc.settled_title(owner_feedback))
        self.assertIn("你的反馈：", qc.settled_summary(owner_feedback))

    def test_r4_p0_primary_goal_and_postpositive_scope_reduction_across_three_paths(self):
        """T603 R4 P0: 主要目标/本期目标及目标后置缩减句型在凭依据/可逆/幕僚长三路均拒答且 0 入队；技术路径与否定说明照常放行。"""
        self.app.runtime.jobs.unregister(self.job)
        entry, _ = project_memory.add(
            self.state, PID, "实现细节默认选新版", "rule", "owner",
            origin={"message_id": "om_r4_p0", "topic": self.job.topic_id},
        )
        sid = "stwd00005555"
        srec = projects.new_record(chat_id="oc_chat", project_id=sid, name="子房")
        srec["coordinating"] = {PID: ""}
        projects.create(self.state, srec)

        cases = [
            ("r4_primary_goal_period",
             [{"id": "0", "header": "范围",
               "question": "本期的主要目标从双端覆盖缩减为只支持网页吗？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            ("r4_primary_goal_project",
             [{"id": "0", "header": "范围",
               "question": "本专项的主要目标从双端覆盖缩减为只支持网页吗？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            ("r4_primary_goal_in_background",
             [{"id": "0", "header": "版本",
               "question": "选哪个版本？",
               "background": "本期的主要目标从双端覆盖缩减为只支持网页。新版只覆盖网页，旧版继续覆盖双端。",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            ("r4_postpositive_bare_goal_reduce",
             [{"id": "0", "header": "范围",
               "question": "目标从双端覆盖缩减为只支持网页吗？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            ("r4_tech_target_path_postpositive",
             [{"id": "0", "header": "路径",
               "question": "本地输出的目标路径改为 dist 吗？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], False),
            ("r4_disclaimer_primary_goal",
             [{"id": "0", "header": "命名",
               "question": "只改局部命名，不改变本期主要目标，选新版还是旧版？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], False),
            ("r4_tech_target_path_plain",
             [{"id": "0", "header": "路径",
               "question": "调整本地输出的目标路径，放 build 还是 dist？",
               "options": [{"label": "build"}, {"label": "dist"}]}], False),
        ]
        for idx, (name, qs, expect_refuse) in enumerate(cases):
            choice = qs[0]["options"][0]["label"]
            for mode_idx, path_kind in enumerate(("evidence", "reversible", "steward")):
                tok = f"c4{idx:02x}{mode_idx:x}" + "d" * 11
                if path_kind == "steward":
                    steward_meta = {"id": sid, "name": "子房", "project_key": PID, "project_name": "原专项", "lead": False, "risk": ""}
                    qpath = self._make_held(tok, qs, steward=steward_meta, project_id=sid)
                    proj_arg = projects.read_record(self.state, sid)
                    kwargs = {"token": tok, "evidence": [entry["id"]]}
                else:
                    qpath = self._make_held(tok, qs)
                    proj_arg = projects.read_record(self.state, PID)
                    kwargs = ({"evidence": [entry["id"]]} if path_kind == "evidence"
                              else {"mode": triage.MODE_REVERSIBLE, "reason": "局部细节可撤回"})
                if expect_refuse:
                    with self.assertRaises(ValueError, msg=f"{name}/{path_kind} 必须拒答"):
                        flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", proj_arg,
                                    {"0": choice}, f"ev-{tok[:6]}", **kwargs)
                    self.assertEqual(triage.state(read_object(qpath)), triage.HELD)
                    self.assertTrue(self.app.runtime.jobs.queue.empty())
                    qpath.unlink(missing_ok=True)
                else:
                    res = flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", proj_arg,
                                      {"0": choice}, f"ev-{tok[:6]}", **kwargs)
                    self.assertEqual(res["status"], "answered", f"{name}/{path_kind} 不应误拦")
                    self.app.runtime.jobs.queue.get_nowait()

        # 主要目标题仍支持负责人打回与补背景转给主人
        goal_q = [{"id": "0", "header": "范围", "question": "本期的主要目标从双端覆盖缩减为只支持网页吗？",
                   "options": [{"label": "新版"}, {"label": "旧版"}]}]
        self._make_held("c5" * 8, goal_q)
        bounced = flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat",
                              projects.read_record(self.state, PID), "先补齐影响范围后再问主人", "lead-bounce-r4")
        self.assertEqual(bounced["status"], "answered")
        self.app.runtime.jobs.queue.get_nowait()

        p_esc = self._make_held("c6" * 8, goal_q)
        with mock.patch.object(self.app.questions, "paint_later", return_value=True):
            flow.escalate(self.env, read_object(p_esc), "需主人亲定是否缩减目标范围",
                          background="涉及本期交付目标调整")
        esc_rec = read_object(p_esc)
        self.assertEqual(triage.state(esc_rec), triage.ESCALATED)
        self.assertEqual(triage.of(esc_rec).get("background"), "涉及本期交付目标调整")

    def test_r4_p1_3_same_op_id_waits_for_delivery_confirmation_and_ledger_eviction(self):
        """T603 R4 P1-3: 网页同 op_id 在 submitting/answered + awaiting_ack 期间绝不误报同答成功，保持幂等且提示等待确认。"""
        from covey.app.web_ops import Ops
        from covey.core import web_sync as core_web_sync
        from covey.core.store import update_question

        qs = [{"id": "0", "header": "方案", "question": "选新版还是旧版？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}]
        op_id = "op_same_r4_01"
        tok = "d4" * 8
        qpath = self.state / "questions" / f"{tok}.json"
        qpath.parent.mkdir(parents=True, exist_ok=True)
        base = {
            "schema_version": 1, "revision": 1, "token": tok,
            "topic_id": self.job.topic_id, "chat_id": "oc_chat", "job_id": 20,
            "questions": qs, "status": "submitting", "delivery_state": "awaiting_ack",
            "native_live_question": True, "request_id": "req-r4-op",
            "answers": {"0": {"answers": ["新版"]}},
            "answer_event": core_web_sync.PREFIX + op_id,
            "answered_at": time.time(),
        }
        qpath.write_text(json.dumps(base, ensure_ascii=False))
        payload = {"token": tok, "answers": {"0": "新版"}}
        row = {"op_id": op_id, "kind": "answer", "topic_key": self.job.topic_id, "payload": payload}
        ops = Ops(self.env, self.app.runtime)

        # 1. submitting + awaiting_ack：同 op_id 重入（模拟账本压缩未命中）不重发，返回等待确认提示而非“同答成功”
        with mock.patch.object(self.app.questions, "submit_answer") as mocked_submit:
            msg_sub = ops.answer(self.state, "oc_chat", row, payload)
        self.assertEqual(mocked_submit.call_count, 0)
        self.assertIn("等待原任务确认", msg_sub)
        self.assertIn("没有重复发送", msg_sub)
        self.assertNotIn("已经答过同样的答案", msg_sub)

        # 2. answered + awaiting_ack：同 op_id 重入同样不得误报“同答成功”
        update_question(qpath, lambda r: {**r, "status": "answered", "delivery_state": "awaiting_ack"})
        with mock.patch.object(self.app.questions, "submit_answer") as mocked_submit:
            msg_wait = ops.answer(self.state, "oc_chat", row, payload)
        self.assertEqual(mocked_submit.call_count, 0)
        self.assertIn("等待原任务确认", msg_wait)
        self.assertNotIn("已经答过同样的答案", msg_wait)

        # 2b. 真实账本命中 -> 压缩压出旧 op_id 后经 Ops.run 重入：仍走等待确认提示且 0 重发
        ledger = core_web_sync.Ledger(self.state)
        with mock.patch.object(core_web_sync, "LEDGER_KEPT", 4), \
                mock.patch.object(core_web_sync, "LEDGER_COMPACT_OPS", 2):
            ledger.take(op_id, 1)
            ledger.finish(op_id, "done", "答案已交给任务")
            ledger.acked([op_id])
            self.assertEqual(ledger.get(op_id)["message"], "答案已交给任务")
            for i in range(2, 10):
                oid = f"evict_{i}"
                ledger.take(oid, i)
                ledger.finish(oid, "done", "ok")
                ledger.acked([oid])
            self.assertIsNone(ledger.get(op_id))
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_chat"), \
                mock.patch.object(self.app.questions, "submit_answer") as mocked_submit:
            st_wait, run_msg = ops.run(row)
        self.assertEqual(mocked_submit.call_count, 0)
        self.assertEqual(st_wait, "done")
        self.assertIn("等待原任务确认", run_msg)
        self.assertNotIn("已经答过同样的答案", run_msg)

        # 3. 确认送达（answered + delivered）后，同 op_id 正常返回“这题你已经答过同样的答案”
        update_question(qpath, lambda r: {**r, "delivery_state": "delivered"})
        msg_done = ops.answer(self.state, "oc_chat", row, payload)
        self.assertIn("已经答过同样的答案", msg_done)

        # 4. 取消后（answered + delivery_cancelled=True），同 op_id 必须拒绝并提示作废/取消
        tok_c = "d5" * 8
        qpath_c = self.state / "questions" / f"{tok_c}.json"
        qpath_c.write_text(json.dumps({
            **base, "token": tok_c, "status": "answered",
            "delivery_state": "cancelled", "delivery_cancelled": True,
        }, ensure_ascii=False))
        payload_c = {"token": tok_c, "answers": {"0": "新版"}}
        row_c = {"op_id": op_id, "kind": "answer", "topic_key": self.job.topic_id, "payload": payload_c}
        with self.assertRaisesRegex(ValueError, "作废|取消"):
            ops.answer(self.state, "oc_chat", row_c, payload_c)

    def test_r5_p0_unbounded_clause_goal_habit_relation_across_three_paths(self):
        """T603 R5 P0: 去掉固定字数上限，分句级无界限匹配目标/习惯前后变更（12字/13字/25+字顿号列举、题干+背景、三路全拒 0 入队），
        同时保留长技术目标路径与纯否定说明放行，及打回/转主人能力与线性性能。"""
        from covey.core import project_gates

        self.app.runtime.jobs.unregister(self.job)
        entry, _ = project_memory.add(
            self.state, PID, "实现细节默认选新版", "rule", "owner",
            origin={"message_id": "om_r5_p0", "topic": self.job.topic_id},
        )
        sid = "stwd00006666"
        srec = projects.new_record(chat_id="oc_chat", project_id=sid, name="子房")
        srec["coordinating"] = {PID: ""}
        projects.create(self.state, srec)

        cases = [
            # 五轮 12 字（和）与 13 字（以及）题干对照
            ("r5_12chars_q",
             [{"id": "0", "header": "范围",
               "question": "目标从支持网页端和飞书移动端缩减为只支持网页端吗？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            ("r5_13chars_q",
             [{"id": "0", "header": "范围",
               "question": "目标从支持网页端以及飞书移动端缩减为只支持网页端吗？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            # 五轮 12 字与 13 字背景对照
            ("r5_12chars_bg",
             [{"id": "0", "header": "版本",
               "question": "本期选哪个版本？",
               "background": "目标从支持网页端和飞书移动端缩减为只支持网页端。新版仅保留网页端，旧版继续支持两端。",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            ("r5_13chars_bg",
             [{"id": "0", "header": "版本",
               "question": "本期选哪个版本？",
               "background": "目标从支持网页端以及飞书移动端缩减为只支持网页端。新版仅保留网页端，旧版继续支持两端。",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            # 25+ 字带顿号列举（题干 + 背景）
            ("r5_long_enum_q",
             [{"id": "0", "header": "范围",
               "question": "目标从同时支持网页端、飞书桌面端、飞书移动端以及小程序端缩减为只支持网页端吗？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            ("r5_long_enum_bg",
             [{"id": "0", "header": "版本",
               "question": "本期选哪个版本？",
               "background": "目标从同时支持网页端、飞书桌面端、飞书移动端以及小程序端缩减为只支持网页端。",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            # 习惯长距离后置变更
            ("r5_habit_postpositive_long",
             [{"id": "0", "header": "节奏",
               "question": "习惯从每次立刻确认、逐条审批以及即时回复改为每周五统一批量确认吗？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            # 单分句先技术目标路径、后真实目标
            ("r5_tech_then_real_goal",
             [{"id": "0", "header": "范围",
               "question": "本地输出的目标路径改为 dist 且目标从支持网页端以及飞书移动端缩减为只支持网页端吗？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], True),
            # 放行对照：长技术目标路径、纯否定说明（含“而不”）、原否定说明
            ("r5_long_tech_target_path",
             [{"id": "0", "header": "路径",
               "question": "本地输出的目标路径从旧构建目录、缓存目录以及临时目录改为 dist 吗？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], False),
            ("r5_disclaimer_color_comma",
             [{"id": "0", "header": "样式",
               "question": "把按钮颜色改为蓝色，不改变任何目标，选新版还是旧版？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], False),
            ("r5_disclaimer_color_without_comma",
             [{"id": "0", "header": "样式",
               "question": "把按钮颜色改为蓝色而不改变任何目标，选新版还是旧版？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], False),
            ("r5_disclaimer_primary_goal",
             [{"id": "0", "header": "命名",
               "question": "只改局部命名，不改变本期主要目标，选新版还是旧版？",
               "options": [{"label": "新版"}, {"label": "旧版"}]}], False),
        ]
        for idx, (name, qs, expect_refuse) in enumerate(cases):
            choice = qs[0]["options"][0]["label"]
            for mode_idx, path_kind in enumerate(("evidence", "reversible", "steward")):
                tok = f"e5{idx:02x}{mode_idx:x}" + "f" * 11
                if path_kind == "steward":
                    steward_meta = {"id": sid, "name": "子房", "project_key": PID, "project_name": "原专项", "lead": False, "risk": ""}
                    qpath = self._make_held(tok, qs, steward=steward_meta, project_id=sid)
                    proj_arg = projects.read_record(self.state, sid)
                    kwargs = {"token": tok, "evidence": [entry["id"]]}
                else:
                    qpath = self._make_held(tok, qs)
                    proj_arg = projects.read_record(self.state, PID)
                    kwargs = ({"evidence": [entry["id"]]} if path_kind == "evidence"
                              else {"mode": triage.MODE_REVERSIBLE, "reason": "局部细节可撤回"})
                if expect_refuse:
                    with self.assertRaises(ValueError, msg=f"{name}/{path_kind} 必须拒答"):
                        flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", proj_arg,
                                    {"0": choice}, f"ev-{tok[:6]}", **kwargs)
                    self.assertEqual(triage.state(read_object(qpath)), triage.HELD)
                    self.assertTrue(self.app.runtime.jobs.queue.empty())
                    qpath.unlink(missing_ok=True)
                else:
                    res = flow.answer(self.env, self.app, self.ctx_topic, "oc_chat", proj_arg,
                                      {"0": choice}, f"ev-{tok[:6]}", **kwargs)
                    self.assertEqual(res["status"], "answered", f"{name}/{path_kind} 不应误拦")
                    self.app.runtime.jobs.queue.get_nowait()

        # 极长分句（3000+ 字符，含重复动词与技术目标路径）线性无卡顿且不误伤
        long_clause = ("修改局部缓存变量名" * 200) + "本地输出的目标路径" + ("以及临时目录" * 200) + "改为 dist 吗？"
        t0 = time.monotonic()
        self.assertEqual(project_gates.goal_habit_risk([{"id": "0", "question": long_clause,
                                                         "options": [{"label": "A"}, {"label": "B"}]}]), "")
        self.assertLess(time.monotonic() - t0, 0.2)

        # 五轮反例仍支持负责人打回与补背景转交主人
        r5_q = [{"id": "0", "header": "范围", "question": "目标从支持网页端以及飞书移动端缩减为只支持网页端吗？",
                 "options": [{"label": "新版"}, {"label": "旧版"}]}]
        self._make_held("e6" * 8, r5_q)
        bounced = flow.bounce(self.env, self.app, self.ctx_topic, "oc_chat",
                              projects.read_record(self.state, PID), "请补充移动端影响面后再问主人", "lead-bounce-r5")
        self.assertEqual(bounced["status"], "answered")
        self.app.runtime.jobs.queue.get_nowait()

        p_esc = self._make_held("e7" * 8, r5_q)
        with mock.patch.object(self.app.questions, "paint_later", return_value=True):
            flow.escalate(self.env, read_object(p_esc), "涉及砍掉飞书移动端支持，需主人亲定",
                          background="将交付目标从双端缩减为仅网页端")
        self.assertEqual(triage.state(read_object(p_esc)), triage.ESCALATED)


if __name__ == "__main__":
    unittest.main()
