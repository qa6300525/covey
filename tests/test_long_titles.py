"""A very long title never takes the status word's place (T604 #51, docs/ui.md 8): the task card's status line starts with
its state's word and holds no title (the title bar has it, cut to 24 characters), and every preview a topic's latest
message gives the topic list says the T number and the status word before any title. How a phone draws them is a real
client's check, not done here."""
from __future__ import annotations

import re
import unittest

from support.cards import sample_job, stream_runtime
from covey.cards import ui
from covey.cards.question_cards import question_card
from covey.cards.review import (answer_card, answer_lead, answer_summary, outcome_line, queued_summary, render_stream_status,
                                running_summary, task_card_summary)
from covey.cards.streaming import build_stream_card, card_title_for_question
from covey.cards.task_status import status_elements
from covey.core import look

LONG = ("把订单库从旧集群迁到新集群，核对每一张表的行数和校验和，然后切换读写流量，最后清理旧集群上所有的临时表和备份"
        * 4)
WORDS = {look.STATES[key].word for key in look.STATES}


def first_word(markdown):
    """The first word a status line's Markdown shows, its tags and marks taken off."""
    text = re.sub(r"<[^>]+>|\*\*|#+ ", "", markdown).replace("●", "").strip()
    return re.split(r"[\s·]", text, maxsplit=1)[0]


class StatusLineTest(unittest.TestCase):
    def test_the_status_line_starts_with_its_word_and_the_title_is_in_the_title_bar_cut(self):
        job = sample_job(title=LONG, user_text=LONG)
        card = build_stream_card(render_stream_status(job, "已入队"), job.title, stream_runtime(), job=job,
                                 include_stop_action=True)
        # The title row (no title bar since 2026-11-22): the T number's badge and the title cut, no task number (T666).
        badge, title, _ = (column["elements"][0] for column in card["body"]["elements"][0]["columns"])
        self.assertEqual("<font color='white'>**T70**</font>", badge["elements"][0]["content"])
        heading = re.sub(r"<[^>]*>|\*\*", "", title["content"])
        self.assertNotIn("#431", heading)
        self.assertLessEqual(len(heading), 24)
        for line, word in (("在做 · 已运行 12 秒\n现在：核对行数", "在做"), (outcome_line("done") + " · 用时 3分39秒", "有结果"),
                           (outcome_line("failed") + " · 用时 5秒", "停住了"), ("可能卡住 · 已运行 40 分钟", "可能卡住"),
                           (outcome_line("waiting_user"), "等你")):
            for rows, slim, io in ((True, False, True), (False, False, False), (False, True, False)):
                elements = status_elements(line, rows, slim, io)
                self.assertEqual(first_word(elements[0]["content"]), word, (line, rows, slim))
                self.assertNotIn(LONG[:12], str(elements))

    def test_a_topic_row_says_its_state_before_its_title(self):
        """The T number is the row's badge, first (cards/ui.py topic_badge, T657 B6); the line beside it starts with the state's
        word, the title after it: a long title is what is cut."""
        row = ui.topic_row("stopped", "T70 " + LONG, "测试没过", url="https://example.invalid/t70")
        badge, text = (column["elements"][0] for column in row["elements"][0]["columns"])
        self.assertEqual(badge["elements"][0]["content"], "<font color='white'>**T70**</font>")
        line = text["content"]
        self.assertEqual(first_word(line), "停住了")
        self.assertLess(line.index("停住了"), line.index(LONG[:6]))
        self.assertNotIn("T70", line)  # Said once, by its badge.


class PreviewTest(unittest.TestCase):
    """What the topic list shows of the topic's latest message: the task card's, the answer card's, the question card's."""

    def title(self):
        return card_title_for_question(LONG, stream_runtime())

    def assertLeads(self, preview, word):
        """The T number (and the task's), then the word, before any of the title: the list cuts the end alone."""
        self.assertTrue(preview.startswith("T70"), preview)
        self.assertIn(word, preview[:16], preview)
        if LONG[:6] in preview:
            self.assertLess(preview.index(word), preview.index(LONG[:6]), preview)

    def test_the_task_cards_previews(self):
        self.assertLessEqual(len(self.title()), 24)
        self.assertLeads(queued_summary("T70", self.title()), "排队")
        self.assertLeads(running_summary("T70", self.title()), "在做")
        self.assertLeads(running_summary("T70", self.title(), phase=LONG), "在做")
        self.assertLeads(running_summary("T70", self.title(), asking=True), "等你")
        self.assertLeads(task_card_summary("T70", "done", outcome_line("done") + " · 用时 3分39秒"), "有结果")
        self.assertLeads(task_card_summary("T70", "failed"), "停住了")
        job = sample_job(title=LONG, user_text=LONG)
        card = build_stream_card(render_stream_status(job, "已入队"), job.title, stream_runtime(), job=job)
        self.assertLeads(card["config"]["summary"]["content"], "排队")

    def test_the_answer_cards_and_the_question_cards(self):
        built = answer_card(LONG, answer_summary("T70", "done", answer_lead(LONG)))
        self.assertLeads(built["config"]["summary"]["content"], "有结果")
        record = {"token": "0123456789abcdef", "status": "pending", "topic_id": "t" * 32, "chat_id": "oc_x", "job_id": 431,
                  "blocking": True, "harness_id": "codex", "binding_revision": 2, "created_at": 1.0,
                  "questions": [{"id": "q", "header": "范围", "question": LONG, "options": []}]}
        summary = question_card(record, topic="T70")["config"]["summary"]["content"]
        self.assertLeads(summary, "等你")



class BridgeTitleTest(unittest.TestCase):
    """2026-12-09 17:25: a lead's wake-up that stopped put "[Bridge 唤醒] 收件箱有新回执，用户这…" atop its card, the Bridge's
    orders to the Agent as the owner's request. A turn the Bridge started reads as what it is about wherever a title or a
    request line shows it (core/turn_words.py bridge_title): the task card, its recovery card, the status card, the web page."""

    def texts(self):
        from covey.app.panels import revisits
        from covey.app.project.project_loop import OWNER_START_TEXT, WAKE_TEXT
        return {
            WAKE_TEXT: "收件箱有新回执",
            OWNER_START_TEXT: "安排专项开工",
            revisits.WAKE.format(look="CI 跑完没有"): "到点回来看：CI 跑完没有",
            revisits.WAKE_MET.format(look="CI 跑完没有", command="test -e x", said="0"): "回看条件满足了：CI 跑完没有",
            revisits.WAKE_ERROR.format(look="CI 跑完没有", command="test -e x", said="超时"): "回看条件检查出错：CI 跑完没有",
            "[Bridge 叫醒] 这个话题起的长命令有结束的了：\n- bg-1a2b 正常结束": "长命令有结束的了",
            "[Bridge 叫醒] 这个话题起的长命令已超时未结束（进程仍在运行，未停掉），请巡检是否卡住：": "长命令超时还没结束",
            "[Bridge 唤醒]": "收件箱有新回执",
            "[Bridge 叫醒] 长命令 bg-1a2b 结束了\n先看日志。": "长命令 bg-1a2b 结束了",
        }

    def test_every_title_of_a_turn_the_bridge_started_is_what_it_is_about(self):
        from covey.core.turn_words import bridge_title, request_line
        for text, title in self.texts().items():
            with self.subTest(text=text[:30]):
                self.assertEqual(bridge_title(text), title)
                self.assertEqual(request_line(text), title)
                self.assertEqual(card_title_for_question(text, stream_runtime()), title[:23] + "…" if len(title) > 24 else title)
        self.assertEqual(bridge_title("帮我看看 [Bridge 唤醒] 这个词"), "")
        self.assertEqual(request_line("帮我看看这个"), "帮我看看这个")

    def test_a_stopped_wake_ups_recovery_card_and_its_web_line_never_say_the_orders(self):
        import json
        from covey.app.project.project_loop import WAKE_TEXT
        from covey.app.turns.recovery_cards import recovery_card
        from covey.app.web.web_turns import system_words
        from covey.core import turn_source
        record = {"key": "lead-p1-3", "job_id": 3, "topic_id": "t" * 32, "chat_id": "oc_x", "message_id": "lead-p1-3",
                  "status": "failed", "execution_status": "failed", "failure_code": "root_failed",
                  "failure_said": "NOT_FOUND (code 404): Requested entity was not found.", "user_text": WAKE_TEXT,
                  "final_text": "本轮任务未全部完成。", "status_message": "本轮执行未全部完成"}
        card = json.dumps(recovery_card(record), ensure_ascii=False)
        self.assertIn("**收件箱有新回执**", card)
        self.assertNotIn("[Bridge", card)
        self.assertNotIn("project_ask", card)
        self.assertEqual(system_words(turn_source.WAKE, WAKE_TEXT), "收件箱有新回执")
        self.assertEqual(system_words(turn_source.WAKE, ""), "收件箱有新回执")

if __name__ == "__main__":
    unittest.main()
