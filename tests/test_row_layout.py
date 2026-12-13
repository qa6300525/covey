"""How the rows with buttons lay out on a narrow screen (docs/ui.md 4 话题行, 6 按钮): a topic row's buttons go under its words
(``stretch``), a group of buttons shows at most three bordered ones and the rest as text buttons (the 专项卡, the recovery card)."""
from __future__ import annotations

import json
import unittest

from covey.cards import project_card as pc
from covey.cards import ui
from covey.cards.elements import find_element
from covey.cards.recovery import OTHER_HARNESS, REPORT_KIND, SWITCH_MODEL, result_actions
from covey.cards.topic_actions import SWITCH_OPEN

BUTTON = ui.row_button("去回答", tone="primary", url="https://example.invalid/t1")


def buttons_of(element):
    return [column["elements"][0] for column in element["columns"]]


class TopicRowTest(unittest.TestCase):
    def test_a_row_with_buttons_stacks_them_under_its_words_on_a_narrow_screen(self):
        row = ui.topic_row("waiting", "T505 优化 Bootstrap", "要你定：6 件事", url="https://example.invalid/t505", buttons=[BUTTON])
        outer = row["elements"][0]
        self.assertEqual(outer["flex_mode"], "stretch")
        words, right = outer["columns"]
        self.assertEqual((words["width"], right["width"]), ("weighted", "auto"))
        inner = words["elements"][0]  # The badge and the words stay side by side, as one column.
        self.assertEqual((inner["tag"], inner["flex_mode"], len(inner["columns"])), ("column_set", "none", 2))
        self.assertEqual(right["elements"], [BUTTON])

    def test_a_row_without_buttons_is_as_it_was(self):
        row = ui.topic_row("running", "T505 优化 Bootstrap", "现在：在审", url="https://example.invalid/t505")
        outer = row["elements"][0]
        self.assertEqual((outer["flex_mode"], [column["width"] for column in outer["columns"]]), ("none", ["auto", "weighted"]))

    def test_a_proposal_row_stacks_its_buttons_too(self):
        row = ui.beside([ui.md("提议")], [BUTTON, ui.row_button("不管了", tone="text", value={})])
        self.assertEqual(row["flex_mode"], "stretch")
        self.assertEqual([column["width"] for column in row["columns"]], ["weighted", "auto"])
        self.assertEqual(ui.beside([ui.md("提议")], [])["flex_mode"], "none")


class ProjectButtonsTest(unittest.TestCase):
    def setUp(self):
        import os
        from unittest import mock
        from covey.core import web_sync
        self.enterContext(mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: ""}))

    def project(self, status=pc.RUNNING, **fields):
        return pc.Project(project_id="a1b2c3d4e5f6", lead_topic="f" * 32, name="迁移", status=status, **fields)

    def test_the_card_shows_three_bordered_buttons_and_the_one_that_ends_it_is_a_text_button_under_them(self):
        card = pc.project_card(self.project())
        first, second = find_element(card, "pj_btns"), find_element(card, "pj_btns_more")
        self.assertEqual([button["text"]["content"] for button in buttons_of(first)], ["发消息", "换配置", "停止专项"])
        self.assertEqual([(button["text"]["content"], button["type"]) for button in buttons_of(second)], [("不要专项", "text")])
        self.assertEqual(find_element(card, "pj_down")["value"]["kind"], pc.DOWN_KIND)  # The same click as before.

    def test_the_lead_s_turn_running_makes_four_and_the_switch_goes_down_with_the_ending_one(self):
        card = pc.project_card(self.project(lead_running=True))
        self.assertEqual([button["text"]["content"] for button in buttons_of(find_element(card, "pj_btns"))],
                         ["发消息", "停这一轮", "停止专项"])
        self.assertEqual([button["text"]["content"] for button in buttons_of(find_element(card, "pj_btns_more"))], ["换配置", "不要专项"])
        self.assertEqual(find_element(card, "pj_switch")["value"]["kind"], SWITCH_OPEN)


class RecoveryRowTest(unittest.TestCase):
    def kinds(self, row):
        return [button["value"]["kind"] for button in buttons_of(row)]

    def test_the_row_wraps_and_each_button_is_as_wide_as_its_label(self):
        row = result_actions("t" * 16, 7, "现在重试", stop_kind="bridge_auto_retry_stop", follow_ups=(SWITCH_MODEL, OTHER_HARNESS),
                             route=("claude", 3))
        self.assertEqual((row["element_id"], row["flex_mode"]), ("result_actions", "flow"))
        self.assertEqual({column["width"] for column in row["columns"]}, {"auto"})

    def test_four_buttons_show_three_bordered_and_the_fourth_as_text_with_every_click_kept(self):
        row = result_actions("t" * 16, 7, "现在重试", stop_kind="bridge_auto_retry_stop", follow_ups=(SWITCH_MODEL, OTHER_HARNESS),
                             route=("claude", 3))
        shown = buttons_of(row)
        self.assertEqual([button["text"]["content"] for button in shown], ["现在重试", "停止自动重试", "换个模型", "换个 Harness"])
        self.assertEqual([button["type"] for button in shown], ["default", "default", "default", "text"])
        self.assertEqual(self.kinds(row), ["bridge_job_retry", "bridge_auto_retry_stop", SWITCH_OPEN, SWITCH_OPEN])
        self.assertEqual(shown[3]["value"]["other"], True)

    def test_the_diagnosis_copy_is_always_a_text_button_and_does_not_use_up_a_bordered_one(self):
        row = result_actions("t" * 16, 7, "检查并继续", follow_ups=("diagnose", "split"))
        shown = buttons_of(row)
        self.assertEqual([(button["text"]["content"], button["type"]) for button in shown],
                         [("检查并继续", "default"), ("看原因", "default"), ("拆小再试", "default"), ("复制诊断", "text")])
        self.assertEqual(shown[3]["value"]["kind"], REPORT_KIND)
        self.assertNotIn('"weighted"', json.dumps(row))


class ProjectWebLinkTest(unittest.TestCase):
    """The 专项卡's 打开 Covey: with the web page's address set, a text button on its own row (pj_open) to /projects/<id>
    above 不要专项; without it, none (a deployment without the page draws the card as before)."""

    def test_the_card_opens_its_project_page_only_once_the_address_is_set(self):
        import json as _json
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock
        from covey.cards import project_card
        from covey.core import web_sync

        project = mock.Mock(project_id="pj/1", lead_topic="t" * 32, status="running", lead_running=False)
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: ""}):
            self.assertNotIn("打开 Covey", _json.dumps(project_card.buttons(project), ensure_ascii=False))
        folder = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or None)
        self.addCleanup(folder.cleanup)
        config = Path(folder.name) / "web.json"
        config.write_text(_json.dumps({"page_url": "https://example.invalid/app/x"}))
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(config)}):
            rows = project_card.buttons(project)
        self.assertEqual([row.get("element_id") for row in rows], ["pj_btns", "pj_open", "pj_btns_more"])
        open_row = rows[1]
        link = open_row["columns"][0]["elements"][0]
        self.assertEqual(link["text"]["content"], "打开 Covey")
        self.assertEqual(link["type"], "text")
        self.assertEqual(link["behaviors"][0]["default_url"], "https://example.invalid/app/x/projects/pj%2F1")
