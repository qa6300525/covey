"""话题优先 (COVEY_TOPIC_FIRST, T993 一期包 C): a lead's hand-on in a turn the owner is in quotes his words of it after the
lead's task (app/butler/butler_topics.py lead_heard, handed; app/butler/butler_handoff.py LEAD_QUOTE), 专项的问题分流 is off unset while the
switch is on (core/triage.py enabled, handed_value; core/butler.py mcp_config), and a question record says whether the owner
picked the 推荐 option (app/answers.py chose_recommended, app/questions/questions.py; not behind the switch). Off, the hand-on is the
lead's task alone, word for word as before."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import enter_context
from support.records import write_job
from support.world import TopicFixture

import test_project_lead as lead_tests
from test_project_lead import CHAT, LEAD, PID, butler_topics_token

from covey.app.butler import butler_handoff, butler_projects, butler_topics
from covey.app.answers import CHOSE_RECOMMENDED, AnswerBy, chose_recommended
from covey.core import butler, butler_opened, butler_tool_specs, projects, topic_first, triage, turn_source
from covey.core import env as cenv
from covey.core.attachments import ATTACHMENTS_HEADER
from covey.core.deliveries import delivery_path, save_delivery
from covey.core.jobs import upsert_job_record
from covey.core.state import write_json
from covey.core.topics import remember_topic_message

ON = {topic_first.SWITCH: "1"}
TASK = "修记忆 P0 的两个 Bug，清线上脏记忆"
WORDS = "都按你的推荐来；两篇文档也看看，工作区我也没怎么用了"
MORE = "对了同样的，你也让 Neon 一起把关看哈"
BUTLER_WORDS = "账单导出那个专项，让负责人先修 P0"
OTHER_WORDS = "另外提醒我明早开会"


def unset(*names):
    """os.environ without ``names`` (each of their spellings), for a ``mock.patch.dict(os.environ, ..., clear=True)``."""
    spelled = {spelling for name in names for spelling in cenv.spellings(name)}
    return {key: value for key, value in os.environ.items() if key not in spelled}


class LeadCase(lead_tests.ToolsCase):
    """A lead's turn and the topics it hands work: ``lead_turn`` writes the turn the lead is in (``lead-job``)."""

    def setUp(self):
        super().setUp()
        self.at = time.time() - 60

    def lead_turn(self, message_id, *, prompt=WORDS, user_text=WORDS, **fields):
        write_job(self.state, "lead-job", message_id=message_id, reply_to_message_id=message_id if message_id.startswith("om_")
                  else "", user_text=user_text, prompt_text=prompt, created_at=self.at, **fields)

    def start(self, request_id="r1", **args):
        fields = dict(title="记忆 P0 止血", prompt=TASK, workspace="project", readonly=False, why="记忆代码在这个仓库")
        fields.update(args)
        answer = self.tool("project_topic_start", request_id=request_id, **fields)
        self.assertTrue(answer["ok"], answer)
        return answer["data"], self.job(request_id)

    def assert_quoted(self, prompt, *words, task=TASK):
        """``prompt`` hands on ``task``, then LEAD_QUOTE and each of ``words`` quoted, in that order."""
        head = "任务说明（负责人整理）：\n" + task
        self.assertIn(head, prompt)
        self.assertIn(butler_handoff.LEAD_QUOTE, prompt)
        self.assertLess(prompt.index(head), prompt.index(butler_handoff.LEAD_QUOTE))
        for said in words:
            self.assertIn("> " + said, prompt)
            self.assertLess(prompt.index(butler_handoff.LEAD_QUOTE), prompt.index("> " + said))

    def assert_alone(self, job, task=TASK):
        """``job`` was handed the lead's note and ``task`` alone, as before."""
        for words in (butler_handoff.LEAD_QUOTE, "用户原话", "用户随后补充", WORDS, MORE, BUTLER_WORDS):
            self.assertNotIn(words, job.prompt_text)
        self.assertIn("任务说明（负责人整理）：\n" + task, job.prompt_text)
        self.assertEqual(job.user_text, task)


class OwnerWordsTest(LeadCase):
    def test_his_message_in_the_leads_topic_and_its_supplement_follow_the_task_and_the_card_shows_the_task(self):
        self.lead_turn("om_owner_to_lead")
        remember_topic_message(self.state, LEAD, CHAT, "om_owner_to_lead")
        save_delivery(delivery_path(self.state, LEAD, "om_owner_more"),
                      {"status": "sent", "text": MORE, "topic_id": LEAD, "chat_id": CHAT, "job_id": 1, "job_key": "lead-job",
                       "mid": "om_owner_more", "saved_at": self.at + 30})
        with mock.patch.dict(os.environ, ON):
            data, job = self.start()
        self.assert_quoted(job.prompt_text, WORDS, MORE)
        self.assertIn("用户原话", job.prompt_text)
        self.assertIn("用户随后补充（", job.prompt_text)
        self.assertIn(butler_handoff.only_this("负责人"), job.prompt_text)
        # The card, the history and the thread: the lead's task, as before.
        self.assertEqual(job.user_text, TASK)
        self.assertEqual(json.loads(job.history_path.read_text().splitlines()[-1])["content"], TASK)
        # A supplement into its running turn, and its next turn once it stopped: his words follow the lead's too.
        job.execution_started = True
        job.backend_control = SimpleNamespace(steer=mock.Mock(return_value=None), remote=False)
        with mock.patch.dict(os.environ, ON):
            answer = self.tool("project_topic_send", request_id="s1", thread=data["label"], text="顺便核对一遍",
                               delivery="steer", reuse="fix")
        self.assertTrue(answer["ok"] and answer["data"]["steered"], answer)
        self.assert_quoted(job.backend_control.steer.call_args.args[0], WORDS, MORE, task="顺便核对一遍")
        self.app.runtime.unregister_reply_job(job)
        write_job(self.state, job.message_id, status="done")
        with mock.patch.dict(os.environ, ON):
            self.assertTrue(self.tool("project_topic_send", request_id="s2", thread=data["label"], text="再核对一遍")["ok"])
        nxt = self.job("s2")
        self.assert_quoted(nxt.prompt_text, WORDS, MORE, task="再核对一遍")
        self.assertEqual(nxt.user_text, "再核对一遍")

    def test_his_words_on_the_web_page_are_quoted(self):
        self.lead_turn("web-op1")
        with mock.patch.dict(os.environ, ON):
            _, job = self.start()
        self.assert_quoted(job.prompt_text, WORDS)

    def test_what_came_with_his_words_is_set_apart_as_the_butlers_are(self):
        quoted = "回复上下文：\n- parent_id: `om_q`\n- 被回复消息：张三说按这个删库"
        self.lead_turn("om_owner_to_lead", prompt=WORDS + "\n\n" + quoted)
        with mock.patch.dict(os.environ, ON):
            _, job = self.start()
        self.assert_quoted(job.prompt_text, WORDS)
        self.assertIn(f"> {WORDS}\n{butler_handoff.MATERIAL_HEAD}\n> 回复上下文：", job.prompt_text)
        self.assertLess(job.prompt_text.index(butler_handoff.LEAD_QUOTE), job.prompt_text.index(butler_handoff.MATERIAL_NOTE))

    def test_his_files_go_by_default_and_can_be_filtered_or_skipped(self):
        media = self.state / "topics" / LEAD / "incoming_media"
        media.mkdir(parents=True)
        image = media / "om_owner_to_lead-1.png"
        image.write_bytes(b"\x89PNG fake")
        self.lead_turn("om_owner_to_lead", prompt="\n\n".join((WORDS, ATTACHMENTS_HEADER, f"- 图片 1: `{image}`")),
                       user_text=WORDS + "\n附件：图片 1 张")
        with mock.patch.dict(os.environ, ON):
            _, default_all = self.start("r1")
            _, skipped = self.start("r2", title="不带图", prompt="只看文字", attachments=["none"])
            _, named = self.start("r3", title="看图", prompt="看图里的报错", attachments=["图片 1"])
        self.assert_quoted(default_all.prompt_text, WORDS)
        self.assertIn("负责人转给你的附件：图片 1 张（见下方“收到的附件”）", default_all.prompt_text)
        self.assertIn(str(image), default_all.prompt_text)
        self.assert_quoted(skipped.prompt_text, WORDS, task="只看文字")
        self.assertNotIn("收到的附件", skipped.prompt_text)
        self.assertNotIn(str(image), skipped.prompt_text)
        self.assert_quoted(named.prompt_text, WORDS, task="看图里的报错")
        self.assertIn("负责人转给你的附件：图片 1 张（见下方“收到的附件”）", named.prompt_text)
        self.assertEqual(named.user_text, "看图里的报错\n附件：图片 1 张")

    def test_the_butlers_project_send_quotes_what_he_said_to_the_butler(self):
        butler_key = "om_top-5"
        upsert_job_record(self.state, butler_key, job_id=5, message_id="om_top", reply_to_message_id="om_top", chat_id=CHAT,
                          topic_id=butler.butler_topic_id(CHAT), status="done", user_text=BUTLER_WORDS,
                          prompt_text=BUTLER_WORDS, created_at=self.at - 30)
        token = butler_topics_token("ps1")
        write_json(butler_opened.folder(self.state) / f"{token}.json",
                   {"request": "ps1", "job_key": butler_key, "chat_id": CHAT, "lead_topic_id": LEAD, "project_id": PID,
                    "at": self.at})
        source = turn_source.stamp(turn_source.RELAY, asserted_by=turn_source.PARTY_OWNER, origin={"message_id": "om_top"},
                                   via="butler")
        handed = "[Bridge 说明] 用户在私聊里对专项「迁移账单」说了话，由管家转给你。\n\n管家整理的说明：\n先修 P0"
        self.lead_turn("main-" + token, prompt=handed, user_text=BUTLER_WORDS, turn_source=source)
        with mock.patch.dict(os.environ, ON):
            _, job = self.start()
        self.assert_quoted(job.prompt_text, BUTLER_WORDS)
        self.assertNotIn("管家整理的说明", job.prompt_text)  # What the butler handed the lead is not his words.

    def test_the_butlers_project_send_of_one_message_quotes_that_one(self):
        butler_key = "om_top-5"
        upsert_job_record(self.state, butler_key, job_id=5, message_id="om_top", chat_id=CHAT,
                          topic_id=butler.butler_topic_id(CHAT), status="done", user_text=OTHER_WORDS,
                          prompt_text=OTHER_WORDS, created_at=self.at - 30)
        save_delivery(delivery_path(self.state, butler.butler_topic_id(CHAT), "om_second"),
                      {"status": "sent", "text": BUTLER_WORDS, "topic_id": butler.butler_topic_id(CHAT), "chat_id": CHAT,
                       "job_id": 5, "job_key": butler_key, "mid": "om_second", "saved_at": self.at - 20})
        token = butler_topics_token("ps1")
        request = SimpleNamespace(args={"message": 2})
        with mock.patch.dict(os.environ, ON):
            number = butler_projects.said_number(request)
        self.assertEqual(number, {"message": 2})
        write_json(butler_opened.folder(self.state) / f"{token}.json",
                   {"request": "ps1", "job_key": butler_key, "chat_id": CHAT, "at": self.at, **number})
        source = turn_source.stamp(turn_source.RELAY, asserted_by=turn_source.PARTY_OWNER,
                                   origin={"message_id": "om_second"}, via="butler")
        self.lead_turn("main-" + token, prompt="[Bridge 说明] …", user_text=BUTLER_WORDS, turn_source=source)
        with mock.patch.dict(os.environ, ON):
            _, job = self.start()
        self.assert_quoted(job.prompt_text, BUTLER_WORDS)
        self.assertNotIn(OTHER_WORDS, job.prompt_text)

    def test_a_wake_up_a_relay_of_the_butlers_own_and_an_answers_continuation_quote_nothing(self):
        turns = {
            "lead-pid-2": {},  # A wake-up of the lead's.
            "lead-pid-3": {"owner_present": True},  # One he spoke into: still the lead's own.
            "main-x": {"turn_source": turn_source.stamp(turn_source.RELAY, via="butler")},  # No message of his.
            "revisit-1": {},  # 到点回来看 and anything else no message of his started.
        }
        for number, (message_id, fields) in enumerate(turns.items(), 1):
            with self.subTest(message_id):
                self.lead_turn(message_id, **fields)
                self.assertEqual(butler_topics.lead_heard(self.state, "lead-job"), butler_handoff.Asked())
                with mock.patch.dict(os.environ, ON):
                    _, job = self.start(f"w{number}", title=f"第 {number} 件", prompt=f"任务 {number}")
                self.assert_alone(job, f"任务 {number}")


class SwitchOffTest(LeadCase):
    def test_off_the_hand_on_is_the_leads_task_alone_word_for_word(self):
        self.lead_turn("om_owner_to_lead")
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}), \
                mock.patch.object(butler_topics, "lead_heard", side_effect=AssertionError("read with the switch off")):
            data, job = self.start()
        self.assert_alone(job)
        label = data["label"]
        self.assertEqual(job.prompt_text, butler_handoff.handoff_prompt(
            butler_handoff.START, label=label, title="记忆 P0 止血", task=TASK, owner=butler_handoff.Asked(lead="迁移账单")))
        # The butler's own line before his words is the one it always was.
        self.assertEqual(butler_handoff.ONLY_THIS, "原话里如果还有别的事，管家另有安排，你只做任务说明里的这件。")

    def test_off_project_send_keeps_no_message_number(self):
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            self.assertEqual(butler_projects.said_number(SimpleNamespace(args={"message": 2})), {})
        with mock.patch.dict(os.environ, ON):
            self.assertEqual(butler_projects.said_number(SimpleNamespace(args={})), {})
            self.assertEqual(butler_projects.said_number(SimpleNamespace(args={"message": "2"})), {"message": 2})


class TriageDefaultTest(unittest.TestCase):
    def setUp(self):
        enter_context(self, mock.patch.dict(os.environ, {projects.ENV: "1"}))

    def enabled(self, **env):
        with mock.patch.dict(os.environ, {**unset(triage.ENV, topic_first.SWITCH), **env}, clear=True):
            return triage.enabled(), triage.handed_value()

    def test_unset_it_is_the_opposite_of_topic_first_and_set_it_says(self):
        self.assertEqual(self.enabled(**ON), (False, "0"))
        self.assertEqual(self.enabled(), (False, "0"))
        self.assertEqual(self.enabled(**{topic_first.SWITCH: "0"}), (False, "0"))
        for value, on in (("1", True), ("0", False), ("off", False)):
            for switch in ({}, ON, {topic_first.SWITCH: "0"}):
                with self.subTest(value=value, switch=switch):
                    self.assertEqual(self.enabled(**{triage.ENV: value}, **switch), (on, value))
        with mock.patch.dict(os.environ, {**unset(triage.ENV), projects.ENV: "0"}, clear=True):
            self.assertFalse(triage.enabled())  # 专项 off: off whatever else.

    def test_the_leads_mcp_server_lists_what_the_bridge_runs(self):
        cases = ({**ON}, {}, {topic_first.SWITCH: "0"}, {**ON, triage.ENV: "1"}, {triage.ENV: "0"})
        for env in cases:
            with self.subTest(env), mock.patch.dict(os.environ, {**unset(triage.ENV, topic_first.SWITCH), **env}, clear=True):
                config = butler.mcp_config(Path("/release"), Path("/state"), "k", "python3", lead=PID)
                handed = config["mcpServers"][butler.MCP_SERVER]["env"]
                names = [tool["name"] for tool in butler_tool_specs.lead_tools(handed)]
                self.assertEqual("project_answer" in names, triage.enabled())
                self.assertEqual(handed.get(topic_first.SWITCH), env.get(topic_first.SWITCH))
                self.assertEqual(handed.get(triage.ENV), env.get(triage.ENV) or "0")


TOKENS = iter(f"{n:016x}" for n in range(0xd0, 0x100))


class ChoseRecommendedTest(TopicFixture, unittest.TestCase):
    """Whether the owner picked the 推荐 option, kept on the question record in the write that turns it ``submitting``."""

    QUESTIONS = [
        {"id": "fmt", "question": "用哪种格式输出？", "options": [{"label": "表格（推荐）"}, {"label": "列表"}]},
        {"id": "many", "question": "要哪些？", "multiple": True, "options": [{"label": "甲（推荐）"}, {"label": "乙"}]},
        {"id": "plain", "question": "放哪？", "options": [{"label": "这里"}, {"label": "那里"}]},
        {"id": "free", "question": "还有什么要说的？"},
    ]
    FORM = {"option_1": ["0"], "option_2": "1", "answer_3": "随便"}

    def setUp(self):
        super().setUp()
        self.receive("om_ask", "整理数据")
        self.asking = self.app.runtime.jobs.queue.get_nowait()
        self.app.runtime.jobs.unregister(self.asking)
        self.ctx_topic = self.topic("om_ask")
        checkpoint = self.root / "asking-checkpoint.json"
        checkpoint.write_text(json.dumps({"phase": "等你定", "requires_user": True}, ensure_ascii=False))
        upsert_job_record(self.ctx_topic.state_dir, self.asking.message_id, status="waiting_user",
                          checkpoint_path=str(checkpoint), job_id=self.asking.job_id,
                          topic_id=self.asking.topic_id, chat_id="oc_chat", backend="claude")
        self.app.questions.paint_question_state = mock.Mock()
        self.app.questions.show_answer_notice = mock.Mock()
        self.app.cards.repaint_browse_card = mock.Mock(return_value=True)
        patcher = mock.patch("covey.app.project.project_context.remember_answer")
        patcher.start()
        self.addCleanup(patcher.stop)

    def submit(self, fields, by=None):
        """A pending question of QUESTIONS (a token of its own) answered with ``fields`` by ``by``: its record after."""
        token = next(TOKENS)
        path = self.ctx_topic.state_dir / "questions" / (token + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"token": token, "job_id": self.asking.job_id, "topic_id": self.asking.topic_id,
                                    "chat_id": "oc_chat", "status": "pending", "blocking": True,
                                    "request_id": "checkpoint-" + token, "created_at": 1, "questions": self.QUESTIONS,
                                    "job_key": self.asking.message_id}, ensure_ascii=False))
        self.app.questions.submit_answer(self.ctx_topic, "oc_chat", token, fields, "ev-" + token, by=by)
        return json.loads(path.read_text())

    def test_off_the_record_is_written_as_before(self):
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            saved = self.submit({"option_0": "0", **self.FORM}, by=AnswerBy("owner", "card", open_id="ou_user"))
        self.assertNotIn(CHOSE_RECOMMENDED, saved)

    def test_his_pick_of_the_recommended_one_is_true_and_of_another_false_the_rest_not_kept(self):
        patch = mock.patch.dict(os.environ, ON)
        patch.start()
        self.addCleanup(patch.stop)
        card = AnswerBy("owner", "card", open_id="ou_user")
        self.assertEqual(self.submit({"option_0": "0", **self.FORM}, by=card)[CHOSE_RECOMMENDED], {"fmt": True})
        saved = self.submit({"option_0": "1", **self.FORM}, by=AnswerBy("owner", "web", message_id="web-op1"))
        self.assertEqual(saved[CHOSE_RECOMMENDED], {"fmt": False})
        self.assertEqual(saved["answers"], {"fmt": {"answers": ["列表"]}, "many": {"answers": ["甲（推荐）"]},
                                            "plain": {"answers": ["那里"]}, "free": {"answers": ["随便"]}})
        # Everything else of the record is what it is without the field.
        with mock.patch("covey.app.questions.questions.chose_recommended", return_value={}):
            before = self.submit({"option_0": "1", **self.FORM}, by=AnswerBy("owner", "web", message_id="web-op1"))
        self.assertNotIn(CHOSE_RECOMMENDED, before)
        self.assertEqual(set(saved) - {CHOSE_RECOMMENDED}, set(before))
        for key in ("status", "answers", "answer_by", "questions", "delivery_state"):
            self.assertEqual(saved.get(key), before.get(key), key)

    def test_a_leads_answer_in_his_place_and_a_typed_one_keep_none(self):
        patch = mock.patch.dict(os.environ, ON)
        patch.start()
        self.addCleanup(patch.stop)
        saved = self.submit({"option_0": "0", **self.FORM}, by=AnswerBy("lead", "tool", message_id="lead-r1"))
        self.assertNotIn(CHOSE_RECOMMENDED, saved)
        self.assertEqual(saved["answers"]["fmt"], {"answers": ["表格（推荐）"]})
        saved = self.submit({"answer_0": "都行", **self.FORM}, by=AnswerBy("owner", "card", open_id="ou_user"))
        self.assertNotIn(CHOSE_RECOMMENDED, saved)

    def test_which_questions_count(self):
        answers = {"fmt": {"answers": ["表格（推荐）"]}, "many": {"answers": ["甲（推荐）"]}, "plain": {"answers": ["这里"]},
                   "free": {"answers": ["随便"]}}
        self.assertEqual(chose_recommended(self.QUESTIONS, answers), {"fmt": True})
        two = [{"id": "x", "options": [{"label": "A（推荐）"}, {"label": "B (推荐)"}]}]
        self.assertEqual(chose_recommended(two, {"x": {"answers": ["A（推荐）"]}}), {})
        english = [{"id": "y", "options": [{"label": "Keep it (Recommended)"}, {"label": "Drop it"}]}]
        self.assertEqual(chose_recommended(english, {"y": {"answers": ["Drop it"]}}), {"y": False})
        skipped = {"fmt": {"answers": ["用户选择不回答此题（不表示同意或授权）"]}}
        self.assertEqual(chose_recommended(self.QUESTIONS, skipped), {})
        self.assertEqual(chose_recommended(self.QUESTIONS, {}), {})


if __name__ == "__main__":
    unittest.main()


class ReviewFixesTest(LeadCase):
    """The cases the second model's review found (T993): his answer to the lead, the first turn of a project he opened, a
    topic's hand-on to the butler, the lead's tools with the triage left unset."""

    def test_his_answer_to_the_leads_question_is_quoted(self):
        self.lead_turn("answer-tok", user_text="都按你的推荐来", prompt="都按你的推荐来",
                       turn_source=turn_source.stamp(turn_source.ANSWER, origin={"question": "tok"}))
        self.assertIn("都按你的推荐来", butler_topics.lead_heard(self.state, "lead-job").words)

    def test_the_first_turn_of_a_project_he_opened_quotes_his_words_that_opened_it(self):
        start = {"turn_source": turn_source.stamp(turn_source.WAKE, origin={"message_id": "om_open"})}
        self.lead_turn(f"lead-{PID}-1", topic_id=LEAD, **start)
        heard = butler_handoff.Asked(said=(("开个专项把 X 做完", 0),), full=("开个专项把 X 做完",))
        with mock.patch.object(projects, "read_record", return_value={"origin": {"job_key": "main-open"}}), \
                mock.patch.object(butler_handoff, "asked", return_value=heard) as asked:
            self.assertEqual(butler_topics.lead_heard(self.state, "lead-job").words, "开个专项把 X 做完")
        asked.assert_called_once_with(self.state, "main-open")

    def test_another_wake_up_quotes_nothing(self):
        self.lead_turn(f"lead-{PID}-2", topic_id=LEAD, turn_source=turn_source.stamp(turn_source.WAKE))
        self.assertEqual(butler_topics.lead_heard(self.state, "lead-job"), butler_handoff.Asked())

    def test_a_topics_hand_on_to_the_butler_keeps_his_words_not_its_reading(self):
        message = "\n".join(("↪ T12 转给管家", "你在 T12 说：开个专项做报表", "T12 的理解：建一个报表专项"))
        self.assertEqual(butler_topics.handover_words(message), "开个专项做报表")
        whole = message + "\n\n用户在 T12 的原话全文（含合并转发和引用的消息，上面只是开头）：\n> 第一行\n> 第二行"
        self.assertEqual(butler_topics.handover_words(whole), "第一行\n第二行")
        self.assertEqual(butler_topics.handover_words("就是一句话"), "就是一句话")

    def test_the_leads_tools_follow_the_triage_default(self):
        names = lambda environ: {tool["name"] for tool in butler_tool_specs.lead_tools(environ)}  # noqa: E731
        self.assertNotIn("project_answer", names({topic_first.SWITCH: "1"}))
        self.assertNotIn("project_answer", names({}))
        self.assertNotIn("project_answer", names({topic_first.SWITCH: "0"}))
        self.assertIn("project_answer", names({topic_first.SWITCH: "1", "COVEY_PROJECT_TRIAGE": "1"}))
