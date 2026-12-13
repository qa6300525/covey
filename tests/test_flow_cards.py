"""Card flow rules (docs/ui.md U4, U10, U28, U39, U40): a group's cards say who did it and when
(core/by_line.py), a group of more than four questions is one card in pages, a single question of more than eight options is a
dropdown, the task card is sent out of streaming mode, a reply past MAX_PAGES cards keeps its conclusion on one card, and the
task card has 打开网页 when the web page is set. The supplement's and the butler's queue lines are in test_steer.py and
test_butler_tracks_reactions.py."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.cards.dispatch_card import Dispatch, dispatch_card
from covey.cards.elements import notice_card
from covey.cards.question_cards import (BY_LINE, FORM_FIELDS, FORM_PAGE, PAGE_SIZE, PICK_OPTIONS, page_count, picks,
                                        question_element, settled_element, settled_line, settled_summary, settled_title)
from covey.cards.recovery import Recovery, recovery_view
from covey.cards.rewind import done_card as rewind_done_card
from covey.cards.streaming import WEB_BUTTON_ID, build_stop_action_row, build_stream_card, topic_page_url
from covey.core import by_line
from covey.core.groups import save_group
from covey.core.spaces import note_group
from covey.core.state import write_json
from support.world import QuestionFixture

GROUP, MEMBER, OWNER = "oc_" + "g" * 20, "ou_" + "m" * 20, "ou_" + "o" * 20


def walk(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


def texts(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def many(count, options=2):
    return [{"id": f"q{i}", "header": f"第{i}题", "question": f"问题 {i}？",
             "options": [{"label": f"选项{j}", "description": ""} for j in range(options)]} for i in range(count)]


class ByLineTest(unittest.TestCase):
    """core/by_line.py: the names the Bridge already has, never a call to Feishu."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = Path(self.dir.name)
        write_json(self.state / "bot-identity.json", {"owner": OWNER, "owner_name": "李四"})
        save_group(self.state, GROUP, lambda record: {**record, "active": True, "external": False})
        note_group(self.state, GROUP, names={MEMBER: "张三"})

    def test_a_member_is_named_as_the_group_has_him_and_the_owner_by_his_login(self):
        self.assertEqual(by_line.person(self.state, GROUP, MEMBER), "张三")
        self.assertEqual(by_line.person(self.state, GROUP, ""), "李四")  # A record keeps a member's id only.
        self.assertEqual(by_line.person(self.state, GROUP, OWNER), "李四")
        self.assertEqual(by_line.person(self.state, GROUP, "ou_" + "x" * 20), by_line.MEMBER)

    def test_without_a_name_the_owner_is_the_user_and_a_member_a_group_member(self):
        (self.state / "bot-identity.json").unlink()
        self.assertEqual(by_line.person(self.state, GROUP, ""), "用户")
        self.assertNotIn("主人", by_line.text(by_line.person(self.state, GROUP, ""), 0))

    def test_the_line_is_for_a_group_only_and_says_where_when_it_was_not_in_feishu(self):
        at = 1_700_000_000
        group = by_line.line(self.state, GROUP, MEMBER, at)
        self.assertRegex(group, r"^张三 · \d\d:\d\d$")
        self.assertRegex(by_line.line(self.state, GROUP, "", at, by_line.WEB), r"^李四 · \d\d:\d\d · 在网页上$")
        self.assertEqual(by_line.line(self.state, "oc_" + "p" * 20, MEMBER, at), "")  # A private chat says 你 itself.

    def test_a_time_is_an_epoch_or_an_iso_text(self):
        self.assertEqual(by_line.clock("2026-12-03T06:05:00+00:00"), by_line.clock(1_796_277_900))
        self.assertEqual((by_line.clock(None), by_line.clock(""), by_line.clock(True), by_line.clock("x")), ("",) * 4)


class SettledQuestionTest(unittest.TestCase):
    """B5: a group's answered question keeps "选了「…」" and a grey line under it names who and when; a private chat's is as before."""

    def record(self, **fields):
        return {"token": "t" * 16, "status": "answered", "topic_id": "d" * 32, "chat_id": GROUP, "job_id": 21,
                "response_kind": "", "delivery_state": "delivered",
                "questions": [{"id": "a", "question": "用哪种格式？", "options": [{"label": "表格"}]}],
                "answers": {"a": {"answers": ["表格"]}}, **fields}

    def test_a_private_chat_says_you_and_has_no_line(self):
        line = settled_line(self.record())["content"]
        self.assertIn("你选了「表格」", line)
        self.assertNotIn("张三", texts(settled_element(self.record())))

    def test_a_group_leaves_you_out_and_names_who_under_the_result(self):
        record = self.record(**{BY_LINE: "张三 · 14:05"})
        self.assertIn("选了「表格」", settled_line(record)["content"])
        self.assertNotIn("你选了", settled_line(record)["content"])
        element = settled_element(record)
        grey = [e for e in walk(element) if e.get("tag") == "markdown" and "张三 · 14:05" in e.get("content", "")]
        self.assertEqual(len(grey), 1)
        self.assertIn("grey", grey[0]["content"])  # Grey, and the last of the lines under the question.
        self.assertNotIn("你选了", settled_title(record))

    def test_set_aside_and_feedback_follow(self):
        aside = self.record(status="set_aside", response_kind="set_aside", **{BY_LINE: "张三 · 14:05"})
        self.assertIn("选了不处理", settled_line(aside)["content"])
        self.assertNotIn("你选了不处理", settled_line(aside)["content"])
        self.assertIn("选了不处理：", settled_summary(aside))
        self.assertNotIn("你选了不处理", settled_summary(aside))
        self.assertIn("你选了不处理：", settled_summary(self.record(status="set_aside", response_kind="set_aside")))
        feedback = self.record(response_kind="feedback", feedback="不合适", **{BY_LINE: "张三 · 14:05"})
        self.assertIn("提了反馈", settled_line(feedback)["content"])
        self.assertNotIn("你提了反馈", settled_line(feedback)["content"])
        self.assertIn("\n\n反馈：\n不合适", settled_summary(feedback))
        self.assertNotIn("你的反馈", settled_summary(feedback))
        self.assertIn("\n\n你的反馈：\n不合适", settled_summary(self.record(response_kind="feedback", feedback="不合适")))

    def test_group_by_line_renders_on_notice_rewind_and_recovery_cards_only_when_given(self):
        by = "张三 · 14:05"
        self.assertIn(by, texts(notice_card("已换配置", "已换配置", by=by)))
        self.assertNotIn(by, texts(notice_card("已换配置", "已换配置")))
        form = {"token": "t" * 16, "job_id": 7, "topic": "T7", "user_text": "改代码",
                "point": {"keep": True, "file_count": 0}, "done": {"files": 0, "at": 1700000000}}
        self.assertIn(by, texts(rewind_done_card(form, by=by)))
        self.assertNotIn(by, texts(rewind_done_card(form)))
        rec = {"job_id": 7, "topic_id": "t" * 32, "status": "failed"}
        card = recovery_view(rec, "", Recovery(word="stopped", headline="失败", topic="T7", label="检查并继续",
                                               moved_to=8, how="已重新开始", by=by))
        self.assertIn(by, texts(card))
        plain = recovery_view(rec, "", Recovery(word="stopped", headline="失败", topic="T7", label="检查并继续",
                                                moved_to=8, how="已重新开始"))
        self.assertNotIn(by, texts(plain))


class PagedQuestionsTest(QuestionFixture, unittest.TestCase):
    """B6a: more than PAGE_SIZE questions are one card in pages, each page drawn as buttons or dropdowns."""

    def setUp(self):
        super().setUp()
        self.record = {**self.record, "questions": many(9)}
        self.path.write_text(json.dumps(self.record))
        self.painted = []
        self.app.questions.paint_question_state = lambda ctx, record: self.painted.append(
            (record.get(FORM_PAGE), sorted(record.get(FORM_FIELDS) or {})))

    def form(self, **fields):
        return question_element({**self.record, **fields})

    def names(self, form):
        return [e["name"] for e in walk(form) if e.get("tag") in ("select_static", "multi_select_static", "button")]

    def click(self, fields, **value):
        return self.app.interaction.interaction_action(self.ctx_topic, {
            "chat_id": "oc_chat", "event_id": "page", "message_id": "",
            "action_value": {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.token, **value},
            "form_value": fields})

    def test_pages_of_four_questions_not_a_text_fallback(self):
        self.assertEqual((page_count(4), page_count(5), page_count(9)), (1, 2, 3))
        first = self.form()
        self.assertIn("1/3 · 共 9 题", texts(first))
        self.assertNotIn("题目较多", texts(first))  # No longer the BRIEF list that asked for "1 选 A" in 补充说明.
        selects = [n for n in self.names(first) if n.startswith("option_")]
        self.assertEqual(selects, [f"option_{i}" for i in range(PAGE_SIZE)])
        self.assertEqual([n for n in self.names(first) if not n.startswith("option_")], ["page_next", "set_aside"])
        self.assertFalse([e for e in walk(first) if e.get("name") == "supplement"])  # Only on the last page, with 提交回答.
        self.assertIn("翻到最后一页", texts(first))

    def test_the_last_page_has_back_submit_and_the_supplement(self):
        last = self.form(**{FORM_PAGE: 2})
        self.assertEqual([n for n in self.names(last) if not n.startswith("option_")], ["page_back", "submit", "set_aside"])
        self.assertEqual([n for n in self.names(last) if n.startswith("option_")], ["option_8"])
        self.assertTrue([e for e in walk(last) if e.get("name") == "supplement"])

    def test_a_page_turn_keeps_the_fields_and_never_moves_the_status(self):
        self.click({"option_0": "1", "option_2": "0", "answer_1": "写的", "stray": "x"}, page=1)
        saved = json.loads(self.path.read_text())
        self.assertEqual((saved["status"], saved[FORM_PAGE]), ("pending", 1))
        self.assertEqual(saved[FORM_FIELDS], {"option_0": "1", "option_2": "0", "answer_1": "写的"})
        self.assertEqual(self.painted[-1][0], 1)
        shown = question_element(saved)  # Both cards of the group draw the page the record is on, its fields in.
        self.assertEqual([n for n in self.names(shown) if n.startswith("option_")], [f"option_{i}" for i in range(4, 8)])
        self.click({"option_4": "1"}, page=0)  # Back: what page two held is kept too.
        saved = json.loads(self.path.read_text())
        self.assertEqual((saved[FORM_PAGE], saved[FORM_FIELDS]["option_4"], saved[FORM_FIELDS]["option_0"]), (0, "1", "1"))
        initial = [e.get("initial_option") for e in walk(question_element(saved)) if e.get("name") == "option_0"]
        self.assertEqual(initial, ["1"])

    def test_submit_on_the_last_page_sends_every_page_as_one_answer(self):
        for page, fields in enumerate(({f"option_{i}": "0" for i in range(4)}, {f"option_{i}": "1" for i in range(4, 8)}), 1):
            self.click(fields, page=page)
        self.click({"option_8": "0"})
        self.rpc.answer.assert_called_once()
        answers = self.rpc.answer.call_args.args[1]
        self.assertEqual({key: value["answers"] for key, value in answers.items()},
                         {**{f"q{i}": ["选项0"] for i in range(4)}, **{f"q{i}": ["选项1"] for i in range(4, 8)}, "q8": ["选项0"]})
        self.assertEqual(json.loads(self.path.read_text())["status"], "answered")

    def test_a_question_left_on_an_earlier_page_is_refused_and_nothing_is_sent(self):
        self.click({"option_0": "0"}, page=2)
        self.app.questions.show_answer_notice = mock.Mock()
        self.click({"option_8": "0"})
        self.rpc.answer.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text())["status"], "pending")

    def test_a_page_click_after_the_group_was_answered_answers_nothing_twice(self):
        self.click({f"option_{i}": "0" for i in range(4)}, page=1)
        for fields in ({f"option_{i}": "0" for i in range(4, 8)}, {"option_8": "0"}):
            self.click(fields, page=2) if "option_4" in fields else self.click(fields)
        self.rpc.answer.assert_called_once()
        self.click({"option_0": "1"}, page=0)  # A stale card's 上一页: the settled question is painted, nothing changes.
        self.assertEqual(json.loads(self.path.read_text())["status"], "answered")
        self.assertEqual(self.rpc.answer.call_count, 1)


class ManyOptionsTest(unittest.TestCase):
    """B6b: a single question of more than PICK_OPTIONS options is a dropdown, not a button each."""

    def record(self, options):
        return {"token": "t" * 16, "status": "pending", "topic_id": "d" * 32, "chat_id": "oc_c", "job_id": 3, "blocking": True,
                "questions": many(1, options)}

    def test_eight_options_are_buttons_and_nine_a_dropdown(self):
        self.assertTrue(picks(self.record(PICK_OPTIONS)))
        self.assertFalse(picks(self.record(PICK_OPTIONS + 1)))
        short, long = (question_element(self.record(n)) for n in (PICK_OPTIONS, 30))
        self.assertTrue([e for e in walk(short) if e.get("name", "").startswith("pick_")])
        self.assertFalse([e for e in walk(long) if e.get("name", "").startswith("pick_")])
        drop = [e for e in walk(long) if e.get("tag") == "select_static"]
        self.assertEqual(len(drop), 1)
        self.assertEqual(len(drop[0]["options"]), 31)  # 30 and 不回答此题.
        self.assertIn("提交回答", texts(long))

    def test_an_option_button_of_a_card_sent_before_still_answers(self):
        from covey.app.answers import picked_fields
        record = self.record(30)
        self.assertEqual(picked_fields(record["questions"], {}, 29), {"option_0": "29"})  # Index 29 of the 30.


class StreamingModeTest(unittest.TestCase):
    """B8: the task card is sent out of streaming mode; writes to it are element updates, never the streaming text API."""

    def test_no_card_is_built_streaming(self):
        from test_task_card import stream_card
        job = SimpleNamespace(job_id=3, message_id="m", chat_id="c", topic_id="e" * 32, user_text="x", title="", harness_id="claude",
                              kind="chat", topic_label="T3")
        card = build_stream_card("在做", "x", stream_card(), job=job)
        self.assertIs(card["config"]["streaming_mode"], False)
        self.assertNotIn("streaming_config", card["config"])

    def test_nothing_writes_through_the_streaming_text_api(self):
        root = Path(__file__).resolve().parent.parent / "covey"
        used = [str(path) for path in root.rglob("*.py")
                if "/content" in path.read_text() and "elements/" in path.read_text()
                and any("elements/" in line and "/content" in line and "timing" not in str(path) for line in path.read_text().splitlines())]
        self.assertEqual(used, [])


class WebButtonTest(unittest.TestCase):
    """打开 Covey on the task card: the web page's page of the topic, only with the page set."""

    def job(self, **fields):
        return SimpleNamespace(job_id=3, message_id="m", chat_id="c", topic_id="e" * 32, user_text="x", title="", harness_id="claude",
                               kind="chat", topic_label="T3", binding_revision=1, **fields)

    def test_the_url_is_the_pages_topic_route_and_empty_without_the_page(self):
        with mock.patch("covey.core.web_sync.page_url", return_value="https://covey.example/app/"):
            self.assertEqual(topic_page_url("e" * 32), "https://covey.example/app/topics/" + "e" * 32)
            self.assertEqual(topic_page_url(""), "")
        with mock.patch("covey.core.web_sync.page_url", return_value=""):
            self.assertEqual(topic_page_url("e" * 32), "")

    def test_the_row_has_it_as_a_text_button_after_stop_and_only_when_asked(self):
        job = self.job()
        row = build_stop_action_row(job, include_steer=True, switch=True, web="https://covey.example/topics/x")[0]
        buttons = [column["elements"][0] for column in row["columns"]]
        self.assertEqual([b["text"]["content"] for b in buttons], ["补充", "换配置", "停止", "打开 Covey"])
        self.assertEqual([b["type"] for b in buttons], ["primary", "default", "danger", "text"])  # At most 3 bordered.
        self.assertEqual(buttons[3]["element_id"], WEB_BUTTON_ID)
        self.assertEqual(buttons[3]["behaviors"], [{"type": "open_url", "default_url": "https://covey.example/topics/x"}])
        plain = build_stop_action_row(job, include_steer=True)[0]
        self.assertEqual(len(plain["columns"]), 2)
        essential = build_stop_action_row(job, essential=True, web="https://covey.example/topics/x")[0]
        self.assertEqual(len(essential["columns"]), 1)  # The fallback row keeps 停止 alone.

    def test_a_task_card_gets_it_with_the_page_set_and_stays_within_its_nodes(self):
        from test_task_card import stream_card
        from covey.core import card_limits
        with mock.patch("covey.core.web_sync.page_url", return_value="https://covey.example/"):
            card = build_stream_card("在做", "x", stream_card(), job=self.job(), include_stop_action=True)
        with mock.patch("covey.core.web_sync.page_url", return_value=""):
            bare = build_stream_card("在做", "x", stream_card(), job=self.job(), include_stop_action=True)
        self.assertIn("打开 Covey", texts(card))
        self.assertNotIn("打开 Covey", texts(bare))
        self.assertLessEqual(card_limits.element_count(card) - card_limits.element_count(bare), 6)
        self.assertLess(card_limits.element_count(card), card_limits.TARGET_NODES)


class DispatchByTest(unittest.TestCase):
    """B5: a stopped dispatch card in a group says who stopped it under its meta line."""

    def test_the_line_is_there_only_when_there_is_one(self):
        base = dict(token="t", topic_id="d" * 32, request="比对主干", status="已停止", label="T453", title="比对", started="12:31",
                    took="13秒", body="已停止")
        with_by = dispatch_card(Dispatch(**base, by="张三 · 14:05"))
        without = dispatch_card(Dispatch(**base))
        self.assertEqual([e["content"] for e in walk(with_by) if e.get("element_id") == "dp_by"],
                         ["<font color='grey'>张三 · 14:05</font>"])
        self.assertFalse([e for e in walk(without) if e.get("element_id") == "dp_by"])

    def test_the_facts_name_who_stopped_it_in_a_group_from_the_clicks_the_record_keeps(self):
        from covey.app.project import dispatch_cards
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            write_json(state / "bot-identity.json", {"owner": OWNER, "owner_name": "李四"})
            save_group(state, GROUP, lambda record: {**record, "active": True, "external": False})
            note_group(state, GROUP, names={MEMBER: "张三"})
            record = {"chat_id": GROUP}
            job = {"cancel_requested_by": "member", "cancel_requested_by_id": MEMBER, "cancel_requested_at": "2026-12-03T06:05:00+00:00"}
            by = dispatch_cards.stopped_by(state, record, job, dispatch_cards.FAILED)
            self.assertRegex(by, r"^张三 · \d\d:\d\d$")
            self.assertEqual(dispatch_cards.stopped_by(state, record, {"cancel_requested_by": "guard"}, dispatch_cards.FAILED), "")
            self.assertEqual(dispatch_cards.stopped_by(state, {"chat_id": "oc_" + "p" * 20}, job, dispatch_cards.FAILED), "")


class StoppedTaskCardTest(unittest.TestCase):
    """B5: the task card's stopped status line gets the grey line under it in a group."""

    def test_who_stopped_it(self):
        from covey.app.clicks.cards import Cards
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            write_json(state / "bot-identity.json", {"owner": OWNER, "owner_name": "李四"})
            save_group(state, GROUP, lambda record: {**record, "active": True, "external": False})
            note_group(state, GROUP, names={MEMBER: "张三"})
            ctx = SimpleNamespace(state_dir=state)
            click = SimpleNamespace(chat_id=GROUP, cancel_requested_by="member", cancel_requested_by_id=MEMBER,
                                    cancel_requested_at="2026-12-03T06:05:00+00:00")
            self.assertRegex(Cards._stopped_by(ctx, click), r"^张三 · \d\d:\d\d$")
            owner = SimpleNamespace(chat_id=GROUP, cancel_requested_by="card", cancel_requested_by_id="",
                                    cancel_requested_at="2026-12-03T06:05:00+00:00")
            self.assertRegex(Cards._stopped_by(ctx, owner), r"^李四 · \d\d:\d\d$")
            web = SimpleNamespace(chat_id=GROUP, cancel_requested_by="web", cancel_requested_by_id="",
                                  cancel_requested_at="2026-12-03T06:05:00+00:00")
            self.assertRegex(Cards._stopped_by(ctx, web), r"^李四 · \d\d:\d\d · 在网页上$")
            guard = SimpleNamespace(chat_id=GROUP, cancel_requested_by="guard", cancel_requested_by_id="", cancel_requested_at="")
            self.assertEqual(Cards._stopped_by(ctx, guard), "")
            private = SimpleNamespace(chat_id="oc_" + "p" * 20, cancel_requested_by="card", cancel_requested_by_id="",
                                      cancel_requested_at="2026-12-03T06:05:00+00:00")
            self.assertEqual(Cards._stopped_by(ctx, private), "")


class LongReplyCapTest(unittest.TestCase):
    """B12: a relay past MAX_PAGES cards is one card with the conclusion and where the whole is."""

    def test_the_cap_card_keeps_the_opening_the_asks_and_a_line_for_the_file(self):
        from covey.app.butler import relay_send
        from covey.cards.pages import MAX_PAGES
        from covey.cards.relay_card import DONE, relay_card
        from covey.cards.pages import fits
        text = "# 结论\n先改 A 再改 B。\n\n" + "\n\n".join(f"## 第 {i} 节\n" + "细节。" * 400 for i in range(120)) + \
               "\n\n## 待你确认\n要不要上线？"
        short = relay_send.capped(text)
        self.assertIn("先改 A 再改 B", short)
        self.assertIn("要不要上线", short)
        self.assertIn(relay_send.FULL_IN_FILE, short)
        self.assertLess(len(short), len(text) // 20)
        built, _ = relay_card("T12", DONE, text=short)
        self.assertTrue(fits(built))
        self.assertEqual(MAX_PAGES, 5)

    def test_saved_send_past_max_pages_falls_back_to_file_and_conclusion_card(self):
        from covey.app.turns import saved_send
        from covey.cards.pages import MAX_PAGES, Page, Paged
        with tempfile.TemporaryDirectory() as folder:
            ctx = SimpleNamespace(state_dir=Path(folder), topic_id="e" * 32, profile=None)
            long_text = "# 结论\n核心改动已完成。\n\n" + ("详细日志。" * 4000)
            fake_pages = Paged(tuple(Page({"schema": "2.0", "body": {"elements": []}}, f"p{i}") for i in range(MAX_PAGES + 1)))
            with mock.patch("covey.app.turns.answer_cards.saved_answer_card",
                            return_value={"schema": "2.0", "body": {"elements": [{"tag": "markdown", "content": "x" * 30000}]}}), \
                    mock.patch("covey.app.turns.answer_cards.saved_answer_pages", return_value=fake_pages):
                out = saved_send.plan(ctx, 7, "done", None, long_text, key="k1", file=False, top=False,
                                      tail=[], head=[], bare=False, files=False, upload_status=None)
            self.assertTrue(out.file)
            self.assertIsNone(out.answer)
            self.assertEqual(out.pages, ())
            self.assertIn("核心改动已完成", texts(out.tail))
            self.assertIn("超过 5 页", texts(out.tail))

    def test_settled_by_supports_general_group_cancellations(self):
        from covey.app.questions.question_display import settled_by
        from covey.cards.question_cards import cancel_reason_text

        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            write_json(state / "bot-identity.json", {"owner": OWNER, "owner_name": "李四"})
            save_group(state, GROUP, lambda rec: {**rec, "active": True, "external": False})
            note_group(state, GROUP, names={MEMBER: "张三"})
            at = 1_700_000_000
            for reason, actor, expected in (
                ("web_stop_group", "", r"^李四 · \d\d:\d\d · 在网页上$"),
                ("web_stop", "", r"^李四 · \d\d:\d\d · 在网页上$"),
                ("switched", MEMBER, r"^张三 · \d\d:\d\d$"),
                ("rewound", MEMBER, r"^张三 · \d\d:\d\d$"),
                ("custom_cancel_group", MEMBER, r"^张三 · \d\d:\d\d$"),
            ):
                rec = {"status": "cancelled", "chat_id": GROUP, "cancel_reason": reason,
                       "cancelled_at": at, **({"cancelled_by_id": actor} if actor else {})}
                self.assertRegex(settled_by(state, rec), expected)
            self.assertEqual(settled_by(state, {"status": "cancelled", "chat_id": GROUP,
                                                "cancel_reason": "stale", "cancelled_at": at}), "")
            self.assertEqual(cancel_reason_text({"cancel_reason": "web_stop", BY_LINE: "李四 · 14:05 · 在网页上"}),
                             "在网页上停了这个话题")

    def test_question_output_apart_caps_at_max_pages(self):
        from covey.app.questions.question_display import QuestionDisplay
        from covey.cards.pages import MAX_PAGES, Page, Paged
        from covey.feishu.messenger import Voice

        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            long_text = "# 结论\n核心改动已完成。\n\n" + "\n\n".join(f"## 第 {i} 节\n" + "细节。" * 400 for i in range(80))
            rec = {"chat_id": "oc_c", "token": "tok1234567890", "topic_id": "a" * 32, "job_id": 7}
            ctx = SimpleNamespace(state_dir=state, profile="p", workdir=state)

            for file_ok, expected_cue in (
                (True, "完整内容已作为文件发在上方"),
                (False, "文件未能发出"),
            ):
                with self.subTest(file_ok=file_ok):
                    events = []
                    sent = []

                    def send_file(fctx, fjob, body):
                        events.append(("file", fjob.chat_id, len(body)))
                        return file_ok

                    def send_msg(profile, chat, text, key, **kw):
                        events.append(("card", chat, key))
                        sent.append((key, text, kw.get("card")))
                        return True

                    harness = SimpleNamespace(voice=Voice("t", "COVEY_TEST"))
                    messenger = SimpleNamespace(send_message=send_msg)
                    display = QuestionDisplay(harness, runtime=SimpleNamespace(state_dir=state, log=lambda *_: None),
                                              messenger=messenger, cards=None, questions=None,
                                              artifacts=SimpleNamespace(send_result_file=send_file))
                    calls = []

                    def fake_pages(text, *args, **kw):
                        calls.append(text)
                        if len(calls) == 1:
                            return Paged(tuple(Page({"schema": "2.0", "body": {"elements": []}}, f"p{i}")
                                               for i in range(MAX_PAGES + 3)))
                        return Paged((Page({"schema": "2.0", "body": {"elements": []}}, text),))

                    with mock.patch("covey.app.questions.question_display.output_pages", side_effect=fake_pages), \
                            mock.patch("covey.app.butler.relay_send.linked", side_effect=lambda *a, **kw: (a[2], a[3])), \
                            mock.patch("covey.app.butler.relay_send.remember_sent"):
                        display.output_apart(ctx, rec, long_text, None, "")
                    self.assertEqual([e[0] for e in events], ["file", "card"])
                    self.assertEqual(len(sent), 1)
                    self.assertIn("核心改动已完成", sent[0][1])
                    self.assertIn(expected_cue, sent[0][1])
                    self.assertNotIn("全文见话题里的文件", sent[0][1])


class QuestionOutputApartWiringTest(QuestionFixture, unittest.TestCase):
    """Real BridgeApp -> Questions -> QuestionDisplay -> Artifacts wiring for >MAX_PAGES top-level output."""

    def test_real_bridge_app_wires_artifacts_and_sends_result_file_before_capped_card(self):
        from covey.cards.pages import MAX_PAGES, Page, Paged

        self.assertIs(self.app.questions.artifacts, self.app.artifacts)
        self.assertIs(self.app.questions.display.artifacts, self.app.artifacts)
        self.assertFalse(hasattr(self.app.harness, "artifacts"))

        long_text = "# 结论\n核心改动已完成。\n\n" + "\n\n".join(f"## 第 {i} 节\n" + "细节。" * 400 for i in range(80))
        rec = {"chat_id": "oc_chat", "token": "tok_wired_1234", "topic_id": self.ctx_topic.topic_id, "job_id": 7}

        for upload_effect, expected_cue, expected_order in (
            ("file_k1", "完整内容已作为文件发在上方", ["upload", "file_msg", "card"]),
            (OSError("disk"), "文件未能发出", ["upload", "card"]),
        ):
            with self.subTest(expected_cue=expected_cue):
                events = []
                sent_cards = []

                def fake_upload(profile, filename, temp_path):
                    events.append(("upload", filename, Path(temp_path).read_text(encoding="utf-8")))
                    if isinstance(upload_effect, Exception):
                        raise upload_effect
                    return upload_effect

                def fake_cardkit(profile, method, path, body, **kw):
                    events.append(("file_msg", path, body))
                    return {"code": 0}

                def fake_send_message(profile, chat, text, key, **kw):
                    events.append(("card", chat, key))
                    sent_cards.append(text)
                    return True

                calls = []

                def fake_pages(text, *args, **kw):
                    calls.append(text)
                    if len(calls) == 1:
                        return Paged(tuple(Page({"schema": "2.0", "body": {"elements": []}}, f"p{i}")
                                           for i in range(MAX_PAGES + 2)))
                    return Paged((Page({"schema": "2.0", "body": {"elements": []}}, text),))

                rec_case = {**rec, "token": f"tok_wired_{len(expected_order)}"}
                with mock.patch("covey.app.artifacts.upload_chat_file", side_effect=fake_upload), \
                        mock.patch.object(self.app.messenger, "cardkit", side_effect=fake_cardkit), \
                        mock.patch.object(self.app.messenger, "send_message", side_effect=fake_send_message), \
                        mock.patch("covey.app.questions.question_display.output_pages", side_effect=fake_pages), \
                        mock.patch("covey.app.butler.relay_send.linked", side_effect=lambda *a, **kw: (a[2], a[3])), \
                        mock.patch("covey.app.butler.relay_send.remember_sent"):
                    self.app.questions.display.output_apart(self.ctx_topic, rec_case, long_text, None, "")

                self.assertEqual([e[0] for e in events], expected_order)
                self.assertIn("核心改动已完成", events[0][2])
                if expected_order[1] == "file_msg":
                    self.assertEqual(events[1][1], "/open-apis/im/v1/messages")
                    self.assertEqual(events[1][2]["msg_type"], "file")
                self.assertEqual(len(sent_cards), 1)
                self.assertIn("核心改动已完成", sent_cards[0])
                self.assertIn(expected_cue, sent_cards[0])
                self.assertNotIn("全文见话题里的文件", sent_cards[0])


if __name__ == "__main__":
    unittest.main()
