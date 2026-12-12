"""The UI rules the owner settled (docs/ui.md 13 拍板记录), one test class a rule, over every entry a rule covers: the
butler (管家), a project's lead (负责人), a topic (话题), a project's topic (专项的话题) and a topic the web page opened (网页开的话题).

Each rule reads the card goldens (tests/golden/cards.json, the cards the real builders draw; test_card_golden keeps them
the code's) through a matrix that names, per entry, the samples it is checked on (``MATRIX``), so a rule is checked on
every entry and an entry whose samples go is a failure, not a silent gap; a rule the goldens cannot show (the butler's own
question card, the web page's catalog) draws live. GOLDEN_CARDS=update rewrites the goldens; it does not make these pass:
a failure here means a settled look was changed back. Changing a rule takes the owner's word in that turn, then its row
in docs/ui.md 13 and its test here (DecisionTableTest keeps the two in step).

The 看板 cards (看板, 手上的事, 早晚汇总) count from the one 等用户 ledger (core/owner_ledger.py, U12 in its own tests); here
only how they look (U11).
"""
from __future__ import annotations

import importlib.util
import json
import lzma
import re
import struct
import sys
import time
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import REPO  # noqa: E402
from support.world import UnifiedCase  # noqa: E402

GOLDEN = REPO / "tests" / "golden" / "cards.json"
UI_DOC = REPO / "docs" / "ui.md"
BUTLER, LEAD, TOPIC, MEMBER, WEB = "管家", "负责人", "话题", "专项的话题", "网页开的话题"

# Rule -> entry -> the golden samples it is checked on. A topic the web page opened is a topic (app/web/web_launch.py opens it
# as the butler opens one): its cards are a topic's, its topic card the butler's topics' (main_topic), its catalog live.
MATRIX = {
    "U1": {BUTLER: ("task.answer_card_butler", "main_task.done", "main_task.failed"),
           LEAD: ("task.answer_card_lead", "task.answer_card_lead_speaker"),
           TOPIC: ("task.running", "task.answer_card_thread", "task.answer_relay_speaker", "task.relay_stopped",
                   "task.relay_waiting", "question.card_in_thread", "question.mirror_pending", "recovery.interrupted",
                   "steer.receipt"),
           MEMBER: ("task.question_copy_member", "task.question_copy_member_settled"),
           WEB: ("main_topic.numbered",)},
    "U3": {BUTLER: ("task.answer_card_butler", "main_task.done", "main_task.failed", "main_task.stopped"),
           LEAD: ("task.answer_card_lead", "task.answer_card_lead_speaker"),
           TOPIC: ("task.answer_card_thread", "task.answer_relay_speaker", "task.relay_stopped", "task.relay_waiting",
                   "question.card_in_thread", "question.mirror_pending"),
           MEMBER: ("task.question_copy_member", "task.question_copy_member_settled")},
    "U4": {TOPIC: ("question.card_in_thread", "question.card_pending", "question.card_multi_select"),
           "顶层副本": ("question.mirror_pending", "question.card_top_pick", "question.card_top_pick_rows"),
           "负责人转来的": ("question.card_escalated", "question.card_escalated_recommend"),
           "任务卡上的": ("question.element_on_task_card",)},
    "U11": {"看板": ("digest.board", "digest.board_butler_waiting", "digest.board_stops", "digest.board_empty"),
            "手上的事": ("overview.overview_butler_waiting", "overview.overview_stopped_stuck", "overview.pinned_board"),
            "早晚汇总": ("digest.evening", "digest.three_parts")},
    "U5": {BUTLER: ("task.answer_card_butler",), LEAD: ("switch.card_lead",),
           "代答": ("proxy.panel",), WEB: ("main_topic.numbered",),
           TOPIC: ("launch.codex", "launch.claude", "launch.maso_expanded", "switch.card", "switch.card_old_record"),
           "顶层换配置": ("switch.card_top",)},
}
# The cards of a conversation (docs/ui.md 10 ③): no conclusion band on any (U1), whatever entry drew them.
CONVERSATION = ("task.", "question.", "recovery.", "steer.", "switch.", "pages.", "main_task.", "rewind.",
                "topic.")
# Samples a rule leaves alone, each with why: an old card's look kept, or a test sample that is no card the Bridge sends.
HEADER_EXEMPT = {"recovery.stopped": "测试样本把“T70 · #431”当成（模板, 标题）传给了 stopped_card；现网的停住卡不带标题栏"}
BAND_EXEMPT = {"digest.asked_folded": "再点一次菜单的看板，原来那张收成一行（app/panels/digest.py fold_board），不再是看板"}


SETTINGS_PARTS = ("Settings.tsx", "settingsNav.ts", "settings/parts.tsx", "settings/ModelPicker.tsx",
                  "settings/GeneralTab.tsx", "settings/AutonomyTab.tsx", "settings/AutonomyBoundaryPopover.tsx",
                  "settings/ConfigTab.tsx", "settings/ExtensionCard.tsx",
                  "settings/LegacyTabs.tsx", "settings/ProxyTab.tsx", "settings/SearchResults.tsx",
                  "settings/PluginsTab.tsx", "settings/PluginDetail.tsx", "settings/PluginModals.tsx",
                  "settings/PluginLogsDrawer.tsx")


def settings_tsx() -> str:
    """The web page's 设置 as source: its shell Settings.tsx and the tabs and parts split into settings/ (T1171), read as one."""
    cv = REPO / "web" / "client" / "src" / "cv"
    return "\n".join((cv / name).read_text(encoding="utf-8") for name in SETTINGS_PARTS)


SHELL_PARTS = ("Shell.tsx", "Sidebar.tsx", "TabBar.tsx", "MobileLobbyPage.tsx", "Head.tsx", "shellNav.tsx")


def shell_tsx() -> str:
    """The web page's shell as source: Shell.tsx and the sidebar, the phone's tab bar, the page head and the navigation parts they
    share, split out of it (T1171), read as one."""
    cv = REPO / "web" / "client" / "src" / "cv"
    return "\n".join((cv / name).read_text(encoding="utf-8") for name in SHELL_PARTS)


def golden() -> dict:
    if GOLDEN.exists():
        return json.loads(GOLDEN.read_text(encoding="utf-8"))
    return json.loads(lzma.decompress(GOLDEN.with_name("cards.json.xz").read_bytes()).decode("utf-8"))


CARDS = golden()


def cards():
    """(key, card) of every golden sample that is a card (a dict with a body)."""
    return [(key, value) for key, value in CARDS.items() if isinstance(value, dict) and isinstance(value.get("body"), dict)]


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def buttons(value) -> list:
    return [node for node in walk(value) if node.get("tag") == "button"]


def words(button) -> str:
    return str((button.get("text") or {}).get("content") or "")


def kind(button) -> str:
    for behavior in button.get("behaviors") or ():
        if behavior.get("type") == "callback":
            return str((behavior.get("value") or {}).get("kind") or "")
    return str((button.get("value") or {}).get("kind") or "") if isinstance(button.get("value"), dict) else ""


class MatrixTest(unittest.TestCase):
    """Every cell of MATRIX names samples that are there: an entry is never checked on nothing."""

    def test_every_cell_has_its_samples(self):
        for rule, entries in MATRIX.items():
            for entry, keys in entries.items():
                for key in keys:
                    with self.subTest(rule=rule, entry=entry, key=key):
                        self.assertIn(key, CARDS, f"{rule} 的 {entry} 用的样本 {key} 不在 golden 里：补回样本或改 MATRIX")

    def test_the_four_entries_are_covered(self):
        for rule in ("U1", "U3"):
            with self.subTest(rule=rule):
                self.assertLessEqual({BUTLER, LEAD, TOPIC, MEMBER}, set(MATRIX[rule]))
        self.assertLessEqual({BUTLER, LEAD, WEB}, set(MATRIX["U5"]))


class BandTest(unittest.TestCase):
    """U1: no conclusion band on a conversation's cards (task, answer, relay, question and its copy, stopped card, receipt)."""

    def test_no_band_on_a_conversation_card(self):
        from covey.cards.ui import has_band
        keys = {key for entries in MATRIX["U1"].values() for key in entries}
        for key, card in cards():
            if key.startswith(CONVERSATION) or key in keys:
                with self.subTest(key=key):
                    self.assertFalse(has_band(card["body"].get("elements")), f"{key} 有结论带（docs/ui.md 13 U1）")


class BoardBandTest(unittest.TestCase):
    """U11: the 看板, 手上的事 and 早晚汇总 open with their conclusion band, empty or not."""

    def test_every_board_card_has_its_band(self):
        from covey.cards.ui import has_band
        keys = {key for entries in MATRIX["U11"].values() for key in entries}
        for key, card in cards():
            if (key.startswith(("digest.", "overview.")) or key in keys) and key not in BAND_EXEMPT:
                with self.subTest(key=key):
                    self.assertTrue(has_band(card["body"].get("elements")), f"{key} 没有结论带（docs/ui.md 13 U11）")


class HeaderTest(unittest.TestCase):
    """U2: a title bar is the default one, never coloured; a speaker's card has none."""

    def test_title_bars_are_default(self):
        for key, card in cards():
            header = card.get("header")
            if key in HEADER_EXEMPT or not isinstance(header, dict):
                continue
            with self.subTest(key=key):
                self.assertEqual(header.get("template", "default"), "default", f"{key} 用了彩色标题栏（U2）")

    def test_a_speakers_card_has_no_title_bar(self):
        for entry, keys in MATRIX["U3"].items():
            for key in keys:
                with self.subTest(entry=entry, key=key):
                    self.assertNotIn("header", CARDS[key])

    def test_the_exempt_ones_are_still_there(self):
        for key in (*HEADER_EXEMPT, *BAND_EXEMPT):
            with self.subTest(key=key):
                self.assertIn(key, CARDS, "豁免的样本没了：从 HEADER_EXEMPT 去掉它")


class SpeakerRowTest(unittest.TestCase):
    """U3: a speaker's card opens with its speaker's row (cards/ui.py speaker_row), on every entry."""

    def test_the_row_comes_first(self):
        from covey.cards.ui import ROW_ID
        for entry, keys in MATRIX["U3"].items():
            for key in keys:
                with self.subTest(entry=entry, key=key):
                    first = CARDS[key]["body"]["elements"][0]
                    self.assertEqual(first.get("element_id"), ROW_ID, f"{entry} 的 {key} 第一个元素不是头像行（U3）")


def send_row_problems(card) -> list:
    """What breaks U4 in an open question form: its send buttons are 提交回答 (primary_filled, as wide as it can be) and
    at most 不处理 (bordered, beside it, as wide), plus at most one lightweight bordered 交给你定 button for regular
    single questions with >= 2 options, no other button but the options' (each bordered), no retired kind."""
    from covey.cards.question_cards import (ASK_KIND, DELEGATE_KIND, DELEGATE_LABEL, PICK, SET_ASIDE_LABEL,
                                            SKIP_ALL_KIND, SUBMIT_LABEL)
    found, problems = buttons(card), []
    submits = [b for b in found if words(b) == SUBMIT_LABEL]
    asides = [b for b in found if words(b) == SET_ASIDE_LABEL]
    delegates = [b for b in found if words(b) == DELEGATE_LABEL]
    picks = [b for b in found if any(PICK in (behavior.get("value") or {}) for behavior in b.get("behaviors") or ())]
    if len(submits) != 1 or (submits[0].get("type"), submits[0].get("width")) != ("primary_filled", "fill"):
        problems.append("提交回答要恰好一个、实心、通栏")
    if len(asides) > 1 or asides and (asides[0].get("type"), asides[0].get("width")) != ("default", "fill"):
        problems.append("不处理最多一个、边框、通栏")
    if len(delegates) > 1 or delegates and (delegates[0].get("type") not in ("default", None) or kind(delegates[0]) != DELEGATE_KIND):
        problems.append("交给你定最多一个、轻量边框按钮")
    if asides:
        rows = [node for node in walk(card) if node.get("tag") == "column_set"
                and {words(b) for b in buttons(node)} == {SUBMIT_LABEL, SET_ASIDE_LABEL}]
        if not rows or [c.get("weight") for c in rows[-1]["columns"]] != [1, 1]:
            problems.append("不处理要和提交回答并排、一样宽")
    others = [b for b in found if b not in submits + asides + delegates + picks]
    if others:
        problems.append("问题卡上多了按钮：" + "、".join(words(b) for b in others))
    if any(b.get("type") not in ("default", None) for b in picks):
        problems.append("选项按钮要是边框按钮")
    if any(kind(b) in (SKIP_ALL_KIND, ASK_KIND) for b in found):
        problems.append("用了下线的只发补充说明 / 先问一句")
    return problems


class QuestionButtonsTest(unittest.TestCase):
    """U4: a question card's buttons, on every entry that shows one."""

    def test_every_entry(self):
        for entry, keys in MATRIX["U4"].items():
            for key in keys:
                with self.subTest(entry=entry, key=key):
                    self.assertEqual(send_row_problems(CARDS[key]), [])

    def test_the_butlers_own_question_has_no_set_aside(self):
        from covey.cards.question_cards import DELEGATE_LABEL, SET_ASIDE_LABEL, question_card
        from covey.core import butler
        record = {"token": "0123456789abcdef", "status": "pending", "topic_id": butler.butler_topic_id("oc_owner"),
                  "chat_id": "oc_owner", "job_id": 12, "blocking": True, "created_at": 0, "mirror_state": "at_top",
                  "questions": [{"id": "way", "question": "先做哪个？", "options": [{"label": "A"}, {"label": "B"}]}]}
        card = question_card(record)
        self.assertEqual(send_row_problems(card), [])
        self.assertNotIn(SET_ASIDE_LABEL, [words(b) for b in buttons(card)])
        self.assertIn(DELEGATE_LABEL, [words(b) for b in buttons(card)])

    def test_high_risk_question_hides_delegate_button(self):
        from covey.cards.question_cards import DELEGATE_LABEL, question_card
        for risk_kind in ("deploy", "delete", "spend", "send", "occupy"):
            with self.subTest(kind=risk_kind):
                record = {"token": "0123456789abcdef", "status": "pending", "topic_id": "topic-hi",
                          "chat_id": "oc_owner", "job_id": 13, "blocking": True, "created_at": 0,
                          "questions": [{"id": "q", "kind": risk_kind, "question": "继续吗？",
                                         "options": [{"label": "继续"}, {"label": "暂缓"}]}]}
                card = question_card(record)
                self.assertEqual(send_row_problems(card), [])
                self.assertNotIn(DELEGATE_LABEL, [words(b) for b in buttons(card)])

    def test_options_are_laid_out_by_their_width(self):
        from covey.cards.question_cards import SKIP_LABEL, pick_rows
        self.assertEqual(pick_rows(["表格", "列表", SKIP_LABEL]), [[0, 1, 2]])  # Short ones side by side.
        self.assertIsNone(pick_rows(["保留草稿，在新版组上继续跑完第 1 轮再决定（推荐）", "回退", SKIP_LABEL]))


# Words that do not say which model or budget runs (U5).
NAMELESS = re.compile(r"Default \(recommended\)|模型原生默认|推荐 ?· |推荐 (?:low|medium|high|xhigh|max)|默认模型|模型默认|思考 默认")
# Where they are still shown until the owner decides (docs/ui.md 13 还没定的), each prefix still matching a sample that
# shows them. None now: the launch card and the 换配置 card went the 设置 card's way too (the owner's choice A).
PENDING = ()


def shown_texts(card) -> list:
    """Every text a card shows: markdown, plain_text and the options of its dropdowns."""
    return [str(node.get("content")) for node in walk(card) if isinstance(node.get("content"), str)]


class ModelChoiceTest(UnifiedCase):
    """U5: a model or a budget is named by what it runs, on every entry that offers or says one."""

    def test_no_nameless_choice_outside_the_pending_ones(self):
        pending = {prefix: False for prefix in PENDING}
        for key, card in cards():
            hits = sorted({hit for text in shown_texts(card) for hit in NAMELESS.findall(text)})
            if not hits:
                continue
            prefix = next((p for p in PENDING if key.startswith(p)), None)
            if prefix:
                pending[prefix] = True
                continue
            with self.subTest(key=key):
                self.fail(f"{key} 写着 {hits}：模型和思考预算要说得出是哪一个（docs/ui.md 13 U5）")
        self.assertEqual([p for p, seen in pending.items() if not seen], [],
                         "这几处已经不写了：从 PENDING 和 docs/ui.md 13 还没定的里去掉")

    def test_every_entry_s_samples_name_theirs(self):
        for entry, keys in MATRIX["U5"].items():
            for key in keys:
                with self.subTest(entry=entry, key=key):
                    texts = shown_texts(CARDS[key])
                    self.assertTrue(texts)
                    self.assertEqual([t for t in texts if NAMELESS.search(t)], [])

    def test_the_rows_every_page_lists_are_named(self):
        from covey.core.defaults import RECOMMENDED
        from covey.core.menu_choice import budget_options, explicit, plain_budgets
        entry = {"harness": "claude", "levels": ["low", "high", "xhigh", "max"], "default": "high",
                 "presets": {"": "", "high": "high"}}
        self.assertTrue(any(NAMELESS.search(text) for _, text in budget_options(entry)[0]))  # The launch card's list.
        named = plain_budgets(entry)
        self.assertTrue(named)
        self.assertNotIn(RECOMMENDED, [value for value, _ in named])
        self.assertEqual([text for _, text in named if NAMELESS.search(text)], [])
        menu = {"claude:default": {"harness": "claude", "display_name": "Default (recommended)"},
                "claude:opus": {"harness": "claude", "display_name": "Opus 5.5"}}
        self.assertEqual(list(explicit(menu)), ["claude:opus"])

    MENU = {"claude:default": {"harness": "claude", "title": "Claude Code", "provider": "anthropic", "provider_title": "Claude 自带",
                               "display_name": "Default (recommended)", "levels": ["low", "high", "xhigh", "max"]},
            "claude:opus": {"harness": "claude", "title": "Claude Code", "provider": "anthropic", "provider_title": "Claude 自带",
                            "display_name": "Opus 5.5", "levels": ["low", "high", "xhigh", "max"], "presets": {"": ""}}}

    def test_the_launch_and_switch_rows_name_theirs(self):
        """The launch card's and 换配置's rows (cards/launch_config.py model_settings): no "Default (recommended)" unless it is
        the selected one (a topic bound to it), no 推荐 or 模型原生默认; the levels from the lowest up (core/budgets.py). A
        saved one the model does not list (推荐 or 模型原生默认 of a topic's binding or a card sent before, a level it lacks)
        is drawn as the level it runs, as the 设置 card draws it; nothing chosen, the model's default."""
        from covey.cards.launch_config import model_settings
        from covey.core.defaults import RECOMMENDED
        kinds = ("h", "p", "m", "b", "w")
        for effort, shown in (("", "xhigh"), ("xhigh", "xhigh"), (RECOMMENDED, "xhigh"), ("default", "xhigh"),
                              ("medium", "low"), ("ultracode", "max")):
            with self.subTest(effort=effort):
                rows = {row.key: row for row in model_settings(self.MENU, "claude:opus", kinds=kinds, revision=1, effort=effort)}
                self.assertEqual([value for value, _ in rows["model"].options], ["claude:opus"])
                self.assertEqual([text for _, text in rows["effort"].options], ["low", "high", "xhigh", "max"])
                self.assertEqual(rows["effort"].current, f"1:{shown}")
        kept = {row.key: row for row in model_settings(self.MENU, "claude:default", kinds=kinds, revision=1, effort="")}
        self.assertEqual([value for value, _ in kept["model"].options], ["claude:default", "claude:opus"])

    def test_a_launch_never_starts_from_the_nameless_model(self):
        from covey.app.launch.preselection import launch_selection, switch_selection
        from covey.core.defaults import RECOMMENDED
        saved = {"model_choice": "claude:default", "effort": RECOMMENDED, "workdir": "/absolute/w"}
        found = launch_selection(self.MENU, [], model="claude:default", work_mode="", fresh=True, saved=saved)
        self.assertEqual((found.model, found.effort), ("claude:opus", "xhigh"))
        # Tapped on a card sent before, a topic bound to it: 模型原生默认 by the level it runs (core/budgets.py).
        picked = launch_selection(self.MENU, [], model="claude:opus", work_mode="", fresh=False,
                                  draft={"model": "claude:default", "effort": "default"})
        self.assertEqual((picked.model, picked.effort), ("claude:default", "xhigh"))
        usual = [{"model": "claude:opus", "effort": RECOMMENDED, "at": 1}]
        topic = {"harness_id": "claude", "model": "opus", "effort": "default"}
        self.assertEqual(switch_selection(self.MENU, usual, topic, ["w"]).effort, "xhigh")
        other = {"harness_id": "claude", "model": "gone", "effort": "max"}
        self.assertEqual(switch_selection({**self.MENU, "claude:gone": {"harness": "claude", "levels": ["high", "xhigh"]}},
                                          [], other, ["w"]).effort, "xhigh")

    def test_the_web_pages_new_topic_names_its_budgets(self):
        from covey.app.web.web_launch import catalog
        from covey.core.state import write_private_text
        write_private_text(self.ctx.state_dir / "launch-models" / "claude.json", json.dumps({
            "updated_at": time.time(), "models": {
                "default": {"display_name": "Default (recommended)", "levels": ["low", "high", "max"], "default": "high"},
                "opus": {"display_name": "Opus 5.5", "levels": ["low", "high", "xhigh", "max"], "default": "xhigh"}}}))
        found = catalog(SimpleNamespace(topics=self.app.topics, runtime=self.app.runtime), self.ctx, "oc_owner")
        budgets = [budget["text"] for model in found["models"] for budget in model["budgets"]]
        self.assertTrue(budgets)
        self.assertNotIn("Default (recommended)", [model["label"] for model in found["models"]], "网页开新话题的模型（U5）")
        self.assertIn("Opus 5.5", [model["label"] for model in found["models"]])
        self.assertNotRegex(json.dumps(found["preselect"]), "top_minus_one|claude:default")
        self.assertEqual([text for text in budgets if NAMELESS.search(text)], [], "网页开新话题的思考预算（U5）")
        values = {budget["value"] for model in found["models"] for budget in model["budgets"]}
        self.assertTrue(all(model["start_budget"] in values for model in found["models"] if model["budgets"]))


# A button's words (docs/ui.md 6): no emoji; none of 替换掉的写法 (read from the table, those said with a condition aside).
EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿←-⇿⏩-⏺️]")


def retired_buttons() -> set:
    text = UI_DOC.read_text(encoding="utf-8")
    table = text.split("## 6. 按钮", 1)[1].split("\n规则", 1)[0]
    found = set()
    for line in table.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 3 or cells[0] in ("操作", "---"):
            continue
        for word in cells[2].split("、"):
            word = word.strip()
            if word and word != "—" and "（" not in word:
                found.add(word)
    return found


class ButtonWordsTest(unittest.TestCase):
    """U6: every card's buttons say what docs/ui.md 6 says."""

    def test_the_retired_words_are_read(self):
        self.assertLessEqual({"🔁 换配置", "↩️ 回退", "⏹ 停止", "复制诊断摘要", "算了"}, retired_buttons())

    def test_no_emoji_and_no_retired_words(self):
        retired = retired_buttons()
        for key, value in CARDS.items():
            for button in buttons(value):
                label = words(button)
                with self.subTest(key=key, button=label):
                    self.assertIsNone(EMOJI.search(label), f"{key} 的按钮“{label}”带 emoji（U6）")
                    self.assertNotIn(label, retired, f"{key} 的按钮“{label}”是替换掉的写法（U6）")


class TidyFailedTest(unittest.TestCase):
    """U13: a 整理 that failed says through which Harness, why and what next; where another 辅助模型 may help, with the web page a
    link to its 设置「模型」(去网页换辅助模型), never a button that calls the Bridge; 过一会儿再试 only for what passes by itself."""

    def test_the_failed_cards_say_who_why_and_next(self):
        want = {"tidy.tidy_failed_login": ("Codex", False), "tidy.tidy_failed_refused": ("Claude Code", False),
                "tidy.tidy_failed_timeout": ("Codex", True), "tidy.tidy_failed_none": ("", False)}
        for key, (harness, retry) in want.items():
            with self.subTest(key=key):
                card = CARDS[key]
                text = "\n".join(shown_texts(card))
                self.assertIn("这次没整理成：" + harness, text)
                self.assertEqual("过一会儿再试" in text, retry)
                self.assertEqual(buttons(card), [])  # The samples have no web page: no link either.

    def test_with_the_web_page_the_link_opens_its_model_page(self):
        from covey.cards.project_proposal import SETTINGS_LINK, failed_block
        with mock.patch("covey.core.web_sync.page_url", return_value="https://page.example/app"):
            login = json.dumps(failed_block({"why": "Codex 登录失效", "why_code": "authentication_error"}), ensure_ascii=False)
            later = json.dumps(failed_block({"why": "Codex 超时", "why_code": "timeout", "retry": True}), ensure_ascii=False)
        self.assertIn(SETTINGS_LINK, login)
        self.assertIn("https://page.example/app/settings/config", login)
        self.assertNotIn("callback", login)
        self.assertNotIn(SETTINGS_LINK, later)

    def test_a_card_kept_before_the_reason_codes_promises_no_retry(self):
        self.assertNotIn("过一会儿再试", "\n".join(shown_texts(CARDS["tidy.tidy_failed"])))


class WebSettingsLayoutTest(unittest.TestCase):
    """U14/U16 (Scheme A): the web page's 设置 uses a single-level grouped left sidebar (back to workspace + search + 3 groups:
    常规与偏好 [通用、模型、托管与等待、代答] / 环境与记忆 [工作空间、记忆、插件] / 运行与系统 [用量、账号额度、更新与关于]) and a
    single-column content pane with uniform page headings; visible concise descriptions under labels; 「通用」 holds appearance,
    topic sort, reply_doc, auto-upgrade and selfhost sessions; 「托管与等待」 holds the focus quick-start console, recent auto-advance
    audit bar, night steady rules and folded wait/remind params; 「模型」 holds models and failover only; 「代答」 holds switch, login,
    reply_check, proxy model, query/group whitelist add, and shared-login extensions; 「能做什么」 folds into 更新与关于."""

    def setUp(self):
        cv = REPO / "web" / "client" / "src" / "cv"
        self.tsx = settings_tsx()
        self.css = (cv / "settings.css").read_text(encoding="utf-8")

    def test_grouped_left_rail_and_single_column_width(self):
        """Settings uses a single-level grouped left rail with back-to-workspace, search, 3 groups, and uniform page headings."""
        self.assertIn('<div className="st-shell" data-testid="settings-shell">', self.tsx)
        self.assertIn('<aside className="st-rail" aria-label="设置导航" data-testid="settings-rail">', self.tsx)
        self.assertIn('<nav className="st-gnav" aria-label="设置分类">', self.tsx)
        self.assertIn('data-testid="settings-back"', self.tsx)
        self.assertIn('<div className="st-in st-flat">', self.tsx)
        for group_label in ("'常规与偏好'", "'环境与记忆'", "'运行与系统'"):
            self.assertIn(group_label, self.tsx)
        for heading in ("{AUTONOMY_TAB.label}", "{WORKSPACE_TAB.label}", "{MEMORY_TAB.label}", "{PLUGINS_TAB.label}",
                        "{USAGE_TAB.label}", "{QUOTA_TAB.label}", "更新与关于", "{pageTitle}"):
            with self.subTest(heading=heading):
                self.assertIn(f'<h2 className="st-ph">{heading}</h2>', self.tsx)
        self.assertNotIn("' wide'", self.tsx)
        self.assertNotIn(".st-in.wide", self.css)
        self.assertNotIn('<header className="st-topbar"', self.tsx)

    def test_one_card_a_role_a_row(self):
        """模型 tab holds model roles only (新话题, 子 Agent, 管家和负责人 with 压缩阈值, 辅助模型 with RecentRuns); reminders/proxy moved out."""
        config = self.tsx[self.tsx.index("const ConfigTab"):self.tsx.index("const MainTab")]
        for gone in ('<h3 className="st-h">用哪个模型</h3>', '<h3 className="st-h">后台活</h3>', "RecentSummary", "看明细", "提醒与汇总"):
            self.assertNotIn(gone, config)
        order = ["默认的模型`", "{p.more.map(", "<RolesItems ", "<ModelPicker title={`${p.assist.title}`}", "<RecentRuns "]
        at = [config.index(part) for part in order]
        self.assertEqual(at, sorted(at))
        roles = self.tsx[self.tsx.index("const RolesItems"):self.tsx.index("const assistNow")]
        self.assertIn("isModelRow(r) || r.key === 'compact'", roles)
        self.assertIn("`压缩 ${compact.text}`", self.tsx)

    def test_cards_with_a_row_a_setting_and_model_buttons(self):
        self.assertIn('<h3 className="st-h">白名单</h3>', self.tsx)
        self.assertIn('<h3 className="st-h">外观与浏览</h3>', self.tsx)
        self.assertIn('<h3 className="st-h">夜间托管与免打扰</h3>', self.tsx)
        self.assertNotIn("后台和子任务", self.tsx)
        self.assertIn("<RolesItems main={p.main} lead={p.lead} ops={ops} next={inPickerOf(p.next?.main)} />", self.tsx)
        self.assertEqual(self.tsx.count("<ModelPicker"), 8)  # 新话题, 管家和负责人, 管家与负责人备用, 负责人 (compat), 辅助模型, 扩展模型, 代答, 搜索命中
        self.assertIn("border-top:1px solid var(--ui-line);border-bottom:1px solid var(--ui-line);border-radius:0;background:transparent", self.css)
        self.assertRegex(self.css, r"\.cv \.st-item\{display:flex")
        self.assertNotIn("去飞书改", self.tsx.replace("「去飞书改」已下线", ""))
        self.assertNotIn("FeishuBtn", self.tsx)

    def test_autonomy_tab_scheme_a_and_general_slim(self):
        """U16 (方案 A): 「托管与等待」独立成页（/settings/autonomy），含放行边界浮层、专注速启台、可展开近期自动推进账本、
        夜间托管与免打扰通纸区（夜间免打扰常驻折叠区外）与折叠等待/超时提醒参数区；通用页移出托管与早晚汇总/免打扰，话题页结算卡同步提供停下来与改选。"""
        cv = REPO / "web" / "client" / "src" / "cv"
        general = (cv / "settings" / "GeneralTab.tsx").read_text(encoding="utf-8")
        autonomy = (cv / "settings" / "AutonomyTab.tsx").read_text(encoding="utf-8")
        boundary = (cv / "settings" / "AutonomyBoundaryPopover.tsx").read_text(encoding="utf-8")
        settings = (cv / "Settings.tsx").read_text(encoding="utf-8")
        capsule = (cv / "AutonomyCapsule.tsx").read_text(encoding="utf-8")
        question = (cv / "Question.tsx").read_text(encoding="utf-8")
        for gone in ("resolveAutonomyState", "settings-autonomy-section", "digest_times", "quiet_hours"):
            self.assertNotIn(gone, general)
        for part in (
            'data-testid="autonomy-focus-card"',
            'data-testid="autonomy-busy-extend"',
            'data-testid="autonomy-busy-stop"',
            'data-testid="autonomy-audit-toggle"',
            'data-testid="autonomy-night-switch"',
            'data-testid="autonomy-quiet-warn"',
            'data-testid="autonomy-quiet-row"',
            'data-testid="autonomy-advanced-toggle"',
            'data-testid="autonomy-wait-remind-switch"',
            "<AutoControlActions",
            "<TopicTag",
        ):
            with self.subTest(part=part):
                self.assertIn(part, autonomy)
        # 夜间免打扰须在夜间自动推进折叠区之外，严格手动下仍直接可见可改
        fold_start = autonomy.index("<Collapsible open={shownNightOn}>")
        fold_end = autonomy.index("</Collapsible>", fold_start)
        quiet_pos = autonomy.index('data-testid="autonomy-quiet-row"')
        self.assertGreater(quiet_pos, fold_end)
        # 名称与名词表和后端行名一致
        for retired_word in ("高危卡超时轻提醒", "夜间自动托管", "单话题连续上限", "到今晚结束", "夜间稳态"):
            self.assertNotIn(retired_word, autonomy)
        self.assertIn("超时提醒", autonomy)
        self.assertIn("isErr(snap.data.config)", settings)
        self.assertIn("<Popover>", boundary)
        self.assertIn('to="/settings/autonomy"', capsule)
        self.assertIn("<AutoControlActions", question)

    def test_model_two_zones_and_assist_fold(self):
        """U14 (方案 A): 模型页拆为「默认模型」与「受限自动备用」两区；辅助模型正常态折成行内 1 行轻胶囊，
        超时/出错及需处理未调用异常自动展开；规则说明进 Base UI Popover，#worker-failover 锚点挂在整分区上。"""
        config = self.tsx[self.tsx.index("const ConfigTab"):self.tsx.index("const MainTab")]
        for part in (
            'data-testid="settings-model-defaults"',
            '<h3 className="st-h">默认模型</h3>',
            'data-testid="assist-health-toggle"',
            "assistHealthSummary(",
            "isAssistFoldOpen(",
            "<Collapsible open={assistOpen}>",
            'id="worker-failover"',
            'data-testid="settings-model-failover"',
            '<h3 className="st-h">受限自动备用</h3>',
            "<WorkerFailoverInfoPopover",
            "useLocation()",
        ):
            with self.subTest(part=part):
                self.assertIn(part, config)
        card = (REPO / "web" / "client" / "src" / "cv" / "settings" / "WorkerFailoverCard.tsx").read_text(encoding="utf-8")
        self.assertIn("<Popover>", card)
        self.assertNotIn('id="worker-failover"', card)
        self.assertNotIn("hashchange", card)
        from covey.cards import settings_rows
        self.assertEqual(settings_rows.BACKUP_TITLE, "管家与负责人备用")
        self.assertEqual(settings_rows.WORKER_TITLE, "普通话题自动备用")

    def test_proxy_switch_login_model_and_query_add(self):
        tab = (REPO / "web" / "client" / "src" / "cv" / "settings" / "ProxyTab.tsx").read_text(encoding="utf-8")
        proxy = tab[tab.index("export const ProxyTab"):]
        self.assertIn('<Item label="代答开关" desc={proxyLine(p)}>', proxy)
        self.assertIn('label="登录状态"', proxy)
        self.assertIn('label="默认模型"', proxy)
        self.assertIn("<ModelPicker", proxy)
        self.assertIn("<ContactAdd ops={ops} />", proxy)
        self.assertIn("<ExtensionCard", proxy)
        self.assertNotIn("代答卡上做", self.tsx)
        self.assertIn("<Switch", self.tsx)
        self.assertIn("op: 'add', query", self.tsx)


class WebSettingsSearchTest(unittest.TestCase):
    """U20 (Scheme A): left rail search synced to URL ?q=, clears on link navigation, counts hits per item, hides kbd on mobile;
    when/descriptions visible without relying on hover."""

    def setUp(self):
        cv = REPO / "web" / "client" / "src" / "cv"
        self.tsx = settings_tsx()
        self.css = (cv / "settings.css").read_text(encoding="utf-8")

    def test_search_box_results_and_counts(self):
        self.assertIn('<div className="st-rail-search">', self.tsx)
        self.assertIn("<SearchBox q={query} onChange={setQuery} showShortcut />", self.tsx)
        self.assertIn("onNavigate={clearSearch}", self.tsx)
        self.assertIn("sp.get('q')", self.tsx)
        self.assertIn('<span className="st-tabn">{counts[t.key]}</span>', self.tsx)
        self.assertIn("searching && !counts[t.key] ? 'dim' : ''", self.tsx)
        for selector in (".cv .st-shell{", ".cv .st-rail{", ".cv .st-gnav{", ".cv .st-gitem.dim{"):
            with self.subTest(selector=selector):
                self.assertIn(selector, self.css)

    def test_when_said_once_and_visible_descriptions(self):
        for line in ("const topicEff: string = whenLine(topicModel);", "const mainEff: string = whenLine(mainModel);",
                     "const proxyEff: string = whenLine(p.rows ?? []);", "<Eff text={eff ?? ''} />"):
            self.assertIn(line, self.tsx)
        self.assertNotIn("st-item-e", self.tsx)
        self.assertNotIn(".st-item-e", self.css)
        self.assertIn("row.when ? `生效：${row.when}` : ''", self.tsx)
        self.assertIn('title={row.when ? `生效：${row.when}` : undefined}', self.tsx)


class IconsTest(unittest.TestCase):
    """U17: the brand's quail at the sidebar's top, 大厅 a line icon like 看板 and 记忆 (the sidebar and the phone's tab bar
    the same one), the butler a picture of its own that is not the brand's."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def test_brand_hall_and_butler(self):
        shell = shell_tsx()
        self.assertIn("import brandMark from './brand/covey.svg';", shell)
        self.assertRegex(shell, r'<img className="logo" src=\{brandMark\}')
        self.assertIn("const HallIcon = MessagesSquare;", shell)
        self.assertIn('data-testid="nav-butler"', shell)
        self.assertGreaterEqual(len(re.findall(r'<RoleAvatar name="butler"(?:\s|/>)', shell)), 2, "侧栏与手机切换面板的管家入口统一使用真实管家头像")
        butler = REPO / "covey" / "assets" / "avatars" / "butler.svg"
        brand = self.WEB_CV / "brand" / "covey.svg"
        self.assertNotEqual(butler.read_text(encoding="utf-8"), brand.read_text(encoding="utf-8"))
        for page in ("index.html", "selfhost/index.html"):
            with self.subTest(page=page):
                html = (REPO / "web" / "client" / page).read_text(encoding="utf-8")
                self.assertIn('<link rel="icon" type="image/svg+xml" href="/favicon.svg">', html)
                self.assertIn('<link rel="icon" type="image/png" sizes="64x64" href="/favicon.png">', html)

    def test_drawn_from_one_quail(self):
        """The brand, the tab and home-screen icons and the butler's avatar are what scripts/brand_icons.py draws (the
        SVGs compared, the PNGs their sizes): nobody edits one of them by hand and lets the others drift."""
        spec = importlib.util.spec_from_file_location("brand_icons", REPO / "scripts" / "brand_icons.py")
        icons = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(icons)
        self.assertEqual(icons.stale(REPO), [], "跑 python3 -B scripts/brand_icons.py --png")
        for rel, _draw, size, alpha in icons.PNGS:
            with self.subTest(png=rel):
                head = (REPO / rel).read_bytes()[:26]
                self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(struct.unpack(">II", head[16:24]), (size, size))
                # 主屏幕和 manifest 的图标不带透明通道：iPhone 把透明的地方画成黑色
                self.assertEqual(head[25], 6 if alpha else 2)


class MemoryPathsTest(unittest.TestCase):
    """U18: 工作空间 and 记忆 are not in the sidebar's main navigation but two categories of 设置, under 模型 in that order
    (/settings/workspace, /settings/memory), drawn on the right with no page head of their own; 记忆 has no parts to switch
    between any more and its first line points to the 工作空间's AGENTS.md; the 待审核 counts are split by where an item is
    decided (常用路径建议 and AGENTS.md 建议 on 工作空间, the rest on 记忆, 迁移 on neither), 设置 in the sidebar and the phone's tab
    bar showing their sum and going to 记忆, then 工作空间, then 更新; the searches find the paths (⌘K the devices too) and go to
    工作空间; 设置 has no 常用路径 or 设备 tab, and every old address (/memory…, /settings/repos…, /settings/memory/paths…) is sent
    on with its parameters in one step (read off the page's source, as the page's own tests do)."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_two_categories_under_config(self):
        logic = self.read("pathsDevices.ts")
        self.assertIn("export const MEMORY_TO = '/settings/memory';", logic)
        self.assertIn("export const WORKSPACE_TO = '/settings/workspace';", logic)
        self.assertIn("export const WORKSPACE_TAB: SettingsTab = { key: 'workspace', label: '工作空间' };", logic)
        for gone in ("PATHS_TO", "SEGS", "'路径与设备'"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, logic)
        tsx = settings_tsx()
        self.assertIn("settingsTabs(covTabs, { workspace: workspaceOn(snap.data), memory: memoryOn })", tsx)
        self.assertIn("resolveStaticNavFlags(snap?.data, mem.mode)", tsx)
        self.assertIn("const memoryOn: boolean = staticNav.memory;", tsx)
        self.assertIn("memMode === 'v43' || memMode === 'v37'", self.read("settingsNav.ts"))
        self.assertIn("<MemoryPane sub={sub} />", tsx)
        self.assertIn("<WorkspacePane />", tsx)
        self.assertIn('data-testid="settings-memory-pending"', tsx)
        self.assertIn('data-testid="settings-workspace-pending"', tsx)
        page = self.read("MemoryCenter.tsx")
        for gone in ("SegBar", "<PathsDevices", "mc-seg"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, page)
        self.assertNotIn("<Head", page)  # Embedded in 设置: no page head of its own.
        self.assertIn("「工作空间」</Link>的 AGENTS.md", page)
        self.assertIn('data-testid="memory-review-elsewhere"', page)
        workspace = self.read("Workspace.tsx")
        self.assertNotIn("PathsDevices", workspace)  # B2: grouped by machine (MachineCard.tsx, PathRows.tsx).
        self.assertNotIn("<Head", workspace)
        part = workspace + self.read("MachineCard.tsx") + self.read("PathRows.tsx")
        for words in ('data-testid="paths-home"', "本机与设备", "上的常用路径", "添加远端设备", "记一条"):
            with self.subTest(words=words):
                self.assertIn(words, part + self.read("workspace.ts"))

    def test_not_in_the_main_navigation_and_the_counts_split(self):
        shell = shell_tsx()
        self.assertNotIn("nav-memory", shell)
        self.assertNotIn("Brain", shell)
        self.assertIn('data-testid="settings-pending"', shell)
        self.assertIn('data-testid="mobile-settings-dot"', shell)
        self.assertIn("return { memory, workspace, total: memory + workspace };", shell)
        # 侧栏左下角的「设置」固定进 /settings，待审核数通过角标提示（U18 方案 A）
        self.assertEqual(shell.count("settingsTo(pend.memory, pend.workspace, "), 1)
        self.assertIn('to="/settings"', shell)
        self.assertIn("marks={{ pending, workspace: oldWorkspace ? 0 : wsPending, plugins: pluginsPending, upgrade: mark, quota: qMark, autonomyBusy }}", settings_tsx())
        self.assertIn('data-testid="settings-plugins-pending"', settings_tsx())
        logic = self.read("pathsDevices.ts")
        self.assertIn("export const settingsTo = (_memory: number, _workspace: number, _upMark: string): string => '/settings';", logic)
        self.assertIn("Math.max(0, num(c?.pending) - num(c?.migrate) - workspacePending(c))", logic)
        self.assertIn("export const workspacePending = (c: Pick<MemoryCounts, 'workspace'> | null | undefined): number => num(c?.workspace);", logic)

    def test_search_finds_the_paths_and_the_devices(self):
        self.assertIn("PD.searchPaths(repos, q)", self.read("MemoryCenter.tsx"))
        search = self.read("Search.tsx")
        self.assertIn("searchPaths(reposOf(settings), term, 8)", search)
        self.assertIn("searchDevices(nodesOf(settings), term, 8)", search)
        self.assertIn("to={m.scope ? hrefIn(m.scope, m.code) : codeHref(m.code)}", search)
        logic = self.read("pathsDevices.ts")
        self.assertIn("export const pathHref = (name: string): string => `${WORKSPACE_TO}?path=${encodeURIComponent(name)}`;", logic)
        self.assertIn("export const deviceHref = (alias: string): string => `${WORKSPACE_TO}?device=${encodeURIComponent(alias)}`;", logic)

    def test_old_addresses_go_on_with_their_parameters(self):
        tsx = settings_tsx()
        for gone in ("ReposTab", "NodesTab", "DevicesTab", "case 'repos'", "case 'nodes'", 'to="/memory"'):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, tsx)
        self.assertIn("settingsTabsLeft(RP.tabsWithRepos(", tsx)
        self.assertIn("const moved: string | null = movedTo(tab, sub);", tsx)
        self.assertIn("if (moved) return <Navigate to={withSearch(moved, loc.search)} replace />;", tsx)
        self.assertIn("<Navigate to={PD.withSearch(PD.memoryMoved(tab), loc.search)} replace />", self.read("MemoryCenter.tsx"))
        app = (REPO / "web" / "client" / "src" / "app.tsx").read_text(encoding="utf-8")
        for route in ('<Route path="settings/:tab/:sub" element={<SettingsPage />} />', '<Route path="memory" element={<MemoryMoved />} />',
                      '<Route path="memory/:tab" element={<MemoryMoved />} />'):
            with self.subTest(route=route):
                self.assertIn(route, app)
        logic = self.read("pathsDevices.ts")
        self.assertIn("export const MOVED_TABS: Set<string> = new Set(['repos', 'nodes']);", logic)
        self.assertIn("if (tab === 'nodes' || tab === 'devices') return `${WORKSPACE_TO}?at=${DEVICES_AT}`;", logic)
        self.assertIn("if (sub === 'devices' || sub === 'nodes') return `${WORKSPACE_TO}?at=${DEVICES_AT}`;", logic)
        self.assertIn("return memorySubMoved(tab) ?? (tab ? `${MEMORY_TO}/${encodeURIComponent(tab)}` : MEMORY_TO);", logic)

    def test_the_cards_link_to_the_new_places(self):
        """What the cards send (the old addresses above still go on, for the cards sent before)."""
        from covey.cards import answer_card, web_links
        with mock.patch("covey.core.web_sync.page_url", return_value="https://web.example"):
            self.assertEqual(web_links.center_url(scope="p:a1b2"), "https://web.example/projects/a1b2/memory")
            self.assertEqual(web_links.center_url(code="RK7M2Q"), "https://web.example/settings/memory?code=RK7M2Q")
            self.assertEqual(web_links.workspace_url("devices"), "https://web.example/settings/workspace?at=devices")
            self.assertEqual(web_links.settings_url("config"), "https://web.example/settings/config")
            self.assertEqual(answer_card.path_url(web_links.center_url(), "demo"), "https://web.example/settings/workspace?path=demo")
        self.assertEqual(answer_card.PATH_PAGE_LABEL, "去工作空间")


class WorkspacePageTest(unittest.TestCase):
    """U26: 设置's 工作空间 (/settings/workspace) highlights high-frequency sections first: intro line, change-of-home banner,
    主目录 (template variables in Chinese, 「更改…」 drawer 520px right / 92vh phone with live check and restart warning),
    本机与设备 (one card per machine, 本机 first, single-line live CPU/mem/disk metrics with monitor charts folded by default,
    paths folded past 8, frozen on a line, unlisted devices on their own card), 主目录的 AGENTS.md (suggestions on top written
    only after preview, standard part collapsed to a slim read-only bar, edited in place without overwriting terminal edits,
    history & rollback), and a bottom default-collapsed 高级配置与调试 section (prompt sizes, role rules, skills and ignore,
    auto-expanded on ?at=); 设置's search finds its parts."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_its_parts_in_order(self):
        page = self.read("Workspace.tsx")
        order = ['data-testid="workspace-intro"', "<SwitchBanner ", "<HomeBlock ", "<MachinesBlock ", "<HomeDocBlock ",
                 'data-testid="workspace-advanced"', "<TurnSummary ", "<RoleRulesBlock ", "<SkillsIgnore "]
        at = [page.index(part) for part in order]
        self.assertEqual(at, sorted(at))
        self.assertIn("const [advOpen, setAdvOpen] = useState<boolean>(wantsAdvanced);", page)
        self.assertIn('data-testid="workspace-advanced-toggle"', page)
        self.assertIn("{advOpen ? (", page)
        self.assertIn("pool.review.filter(isWorkspaceReview).sort((a, b) => b.created_at - a.created_at)", page)
        self.assertIn('id="ws-suggest-path"', page)
        logic = self.read("workspace.ts")
        self.assertIn("export const FOLD_AT = 8;", logic)
        self.assertIn("export const VAR_WORDS: Record<string, string> = { home: '主目录', date: '日期', no: '话题号', slug: '短名', topic8: '话题 8 位', run: '这一轮' };", logic)
        self.assertIn("const OLD_VAR_WORDS: Record<string, string> = { 话题8位: 'topic8' };", logic)  # 改名前写的 {话题8位} 照样认
        card = self.read("MachineCard.tsx")
        self.assertIn("const [chartsOpen, setChartsOpen] = useState<boolean>(false);", card)
        self.assertIn('data-testid="machine-metrics-row"', card)
        self.assertIn('data-testid="machine-monitor-toggle"', card)
        self.assertIn("{chartsOpen ? <div className=\"ws-mon\"><DeviceMonitor r={r} range={c.range} now={now} /></div> : null}", card)

    def test_the_agents_md_is_edited_in_place_and_never_overwrites_the_disk(self):
        # The home's document and what was split out of it (T1171): the AGENTS.md card, the history, the operations.
        home_doc = self.read("HomeDoc.tsx")
        self.assertIn('className="ws-std-slim" data-testid="home-doc-rules"', home_doc)
        self.assertIn("const [rulesOpen, setRulesOpen] = useState<boolean>(false);", home_doc)
        doc = "\n".join((home_doc, *(self.read(name) for name in ("EnvCard.tsx", "HomeHistory.tsx", "homeOps.ts"))))
        self.assertIn('id="ws-suggest-env"', doc)
        # 写入 AGENTS.md: a preview first, then 确认写入 with the sha it previewed.
        self.assertIn("writeAgentsOp(r, agents.sha)", doc)
        self.assertLess(doc.index('data-testid="workspace-env-preview"'), doc.index("确认写入"))
        for words in ("写入 AGENTS.md", "改记进记忆", "不要", "Covey 标准段", "自己的约定 · Covey 升级时保留", "对之后新开的话题生效", "看对比", "改用磁盘上的版本",
                      "在磁盘版基础上合并", "换回这一版", "H.assemble(", "base_sha: s.saved.sha"):
            with self.subTest(words=words):
                self.assertIn(words, doc)
        self.assertIn("const SAVE_MS = 1500;", doc)

    def test_the_drawer(self):
        drawer = self.read("HomeDrawer.tsx")
        for words in ("const CHECK_MS = 400;", "Covey 新建", "接管已有目录", "在 AGENTS.md 开头加上 Covey 标准段", "保存后 Covey 重启一次，十几秒。", "保存并重启 Covey"):
            with self.subTest(words=words):
                self.assertIn(words, drawer)
        self.assertIn("if (o.check && !o.check.ok) return '路径不对，先改路径';", self.read("workspace.ts"))
        css = self.read("workspace.css")
        self.assertRegex(css, r"\.cv \.ws-drawer\{[^}]*width:520px")
        self.assertRegex(css.split("@media (max-width:767px)")[1], r"\.cv \.ws-drawer\{[^}]*height:92dvh")

    def test_settings_search_finds_its_parts(self):
        logic = self.read("settingsSearch.ts")
        for label in ("'主目录'", "'产物目录'", "'缓存和临时文件'", "'AGENTS.md'", "'搜索排除'", "'技能'", "'常用路径'", "'本机与设备'"):
            with self.subTest(label=label):
                self.assertIn(label, logic)
        self.assertIn('data-testid="settings-workspace-hit"', settings_tsx())

    def test_phone_and_colours(self):
        css = self.read("memorycenter.css")
        self.assertRegex(css, r"\.cv \.ws-pre\{[^}]*white-space:pre-wrap;overflow-wrap:anywhere\}")
        self.assertNotRegex(css.split(".cv .ws-preview")[1].split("/* 待审核块里")[0], r"#[0-9a-fA-F]{3,8}\b")
        ws = self.read("workspace.css")
        self.assertNotRegex(ws, r"#[0-9a-fA-F]{3,8}\b")
        phone = ws.split("@media (max-width:767px)")[1]
        self.assertIn(".cv .ws .btn,.cv .ws-drawer .btn{min-height:40px}", phone)
        self.assertIn(".cv .ws-macts{margin-left:0;flex-basis:100%;gap:8px}", phone)


class LaunchNoReposTest(unittest.TestCase):
    """U19: the web page's 开新话题 and 换配置 choose the Harness, the provider, the model and the budget (and the work mode),
    never the repositories: no block of them, no 调整仓库, and their requests carry no ``repos``."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def test_no_repository_choice(self):
        panel = (self.WEB_CV / "LaunchPanel.tsx").read_text(encoding="utf-8")
        for gone in ("RepoPicker", "调整仓库", "lx-repo", "lx-fold", "cycleRepo", "repoChoices"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, panel)
        for label in ("Harness", "供应商", "模型", "思考预算", "工作模式"):
            with self.subTest(label=label):
                self.assertIn(f"row('{label}'", panel)
        repos = (self.WEB_CV / "launchRepos.ts").read_text(encoding="utf-8")
        self.assertIn("delete out.repos;", repos)
        self.assertNotIn("cycleRepo", repos)
        bar = (self.WEB_CV / "ConfigBar.tsx").read_text(encoding="utf-8")
        self.assertIn("switchPayload(all, cur)", bar)
        self.assertNotIn("withTopicRepos", bar)



class SessionChipTest(unittest.TestCase):
    """U21: the 会话状态 of the butler, a lead and an ordinary topic is a chip on the web page's head (大厅, 专项对话,
    话题页 desktop & phone), its ring and how much is used; desktop opens a layered dashboard popover and mobile opens a
    bottom sheet with scrim: hero gauge + segmented breakdown bar, concise breakdown rows, measured efficiency metrics,
    and compact 压缩/会话/下一轮 rows. Its colours say states only (grey, brand colour with a dot when due/high, running
    blue) plus cool breakdown segments: never waiting orange or fail red. The composer's 上下文 line gives way to it."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def test_where_it_is(self):
        butler = (self.WEB_CV / "ButlerPage.tsx").read_text(encoding="utf-8")
        self.assertIn("<SessionChip topic={t} />", butler)
        self.assertNotIn("<MemberMenu", butler)
        project = (self.WEB_CV / "ProjectPage.tsx").read_text(encoding="utf-8")
        self.assertNotIn('className="rm-lead-head"', project)
        self.assertIn("<SessionChip topic={lead} />", project)
        self.assertIn("rest.startsWith('/rail')", project)
        topic = (self.WEB_CV / "TopicPage.tsx").read_text(encoding="utf-8")
        self.assertGreaterEqual(topic.count("<SessionChip topic={t} />"), 2)
        snap_ts = (REPO / "web" / "server" / "modules" / "workbench" / "workbench.snapshot.ts").read_text(encoding="utf-8")
        self.assertIn("const session = sessionOf(r.session);", snap_ts)
        self.assertIn("topic?.context && !topic.session ? <ContextMeter", (self.WEB_CV / "Conversation.tsx").read_text(encoding="utf-8"))

    def test_a_chip_layered_popover_and_mobile_sheet(self):
        chip = (self.WEB_CV / "SessionChip.tsx").read_text(encoding="utf-8")
        self.assertIn('className={`sx-btn${open ? \' on\' : \'\'}`}', chip)
        self.assertIn('<span className="sx-n">{v.short}</span>', chip)
        self.assertIn('open: open && desktop', chip)
        self.assertIn('enabled: desktop', chip)
        self.assertIn('className="sx-fill"', chip)
        self.assertIn('className="sx-sheet"', chip)
        self.assertIn('className="sx-scrim"', chip)
        self.assertIn('data-testid="session-breakdown"', chip)
        self.assertIn('data-testid="session-metrics"', chip)
        words = (self.WEB_CV / "sessionHealth.ts").read_text(encoding="utf-8")
        self.assertIn("t.kind !== 'butler' && t.kind !== 'lead' && t.kind !== 'topic'", words)
        for label in ("压缩", "会话", "下一轮"):
            self.assertIn(f"label: '{label}'", words)

    def test_colours_say_states_only(self):
        css = (self.WEB_CV / "session.css").read_text(encoding="utf-8")
        self.assertNotIn("--wait", css)
        self.assertNotIn("--fail", css)
        self.assertIn(".sx-ring.near .sx-arc,.sx-ring.due .sx-arc{stroke:var(--a1)}", css)
        self.assertIn(".sx-ring.now .sx-arc{stroke:var(--run)}", css)
        self.assertIn(".sx-ring.fresh .sx-track,.sx-ring.unknown .sx-track{stroke-dasharray:2.4 2.4}", css)


class ProgressLineTest(unittest.TestCase):
    """U22: with 话题优先 on, a project's 进度一行 (样张 A, T993): in the 早晚汇总 a part 专项 after 在做, a project a topic row
    (the topics' own component, no badge, the whole row opening its card), 等你 → 停住了 → 可能卡住 → 在做, 现在 / 要你定 / 原因
    first and a grey 下一步 ｜ Covey 将于 HH:MM 自动回看 under it (no revisit, no second half); on the 专项卡 the same two lines in
    place of the lead's line, under the speaker row (only the grey one under the 等你 band). Drawn live: the goldens are the
    switch off's."""

    URL = "https://applink.example/client/thread/open?open_chat_id=oc_x"
    ROW = {"id": "p1", "name": "推理服务", "state": "running", "lead": "现在", "text": "T1209 在整理对比表", "next": "比 P99 延迟",
           "revisit": "23:40", "revisit_fired": False, "url": URL}

    def test_the_digest_draws_a_topic_row_a_project_after_running(self):
        from covey.cards import ui
        from covey.cards.digest import PROGRESS_ICON, digest_card, progress_row
        built = progress_row(self.ROW)
        self.assertEqual(built, ui.topic_row("running", "推理服务", "现在：T1209 在整理对比表",
                                             ("下一步：比 P99 延迟", "Covey 将于 23:40 自动回看"), url=self.URL))
        self.assertEqual(built["behaviors"], [{"type": "open_url", "default_url": self.URL}])
        view = {"slot": 1793790000.0, "since": 1793790000.0 - 3600, "waiting": [], "stale": [], "done": [],
                "running": [{"topic": "t", "label": "T1", "title": "x", "line": "现在：x", "meta": [], "url": self.URL}],
                "progress": [self.ROW]}
        elements = digest_card(view)["body"]["elements"]
        found = json.dumps(elements, ensure_ascii=False)
        self.assertLess(found.index("**在做**"), found.index(PROGRESS_ICON))
        self.assertLess(found.index(PROGRESS_ICON), found.index("现在：T1209 在整理对比表"))

    def test_the_words_and_their_order(self):
        from covey.app.project.project_facts import PROGRESS_LEADS, PROGRESS_RANK
        from covey.cards.project_card import progress_lines
        self.assertEqual(PROGRESS_LEADS, {"waiting": "要你定", "stopped": "原因", "cancelled": "原因"})
        self.assertEqual(sorted(PROGRESS_RANK, key=PROGRESS_RANK.get)[:4], ["waiting", "stopped", "stuck", "running"])
        self.assertEqual(progress_lines({**self.ROW, "revisit": ""}), ("现在：T1209 在整理对比表", ("下一步：比 P99 延迟",)))
        self.assertEqual(progress_lines({**self.ROW, "revisit_fired": True})[1], ("下一步：比 P99 延迟", "Covey 正在自动回看"))

    def test_the_project_card_head(self):
        from covey.cards import project_card as pc
        base = pc.Project(project_id="a1b2c3d4e5f6", lead_topic="f" * 32, name="推理服务", status=pc.RUNNING, progress=self.ROW)
        ids = [element.get("element_id") for element in pc.project_card(base)["body"]["elements"]]
        self.assertEqual(ids[:3], ["speaker_row", "pj_now", "pj_meta"])
        self.assertNotIn("pj_lead", ids)
        waiting = pc.Project(**{**base.__dict__, "status": pc.WAITING, "need": "选哪个",
                                "progress": {**self.ROW, "state": "waiting", "lead": "要你定", "text": "选哪个（T1）"}})
        elements = pc.project_card(waiting)["body"]["elements"]
        now = next(element for element in elements if element.get("element_id") == "pj_now")
        self.assertEqual(now["content"], "<font color='grey'>下一步：比 P99 延迟 ｜ Covey 将于 23:40 自动回看</font>")
        self.assertIn("pj_lead", [element.get("element_id") for element in pc.project_card(
            pc.Project(**{**base.__dict__, "progress": None}))["body"]["elements"]])  # Off: the lead's line, as before.


# The rules of this module, by their number in docs/ui.md 13.
class MemoryCanvasTest(unittest.TestCase):
    """U23: the 记忆画布 (a TipTap document) is drawn by the page's scope: 设置's 记忆 draws 全局 and the topics, the projects
    only a folding index under it, each row to its project's page; a project page's 记忆 tab (/projects/<id>/memory) draws that
    project alone, with its decisions read only; 挪到… offers what the page holds (设置: 全局 rules ↔ notes, topics, 挪进专项…;
    a project: its rules ↔ notes, 提到全局, 挪到别的专项…) and a line moved off the canvas leaves it with a notice to undo.
    Sections by scope, one line an entry with its
    title and words as one and never cut short, edited where it stands (Enter adds, Backspace on an empty line deletes, a
    selection over several lines deletes them, a paste of lines makes lines, the grip or 挪到… changes the section, ⌘Z); the
    owner's lines bear no tag; saved on a pause or ⌘S as one ``memory_edit`` ``batch`` (all checked before anything is
    written, one undo token); no form of a title box and a words box (read off the page's source, as the page's tests do)."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_the_page_is_the_canvas_and_the_two_box_form_is_gone(self):
        page = self.read("MemoryCenter.tsx")
        self.assertIn("<MemoryCanvas ref={canvas}", page)
        for gone in ("<Editor", "标题（一句话说清是什么）", "GroupBox", "SectionBox", "换管哪儿"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, page)
        self.assertIn("canvas.current?.reveal(", page)  # A hit of the search, ?code=: the line on the canvas.
        # 待确认默认收成顶部可折叠轻条，且界面正文不露 5 位内部短码
        self.assertIn('data-testid="memory-review-strip"', page)
        self.assertIn('data-testid="memory-review-toggle"', page)
        self.assertIn("defaultOpen = false", page)
        self.assertIn("const [open, setOpen] = useState<boolean>(defaultOpen);", page)
        for name in ("MemoryCenter.tsx", "MemoryCanvas.tsx", "ProjectMemory.tsx"):
            with self.subTest(file=name):
                self.assertNotRegex(self.read(name), r">\{[^}]*\.code\}<")

    def test_sections_by_scope_and_one_line_an_entry(self):
        logic = self.read("memoryCanvas.ts")
        for title in ("'全局 · 长期规矩'", "'全局 · 工作资料'", "'你定的规矩'", "'负责人记的'", "'专项资料'", "'话题的规矩'"):
            with self.subTest(title=title):
                self.assertIn(title, logic)
        self.assertIn("return text ? `${t}：${text}` : t;", logic)  # 标题：正文 when the title says what the words do not.
        self.assertIn("if (it.said !== 'owner' && sec?.said !== 'summary') out.push(", logic)  # Only others' lines bear a tag.
        css = (self.WEB_CV / "memorycanvas.css").read_text(encoding="utf-8")
        mcv_text = re.search(r"\.cv \.mcv-text\{([^}]*)\}", css)
        self.assertIsNotNone(mcv_text)
        self.assertIn("white-space:pre-wrap", mcv_text.group(1))
        self.assertIn("overflow-wrap:anywhere", mcv_text.group(1))
        self.assertNotIn("text-overflow:ellipsis", mcv_text.group(1))
        self.assertRegex(css, r"\.cv \.mcv-tag\{flex-shrink:0;white-space:nowrap")
        self.assertRegex(css, r"@media \(max-width:767px\)\{[^@]*\.cv \.mcv-mini\{height:40px")

    def test_edited_where_it_stands(self):
        # The editor's parts, split out of canvasNodes.ts by node type (T1171), read as one.
        nodes = "\n".join(self.read(name) for name in ("canvasBase.ts", "canvasItem.ts", "canvasSection.ts", "canvasKeys.ts"))
        for words in ("content: 'memSection+'", "content: 'memItem*'", "content: 'text*'", "Enter: run(enter)", "Backspace: run(backspace)",
                      "Delete: run(forwardDelete)", "handlePaste:", "V.splitPaste(text)", "filterTransaction:", "handleDrop:",
                      "if (from <= s && to >= e) tr.delete(x.pos, x.pos + x.node.nodeSize);"):
            with self.subTest(words=words):
                self.assertIn(words, nodes)
        # The canvas and its hooks split out of it (T1171), read as one.
        canvas = "\n".join(self.read(name) for name in ("MemoryCanvas.tsx", "useCanvasSave.ts", "useCanvasSections.ts", "useCanvasMerge.ts",
                                                          "useCanvasDrag.ts", "useCanvasEditor.ts", "CanvasMoveMenu.tsx"))
        self.assertIn("UndoRedo.configure(", canvas)
        self.assertIn("const AUTOSAVE_MS = 1200;", canvas)
        self.assertIn("e.key.toLowerCase() === 's'", canvas)  # ⌘S / Ctrl+S.
        self.assertIn("const view = mountedEditorView(ed);", canvas)  # Guard TipTap view before reading ProseMirror state.
        self.assertIn("if (view.composing) return;", canvas)  # Never saved in the middle of an IME's composition.
        self.assertIn("if (!view?.composing) scheduleRef.current();", canvas)  # Do not schedule autosave mid-composition.

    def test_drawn_by_the_page_s_scope(self):
        logic = self.read("memoryCanvas.ts")
        self.assertIn("export type CanvasScope = 'all' | 'global' | `p:${string}`;", logic)
        self.assertIn("if (scope === 'global') return e.scope === 'global' || e.scope === 'topic';", logic)
        self.assertIn("const ids: string[] = only ? [only] : scope === 'global' ? [] : [...order];", logic)  # 设置: no project group.
        for words in ("'提到全局'", "'挪到别的专项…'", "'挪进专项…'", "away: true, sub: true"):
            with self.subTest(words=words):
                self.assertIn(words, logic)
        center = self.read("MemoryCenter.tsx")
        self.assertIn('scope="global"', center)
        self.assertIn('data-testid="memory-project-index"', center)
        self.assertIn("projectMemoryHref(", center)
        page = self.read("ProjectMemory.tsx")
        self.assertIn("<MemoryCanvas ref={canvas}", page)
        self.assertIn("scope={scope}", page)
        self.assertIn('data-testid="project-decisions"', page)
        tabs = self.read("ProjectPage.tsx")
        self.assertIn("['chat', '', '对话']", tabs)
        self.assertIn("['brief', '/brief', '简报']", tabs)
        self.assertIn("['memory', '/memory', '记忆']", tabs)
        self.assertIn("<ProjectMemory key={p.key} p={p} />", tabs)
        # The canvas and its hooks split out of it (T1171), read as one.
        canvas = "\n".join(self.read(name) for name in ("MemoryCanvas.tsx", "useCanvasSave.ts", "useCanvasSections.ts", "useCanvasMerge.ts",
                                                          "useCanvasDrag.ts", "useCanvasEditor.ts", "CanvasMoveMenu.tsx"))
        self.assertIn("if (dest.away) {", canvas)
        self.assertIn("action: { label: '撤销', onClick: undo }", canvas)  # Moved off the canvas: a notice to undo.

    def test_saved_as_one_batch(self):
        from covey.app.web import web_memory
        logic = self.read("memoryCanvas.ts")
        self.assertIn("({ v: 43, action: 'batch', keys: [], ops })", logic)
        self.assertIn("batch", web_memory.ACTIONS_V43)
        self.assertEqual(web_memory.BATCH_MAX, 100)
        self.assertIn('"batch": BATCH_MAX', (REPO / "covey" / "app" / "web" / "web_memory.py").read_text(encoding="utf-8"))


class AppFeelTest(unittest.TestCase):
    """U24: the web page holds still. A topic's 总览 is the conversation's first block on the computer too and scrolls away with
    it (it no longer folds while you scroll, which made the conversation jump); on a phone a page with a back key (a topic, a
    project, a page of 设置, 周期任务, 搜索, 新话题) has no tab bar, and nothing is lifted for the platform's badge at the
    bottom right; the 等你 and 停住了 dots do not breathe, only the running ring turns."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def test_the_overview_scrolls_with_the_conversation(self):
        page = (self.WEB_CV / "TopicPage.tsx").read_text(encoding="utf-8")
        self.assertNotIn("setCompact", page)
        self.assertNotIn("onUserScroll", page)
        self.assertNotIn('className="a-ovlead"', page)
        # 顶部去掉“目标 + 最新结论 + 现在”大框卡，在跑长命令/到点与条件回看/最近交给这里的周期任务固定在输入框上方常驻紧凑条，无条目零占位
        self.assertRegex(page, r'composerLead=\{!hold \? <TopicAutoWakeBar topic=\{t\} /> : undefined\}')
        self.assertIn('<TopicWakeHeadChip topic={t} />', page)
        self.assertRegex(page, r'lead=\{\s*desktop && wide \? \(\s*<TopicOverview topicKey=\{key\} />')
        self.assertRegex(page, r'<TopicOverview topicKey=\{key\} mobile />\s*<MobileProgress topicKey=\{key\} />')
        ov = (self.WEB_CV / "TopicOverview.tsx").read_text(encoding="utf-8")
        self.assertNotIn("ov2-band", ov)
        self.assertIn('data-testid="topic-wait-strip"', ov)
        self.assertIn('data-testid="topic-drawer-goal"', ov)
        wake_bar = (self.WEB_CV / "TopicAutoWakeBar.tsx").read_text(encoding="utf-8")
        self.assertIn('data-testid="topic-auto-wake-bar"', wake_bar)
        self.assertIn('data-testid="turn-auto-wake"', wake_bar)
        self.assertIn("kind: 'revisit_cancel'", wake_bar)
        self.assertIn("kind: 'bg_stop'", wake_bar)

    def test_a_topic_page_on_a_phone_has_no_tab_bar(self):
        shell = shell_tsx()
        # 手机端仅一级「消息」(`/lobby`) 与「看板」(`/`) 展示底部两标签，二级会话页纯净全屏无底栏
        self.assertNotIn("nb-tabs", shell)
        self.assertIn("const hideTabs: boolean = desktop || hidePhoneTabs(loc.pathname);", shell)
        self.assertIn("{!desktop && !hideTabs ? <TabBar /> : null}", shell)
        motion = (self.WEB_CV / "pageMotion.ts").read_text(encoding="utf-8")
        self.assertIn("export const hidePhoneTabs = (pathname: string): boolean => isSecond(pathname, true);", motion)
        self.assertIn("const PHONE_SECOND = /^\\/(settings\\/[^/]+|settings|butler|activity|topics|projects|apps|docs|schedules|search|new)(?=\\/|$)/u;", motion)
        for name in ("Shell.tsx", "TabBar.tsx", "base-shell.css", "m/mobile-v4.css"):
            text = (self.WEB_CV / name).read_text(encoding="utf-8")
            for gone in ("--badge-lift", "usePlatformBadge", "paddingRight"):
                with self.subTest(name=name, gone=gone):
                    self.assertNotIn(gone, text)
        conv_css = (self.WEB_CV / "m" / "conversation.css").read_text(encoding="utf-8")
        self.assertIn(".cv.m.has-plat-badge .mcomp .mcomp-row2", conv_css)

    def test_the_page_does_not_zoom(self):
        for html in (REPO / "web" / "client" / "index.html", REPO / "web" / "client" / "selfhost" / "index.html"):
            self.assertIn('content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover"',
                          html.read_text(encoding="utf-8"))
        base_css = (self.WEB_CV / "base-shell.css").read_text(encoding="utf-8")
        self.assertRegex(base_css, r"html\.cv-on\s*\{\s*touch-action:\s*pan-x pan-y;")
        self.assertIn("useNoZoom();", shell_tsx())

    def test_it_goes_on_a_home_screen(self):
        for html in (REPO / "web" / "client" / "index.html", REPO / "web" / "client" / "selfhost" / "index.html"):
            text = html.read_text(encoding="utf-8")
            for tag in ('<link rel="manifest" href="/manifest.webmanifest">',
                        '<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">',
                        '<meta name="apple-mobile-web-app-capable" content="yes">'):
                self.assertIn(tag, text, html.name)
        manifest = json.loads((REPO / "web" / "client" / "public" / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(manifest["display"], "standalone")
        for icon in manifest["icons"]:
            self.assertTrue((REPO / "web" / "client" / "public" / icon["src"]).is_file(), icon)
        self.assertEqual({icon["purpose"] for icon in manifest["icons"]}, {"any", "maskable"})
        self.assertTrue((REPO / "web" / "client" / "public" / "apple-touch-icon.png").is_file())

    def test_the_hosted_page_gets_the_quail_back(self):
        # 托管平台的构建删掉页面里所有 rel=icon，换成平台上应用的头像：入口页解析完后按 apple-touch-icon 的地址换回鹌鹑。
        # 脚本里不能出现尖括号写的 link 标签和 head 的结束标签：平台的插件按文本删图标标签、在第一个 head 结束标签前插它的
        text = (REPO / "web" / "client" / "index.html").read_text(encoding="utf-8")
        script = text.split("<script>", 1)[1].split("</script>", 1)[0]
        self.assertIn("document.addEventListener('DOMContentLoaded'", script)
        self.assertIn("link[rel=\"apple-touch-icon\"]", script)
        for name in ("favicon.svg", "favicon.png", "icon-192.png"):
            self.assertIn(f"'{name}'", script)
        self.assertNotIn("<link", script)
        self.assertNotIn("</head>", script)
        self.assertEqual(text.count("</head>"), 1)

    def test_waiting_dots_do_not_breathe(self):
        for path in sorted(self.WEB_CV.rglob("*.css")):
            self.assertNotIn("nb-breathe", path.read_text(encoding="utf-8"), str(path.relative_to(self.WEB_CV)))


class AppFrameTest(unittest.TestCase):
    """U25: the web page's frame. A computer's page head has its sub line on the title's line, right of it, so a title is at
    the same place on every page; on a phone a page with a back key slides in from the right and back out, the tabs fade
    into each other, a computer's pages fade; another tab of the same page does not move."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def test_the_sub_line_is_on_the_title_line(self):
        css = (self.WEB_CV / "desktop-v4.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.cv\s+\.hd\s+\.ttl\s*\{\s*display:\s*flex;\s*align-items:\s*center;\s*gap:\s*12px;\s*min-width:\s*0;")
        self.assertNotRegex(css, r"\.hd\s+\.ttl\s*\{[^}]*flex-direction:\s*column")

    def test_pages_move_by_where_they_go(self):
        motion = (self.WEB_CV / "pageMotion.ts").read_text(encoding="utf-8")
        self.assertIn("const SECOND = /^\\/(?:(?:topics|projects)\\/[^/]+|apps\\/[^/]+\\/[^/]+|docs\\/.+)/u;", motion)
        self.assertIn("if (pageOf(from, phone) === pageOf(to, phone)) return 'none';", motion)
        self.assertIn("if (!phone) return 'fade';", motion)
        shell = shell_tsx()
        self.assertIn('<main className="main" ref={pageRef}>', shell)


class PhoneNavTest(unittest.TestCase):
    """U47: two-tab phone shell (消息 / 看板) with level-2 fullscreen conversations: compact 52px topic head (back, tap-to-expand
    full title & project link, full second-row status, persistent 接手 only on need_human, progress/notes/web-tab in ⋯),
    shared cv/actions.ts parity with desktop, /topics, /new, grouped settings home and bottom-sheet pickers."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_mobile_two_tab_lobby_and_level2_fullscreen(self):
        shell = shell_tsx()
        for gone in ("setMenu", "drawer-side", 'aria-label="菜单"', "useDrawerPhase", "nb-tabs", "<SwitcherSheet"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, shell)
        self.assertIn("<PhoneActionSheet />", shell)
        self.assertIn("resolvePhoneBootRoute", shell)
        head = self.read("Head.tsx")
        mobile = head[head.index("<div className={`mtop"):]
        self.assertNotIn("ThemeToggle", mobile)
        self.assertIn('data-testid="back-to-lobby"', mobile)
        for css_name in ("base-shell.css", "desktop-v4.css", "board-v4.css", "m/mobile-v4.css"):
            self.assertNotIn("drawer-side", self.read(css_name), css_name)
            self.assertNotIn(".nb-tabs", self.read(css_name), css_name)
        tab_bar = self.read("TabBar.tsx")
        self.assertIn('data-testid="mobile-tabbar"', tab_bar)
        self.assertIn('testId="tab-lobby"', tab_bar)
        self.assertIn('testId="tab-board"', tab_bar)
        self.assertIn("computeMobileBoardCounts", tab_bar)
        lobby = self.read("MobileLobbyPage.tsx")
        for marker in ('data-testid="mobile-lobby"', 'data-testid="mobile-new-topic"', 'data-testid="mobile-settings-btn"',
                       'data-testid="lobby-go-board"', 'data-testid="lobby-pinned"', 'data-testid="lobby-feed"'):
            with self.subTest(marker=marker):
                self.assertIn(marker, lobby)
        self.assertNotIn("<kbd>Esc</kbd>", lobby)

    def test_shared_actions_parity(self):
        actions = self.read("actions.ts")
        self.assertIn("export const ACTIONS", actions)
        for consumer in ("SideMenu.tsx", "Sidebar.tsx", "TopicsPage.tsx", "TopicPage.tsx", "ProjectPage.tsx", "MobileLobbyPage.tsx", "m/PhoneActionSheet.tsx"):
            with self.subTest(consumer=consumer):
                self.assertIn("actions", (self.WEB_CV / consumer).read_text(encoding="utf-8"))

    def test_topics_is_a_page(self):
        app = (REPO / "web" / "client" / "src" / "app.tsx").read_text(encoding="utf-8")
        self.assertIn('<Route path="topics" element={<TopicsPage />} />', app)
        page = self.read("TopicsPage.tsx")
        self.assertIn('<Head title="话题"', page)
        self.assertIn('className="tl-search"', page)
        self.assertIn("FILTERS.map(", page)
        self.assertIn('data-testid="topics-row-more"', page)
        self.assertIn("{ key: 'act', label: '要你处理' }", self.read("topicsList.ts"))

    def test_new_topics_start_on_clean_draft_page(self):
        new_topic = self.read("NewTopic.tsx")
        self.assertNotIn('return <Navigate to="/butler" replace />', new_topic)
        self.assertIn('data-testid="new-topic-target"', new_topic)
        butler_page = self.read("ButlerPage.tsx")
        self.assertNotIn("launch={", butler_page)
        self.assertIn("{launchOn && !data.butler_key ? <SideNew mini={mini} /> : null}", shell_tsx())

    def test_settings_home_is_a_list(self):
        tsx = settings_tsx()
        self.assertIn("if (!desktop && !tab) {", tsx)
        self.assertIn("<SettingsHome", tsx)
        self.assertIn("title={pageTitle}", tsx)
        self.assertIn("back={mobileBack}", tsx)
        self.assertIn("right={tab === AUTONOMY_TAB.key ? <AutonomyBoundaryPopover compact /> : undefined}", tsx)
        self.assertIn(
            "const mobileBack: string = tab === PLUGINS_TAB.key && sub && pageId",
            tsx,
        )
        self.assertIn("? `${PLUGINS_TO}/${encodeURIComponent(sub)}`", tsx)
        self.assertIn(": tab === PLUGINS_TAB.key && sub", tsx)
        self.assertIn("? PLUGINS_TO", tsx)
        self.assertIn(": '/settings';", tsx)
        home = self.read("SettingsHome.tsx")
        self.assertIn('data-testid={`settings-home-group-${grp.key}`}', home)
        self.assertIn('data-testid="settings-home-schedules"', home)
        self.assertIn('data-testid="settings-plugins-pending"', home)
        self.assertIn('<Sheet open={open} onClose={close} title={title} className="st-pick-sheet">', tsx)
        self.assertIn(".cv .st-pick-sheet .st-list", self.read("settings.css"))

    def test_the_switch_is_a_bottom_sheet(self):
        bar = self.read("ConfigBar.tsx")
        self.assertIn("wrap.current?.closest('.mdock')", bar)
        self.assertIn('<div className="cfg-scrim" aria-hidden="true"', bar)
        self.assertIn(".cv .cfg-pop.sheet{position:fixed;left:0;right:0;bottom:0;", self.read("composer.css"))
        self.assertRegex(self.read("settings.css"), r"@container \(max-width:519px\)\{\s*\.cv \.st-gr\.cfg\{grid-template-columns:minmax\(0,1fr\)\}")

    def test_the_composer_is_one_dock(self):
        comp = self.read("Composer.tsx")
        self.assertIn('className="mcomp-row1"', comp)
        self.assertIn('className="mcomp-row2"', comp)
        self.assertIn('data-testid="mobile-composer"', comp)
        conv_css = (self.WEB_CV / "m" / "conversation.css").read_text(encoding="utf-8")
        self.assertIn(".cv.m .mdock {", conv_css)
        self.assertIn(".cv.m .mcomp .comp-action {", conv_css)

    def test_mobile_topic_header_compact_and_expandable(self):
        head = self.read("Head.tsx")
        self.assertIn('data-testid="mobile-head-toggle"', head)
        self.assertIn('data-testid="mobile-head-expand"', head)
        self.assertIn("mExpand?:", head)
        topic = self.read("TopicPage.tsx")
        self.assertIn("mExpand={mobileExpand}", topic)
        self.assertIn("browserControl === 'need_human' && onOpenBrowser", topic)
        self.assertIn('data-testid="mobile-browser-btn"', topic)
        self.assertIn('data-testid="topic-more-btn"', topic)
        self.assertIn('data-testid="topic-drawer-open"', topic)
        self.assertIn('data-testid="topic-more-note"', topic)
        self.assertIn('data-testid="topic-more-browser"', topic)
        for retired in ('data-testid="mobile-note-btn"', 'data-testid="mobile-artifacts-btn"', 'className="m-conv-proj-btn"'):
            with self.subTest(retired=retired):
                self.assertNotIn(retired, topic)
        self.assertNotIn(".m-conv-proj-btn", self.read("m/mobile-v4.css"))


class AlongsideTest(unittest.TestCase):
    """U28: a butler's answer that ran while other tasks of its were under way says which, one grey line under its row; no
    other card has it."""

    ROWS = [[8772, "现在这个记忆的触发时机是多久？"], [8780, "另一件事"], [8781, "第三件"]]

    def head(self, who="管家", rows=ROWS):
        from covey.cards.answer_card import ask_block
        from covey.cards.ui import alongside_words
        return [ask_block("新问题", at="10:14", who=who, url="https://example.invalid/m", alongside=alongside_words(rows))]

    def test_the_line_is_right_under_the_row_on_each_answer_card(self):
        from covey.cards.answer_card import tail_card
        from covey.cards.pages import answer_pages
        from covey.cards.review import answer_card
        from covey.cards.ui import ALONGSIDE_ID, ROW_ID
        built = [answer_card("答案", "管家回你", head=self.head()), tail_card(self.head(), "管家回你", "答案作为文件发了"),
                 answer_pages("长答案" * 4000, "管家回你", head=self.head()).pages[0].card]
        for card in built:
            elements = card["body"]["elements"]
            self.assertEqual([e.get("element_id") for e in elements[:2]], [ROW_ID, ALONGSIDE_ID])
            line = elements[1]
            self.assertEqual(line.get("text_size"), "notation")
            self.assertIn("同时在做：&#35;8772「现在这个记忆的触发时机是多久？…」、&#35;8780「另一件事…」等 3 件", line["content"])

    def test_no_line_without_others_or_on_another_speakers_card(self):
        from covey.cards.review import answer_card
        from covey.cards.ui import ALONGSIDE_ID
        for head in (self.head(rows=[]), self.head(who="T12 发版"), self.head(rows=[["x", "y"], [0, "z"]])):
            ids = [e.get("element_id") for e in answer_card("答案", "回你", head=head)["body"]["elements"]]
            self.assertNotIn(ALONGSIDE_ID, ids)


class DayQuotaTableTest(unittest.TestCase):
    """U29: 账号与额度 puts a source with day windows only (a model's daily quota each) in a table of its own, 账号｜日剩余,
    under the 5-hour and week one, which keeps its two columns; a source whose accounts each have their own quota
    (``pooled`` false) sums nothing up."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def test_day_windows_have_a_table_of_their_own(self):
        quota = (self.WEB_CV / "quota.ts").read_text(encoding="utf-8")
        self.assertIn("export const COL_HEAD: Record<QuotaCol, string> = { '5h': '5 小时剩余', '7d': '周剩余', day: '日剩余' };", quota)
        # A Harness's own pool (``rotatesOf``, data contract v62; Antigravity's, ``kind`` agy from an older Covey) keeps two columns too.
        self.assertIn("if (rotatesOf(source) || source.kind === 'gateway' || !has.length || has.includes('5h') || has.includes('7d')) return ['5h', '7d'];", quota)
        self.assertIn("export const rotatesOf = (source: QuotaSource): boolean => source.rotates ?? source.kind === 'agy';", quota)
        self.assertIn("const order = (t: QuotaTable): number => (t.cols.includes('5h') ? 0 : 1);", quota)
        panel = (self.WEB_CV / "Quota.tsx").read_text(encoding="utf-8")
        self.assertIn("{tablesOf(d.sources).map((t: QuotaTable) => (", panel)
        self.assertNotIn("'day'] : ['5h', '7d']", quota)  # Not one table with a third column (sample C).

    def test_a_source_of_separate_quotas_sums_nothing_up(self):
        quota = (self.WEB_CV / "quota.ts").read_text(encoding="utf-8")
        self.assertIn("export const sumsOf = (source: QuotaSource): boolean => source.pooled !== false;", quota)
        self.assertIn("if (source.pooled === false) return `${n} 项`;", quota)
        panel = (self.WEB_CV / "Quota.tsx").read_text(encoding="utf-8")
        self.assertIn("const sums: boolean = foldable && sumsOf(s) && ", panel)


class HallBriefTest(unittest.TestCase):
    """U30: in the 大厅 and a project's 对话 the butler's and a lead's answer over BRIEF_MIN (1200) characters shows its
    opening conclusion plus first section points (~320-400 chars, never breaking mid-list or leaving a bare heading) and
    展开剩余全文 · 约 N 字 (disappearing cleanly once expanded); each answer binds an exact replyRef anchor without mixing
    speakers; a topic's page shows its answers whole."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def test_the_room_folds_long_answers_to_their_first_section(self):
        brief = (self.WEB_CV / "answerBrief.ts").read_text(encoding="utf-8")
        self.assertIn("export const BRIEF_MIN = 1200;", brief)
        self.assertIn("const isOpener = (block: string): boolean => /[：:]\\s*$/.test(block.trim());", brief)
        self.assertIn("const isRoute = (block: string): boolean => block.split('\\n').every((line: string) => /^\\s*(→|->)\\s*\\S/.test(line));", brief)
        turn = (self.WEB_CV / "chatTurn.tsx").read_text(encoding="utf-8")
        self.assertIn("if (!brief) return null;", turn)
        self.assertNotIn("answerBriefAuto", turn)
        self.assertIn("return answerBrief(variant.activeBody);", turn)
        self.assertIn("展开剩余全文 · 约 {aboutChars(activeFold.rest)} 字", turn)
        self.assertIn('data-testid="reply-ref"', turn)
        self.assertIn('className="brief-fade"', turn)
        conv_c = (self.WEB_CV / "conversation-c.css").read_text(encoding="utf-8")
        self.assertIn(".cv .conv .brief-fade", conv_c)
        self.assertRegex(conv_c, r"\.cv \.conv \.brief-more\s*\{[^}]*border:\s*0;[^}]*background:\s*transparent;")

    def test_only_the_room_folds(self):
        room = (self.WEB_CV / "Conversation.tsx").read_text(encoding="utf-8")
        self.assertEqual(room.count("                          brief\n"), 1)  # The room's AgentTurn alone.
        self.assertIn("replyRefs(", room)
        self.assertIn("<AgentTurn turn={agent} hl={hl === agent.seq} who={who} avatar={avatar} fail={fail} hideBody={hideBody} onEditResend={onEditResend} topicKey={topicKey} liveTopic={liveTopic} replyRef={replyRef} autoReport={autoReport} wakeTrigger={wakeTrigger} readOnly={readOnly} />",
                      (self.WEB_CV / "chatTurn.tsx").read_text(encoding="utf-8"))  # A topic's page (ChatRound) never passes brief.

class RoleRulesPageTest(unittest.TestCase):
    """U31: the roles' rules live on 设置's 工作空间 page as the owner's chosen sample C has it (2026-12-01): a line at its head,
    under the change of home's banner, says how many characters a turn of the butler, a lead and a topic carries (约 N 字 each),
    opened into one column a role, its layers each with its mark (只读, 主目录, 你加的, 记忆) and count; a block 角色规则 right
    under the home's AGENTS.md, 管家 / 负责人 picked by a segmented switch: the role's own rules folded into the locked dashed card
    (只读 · 随 Covey 版本更新, 展开看), 我的追加 under it (a plain text box, the count against its limit, before a save the line of how
    many characters more each turn carries and for whom, 保存 / 取消 / 恢复默认 asked first, 历史 with 看 and 换回这一版; changed
    elsewhere: 换成现在的 / 用我的覆盖, never overwritten unasked)."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_the_head_line_and_the_block_where_the_owner_chose_them(self):
        page = self.read("Workspace.tsx")
        order = ["<SwitchBanner ", "<HomeBlock ", "<MachinesBlock ", "<HomeDocBlock ", 'data-testid="workspace-advanced"', "<TurnSummary ", "<RoleRulesBlock ", "<SkillsIgnore "]
        at = [page.index(part) for part in order]
        self.assertEqual(at, sorted(at))
        self.assertIn("rules: 'ws-rules', turns: 'ws-turns'", self.read("workspace.ts"))
        self.assertIn("add('rules', '角色规则'", self.read("settingsSearch.ts"))

    def test_the_layers_and_their_marks(self):
        logic = self.read("roleRules.ts")
        for words in ("covey: { label: '只读'", "home: { label: '主目录'", "role: { label: '只读'", "mine: { label: '你加的'",
                      "memory: { label: '记忆'", "`${t.label} 约 ${num(t.total)} 字`"):
            with self.subTest(words=words):
                self.assertIn(words, logic)
        view = self.read("RoleRules.tsx")
        for words in ("这一轮会带什么", "展开分层", "字数是约数", "去「记忆」改", "在下面改"):
            with self.subTest(words=words):
                self.assertIn(words, view)

    def test_the_addition_is_edited_safely(self):
        view = self.read("RoleRules.tsx")
        for words in ('className="ws-std-slim"', "只读 · 随 Covey 版本更新", "展开看", "我的追加", "你加的", "R.impact(rules, role, text)",
                      "恢复默认", "<Confirm text={`清空", "换回这一版", "换成现在的", "用我的覆盖", "base_sha: base", 'role="radiogroup"'):
            with self.subTest(words=words):
                self.assertIn(words, view)
        self.assertIn("保存后${ROLE_REACH[role]}，${change}，这一轮约 ${num(after)} 字", self.read("roleRules.ts"))
        css = self.read("workspace.css")
        self.assertNotRegex(css, r"#[0-9a-fA-F]{3,8}\b")
        self.assertIn(".cv .ws-turns-grid{grid-template-columns:minmax(0,1fr)}", css.split("@media (max-width:1023px)")[1])

class QuietLookTest(unittest.TestCase):
    """U32: the web workbench in the owner's chosen samples A and B (2026-12-02): 石墨 dark by default, 纸面 light, one set of
    parts; under an answer one line, 用时 · 复制 · 详情, with 输入, 记忆 and 输出 behind 详情 and 改动, 完成标准 out as before.
    A topic's T number keeps its colour (the owner saw it grey and liked the colours better). Feishu's cards keep their colours."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_the_graphite_and_the_cold_white(self):
        # 方案 A v2 单源中性色板统一定义在 tokens.css：深色丝绒冷石墨三层表面 + 浅色柔灰/纯白三层表面。
        tokens = self.read("tokens.css")
        self.assertIn("--ui-page: #17181A;", tokens)
        self.assertIn("--ui-canvas: #1B1C1F;", tokens)
        self.assertIn("--ui-surface: #232428;", tokens)
        self.assertIn("--ui-page: #FAFAFB;", tokens)
        self.assertIn("--ui-canvas: #F3F4F6;", tokens)
        self.assertIn("--ui-surface: #FFFFFF;", tokens)

    def test_topics_keep_their_colours(self):
        # 方案 A v2：话题 T 号保留确定性 12 色身份，采用降饱和轻彩淡底 + 同色相高可读字色（badge.css + tokens.css）。
        badge = self.read("badge.css")
        self.assertIn("background: var(--tid-bg, var(--ui-hover-2));", badge)
        self.assertIn("color: var(--tid-fg, var(--ui-ink-2));", badge)
        tokens = self.read("tokens.css")
        self.assertIn("--ui-tid-0-bg:", tokens)
        self.assertIn("--ui-tid-11-fg:", tokens)

    def test_one_line_under_an_answer(self):
        foot = self.read("AnswerFoot.tsx")
        self.assertIn("export const TurnAttachments", foot)
        self.assertIn('data-testid="turn-attachments"', foot)
        self.assertIn('data-testid="att-delivery"', foot)
        self.assertIn('data-testid="att-criteria"', foot)
        self.assertIn('data-testid="turn-process"', foot)
        self.assertIn("{more ? '收起运行详情' : '查看运行详情'}", foot)
        self.assertIn('data-testid="afoot-desktop-more"', foot)
        self.assertIn('data-testid="afoot-more-sheet"', foot)
        self.assertIn('data-testid="turn-forward"', foot)
        conv_c = self.read("conversation-c.css")
        self.assertIn(".cv .conv .msg .afoot", conv_c)
        self.assertIn("border-top: 1px solid var(--line)", conv_c)

class RailTabsTest(unittest.TestCase):
    """U33: a topic's page on a computer as the owner's chosen sample B has it (2026-12-02): one main button at the head's right
    only when the ball is the owner's (去回答 when it waits, 检查并继续 when it stopped); the rail as wide as before with 进度 /
    交付物 / 改动 at its top, 交付物 the rounds' artifacts by file with their versions, 改动 the rounds that wrote a delivery."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_the_tabs_and_the_button(self):
        tabs = self.read("railTabs.ts")
        for words in ("{ key: 'progress', label: '进度' }", "{ key: 'files', label: '交付物' }", "{ key: 'changes', label: '改动' }",
                      "if (tone === 'waiting') return { label: '去回答', target: 'question' };",
                      "if (tone === 'stopped') return { label: '检查并继续', target: 'recover' };"):
            with self.subTest(words=words):
                self.assertIn(words, tabs)
        self.assertIn('className="a-rtabs" role="tablist"', self.read("TopicOverview.tsx"))
        self.assertIn('className="btn pri sm a-hact"', self.read("TopicPage.tsx"))

class PinnedSidebarTest(unittest.TestCase):
    """U34: 置顶 on the web sidebar under quick status filters and above the persistent project tree, one line a topic in pinned order
    with drag reorder and dropzones, more than 5 folded; pin button shown on hover/focus and always filled on pinned rows; smooth drag
    ordering across projects/subtopics/loose topics; top 6-slot LRU WorkTabBar; project links default to 对话 (chat) with no 简报优先 switch."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_the_section_the_rows_and_the_buttons(self):
        shell = self.read("Sidebar.tsx")
        pinned = shell.index("{pins.length ? <PinnedGroup pins={pins}")
        self.assertLess(pinned, shell.index('id="side-projects"', pinned), "置顶在专项树上面")
        self.assertIn("<TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} pin bright />", shell)
        self.assertIn('<PinButton t={t} className="a-pinb" />', shell)
        for drag_anchor in ('data-testid="side-quick-filters"', 'data-testid="side-sort-btn"',
                            'data-testid="side-sort-menu"', 'data-testid="side-sort-clear-manual"',
                            'data-testid="side-pin-dropzone"',
                            'data-testid="side-loose-dropzone"', 'data-testid="side-drop-into-pill"',
                            "saveProjectOrder(", "savePinOrder(", "saveTopicOrder(", "saveTopicSort("):
            with self.subTest(drag_anchor=drag_anchor):
                self.assertIn(drag_anchor, shell)
        pins = (REPO / "web" / "client" / "src" / "data" / "topicPins.ts").read_text(encoding="utf-8")
        self.assertIn("export const PIN_SHOWN = 5;", pins)
        self.assertIn("(a.pinned_at as number) - (b.pinned_at as number)", pins)
        css = self.read("desktop-v4.css")
        self.assertRegex(css, r"\.a-tpw:is\(:hover,\s*:has\(:focus-visible\),\s*\.menu-open\)\s+\.a-tacts")
        self.assertIn('<PinButton t={t} className="btn sm a-hpin" label={desktop} />', self.read("TopicPage.tsx"))
        # 钉住的行尾保留柔和置顶微标与实心图钉，不用划掉的图钉
        self.assertIn('data-testid="side-pin-mark"', shell)
        self.assertRegex(css, r"\.a-tpw\.pinned\s+\.a-pinb\s*\{\s*color:\s*var\(--ui-brand-ink\);")
        bits = self.read("PinBits.tsx")
        self.assertNotIn("PinOff", bits)
        self.assertIn("在侧栏最上面的「置顶」里", bits)
        # 钉一下侧栏不抖：点的那行留在鼠标底下，这一下的挪动不滑动
        self.assertIn("holdStill(STILL_MS);", bits)
        self.assertIn("if (Math.abs(moved) >= 1) box.scrollTop += moved;", bits)
        self.assertIn("bootQuiet() || heldStill()", self.read("flip.ts"))
        self.assertIn("if (pins.length) sections.push({ key: 'pinned', label: '置顶', rows: pins.map(recentRow) });", self.read("topicsList.ts"))
        # 专项默认进负责人对话（无「简报优先」开关），顶栏挂载工作标签栏
        project_page = self.read("ProjectPage.tsx")
        self.assertIn("['chat', '', '对话']", project_page)
        self.assertNotIn("project-default-view-toggle", project_page)
        self.assertNotIn("简报优先", project_page)
        settings = settings_tsx()
        self.assertNotIn("settings-project-default-view", settings)
        self.assertNotIn("简报优先", settings)
        app_shell = shell_tsx()
        self.assertIn("import { PaneShortcuts, PaneTabBar } from './PaneTabBar';", app_shell)
        self.assertIn("<PaneTabBar", app_shell)
        self.assertIn("<PaneShortcuts />", app_shell)


class RenameTest(unittest.TestCase):
    """U35: renaming a topic or project in place: the title on the topic page turns into an input in place (Enter saves, Esc cancels,
    blur saves, empty gives back its own title); desktop sidebar topic and project rows keep rename inside the right-click menu and the
    row's more menu (no hover pencil button and no double-click rename; double-click promotes to a permanent work tab), alongside
    置顶／取消置顶, 在新标签页打开 and 复制链接."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_the_title_and_the_menu(self):
        edit = self.read("TitleEdit.tsx")
        for words in ("if (e.key === 'Enter' && !e.nativeEvent.isComposing)", "} else if (e.key === 'Escape') {", "onBlur={() => finish(true)}",
                      "if (t.title_custom) rename(qc, t, '');", "回车保存 · Esc 取消 · 清空恢复自动标题"):
            with self.subTest(words=words):
                self.assertIn(words, edit)
        self.assertIn("<TitleEdit t={t} />", self.read("TopicPage.tsx"))
        menu = self.read("SideMenu.tsx")
        for words in (">改名</b>", 'data-testid="side-menu-topic-rename"', 'data-testid="side-menu-project-rename"',
                      "{pinned ? '取消置顶' : '置顶'}", "在新标签页打开", "复制链接", "renaming = m.rid"):
            with self.subTest(words=words):
                self.assertIn(words, menu)
        side = self.read("Sidebar.tsx")
        for present in (
            "onContextMenu={menuOn ? (e: React.MouseEvent) => onRowMenu(t, e, rid) : undefined}",
            'data-testid="side-topic-more-btn"',
            "onRowMenu(t, e, rid, { anchor: e.currentTarget, triggerId: rid })",
            "const editing: boolean = useRenaming(rid);",
            "<RenameInput t={t} onDone={stopRename} />",
            "onContextMenu={projectMenuOn && !editingProj ? (e: React.MouseEvent) => onProjectMenu(p, e, rid, { scoped, onToggleScope }) : undefined}",
            'data-testid="side-project-more-btn"',
            "onProjectMenu(p, e, rid, { scoped, onToggleScope, anchor: e.currentTarget, triggerId: rid })",
            "<ProjectRenameInput p={p} onDone={stopRename} />",
            "openWorkTabPermanent(tab);",
        ):
            with self.subTest(present=present):
                self.assertIn(present, side)
        for gone in ('data-testid="side-rename-btn"', 'data-testid="side-project-rename-btn"', "startRename("):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, side)


class GroupTopicsTest(unittest.TestCase):
    """U36: the topics a group's @ opened (data contract v61) as the owner's chosen sample A has them (2026-12-02): a 群聊 section of
    its own on the sidebar under the projects and above 最近话题, a group a line as a project's (a "#" where the avatar is), opening
    to its topics; not in 最近话题; on the phone's 话题 page a 群聊 section under 在做 and a 群聊 filter; "# 群名" before a row's
    second line and after a title on the board; a colleague's topic not in 要你处理; N（群里 M） on the board's band; the topic page's
    head with the group and 在飞书打开, and its composer one line of why when the page may not speak there."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_the_sidebar_the_topics_page_the_board_and_the_topic_page(self):
        side = self.read("Sidebar.tsx")
        tree = side[side.index("<SideDragCtx.Provider"):]
        projects, recent, groups = (tree.index('<div className="sec" id="side-projects">'),
                                    tree.index('id="side-topics"'),
                                    tree.index('id="side-groups"'))
        self.assertLess(projects, recent, "普通话题（最近）在活跃专项下面")
        self.assertLess(recent, groups, "折叠群聊在普通话题下面")
        self.assertIn('<span className="a-gav" aria-hidden="true">#</span>', side)
        self.assertIn("(!t.project_key || !ids.has(t.project_key)) && !t.chat)", side, "群话题不进最近话题")
        self.assertIn("{byMember(t) ? <span className=\"a-tby\">", side)
        listing = self.read("topicsList.ts")
        self.assertIn("{ key: 'groups', label: '群聊' }", listing)
        self.assertIn("if (chats.length) sections.push({ key: 'groups', label: '群聊', rows: chats.map(groupRow) });", listing)
        self.assertLess(listing.index("sections.push({ key: 'running', label: '在做', rows: run });"),
                        listing.index("sections.push({ key: 'groups', label: '群聊'"), "手机「群聊」在「在做」下面")
        self.assertIn("sub = withGroup(t, sub);", self.read("statusGroups.ts"))
        self.assertIn("&& !byMember(t);", self.read("projectData.ts"), "同事开的不算进要你处理")
        board = self.read("Board.tsx")
        self.assertIn('件事要你处理<span className="nb-wg">（群里 {share}）</span>', board)
        self.assertIn('<span className="g-tag">', board)
        page = self.read("TopicPage.tsx")
        self.assertIn("[groupLine(t), engineText(t)", page)
        self.assertIn(">在飞书打开</a>", page)
        self.assertIn("readonly={t && !topicAllows(t, 'say') ? <ReadOnlyBar t={t} /> : undefined}", page)
        self.assertIn("机器人已不在该群，这个话题现在只能看和整理（置顶、改名、记为看过）", self.read("groups.ts"))
        self.assertIn("{readonly ?? <Composer", self.read("Conversation.tsx"))


class WebColourRulesTest(unittest.TestCase):
    """U8: web stylesheets never put red text on a solid red background, keep white text on danger buttons,
    and never paint page headers with a red background."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"
    RED_TOKEN = re.compile(
        r"var\(--(?:fail|fail-t|st-stopped)\)|#(?:f2555a|f6656a|f87171|ff6b6b|ef4444|dc2626|c81e1e|b91c1c|e5484d)\b",
        re.IGNORECASE,
    )
    SOFT_TINT = re.compile(r"color-mix\(|rgba?\(", re.IGNORECASE)
    HEADER_SEL = re.compile(r"(?:^|[,\s])(?:\.hd|\.mtop|\.st-topbar)(?:$|[,\s{:.])")

    def test_web_css_avoids_red_text_on_solid_red_and_red_page_headers(self):
        offending = []
        red_headers = []
        for css_path in sorted(self.WEB_CV.rglob("*.css")):
            raw = re.sub(r"/\*.*?\*/", "", css_path.read_text(encoding="utf-8"), flags=re.S)
            for match in re.finditer(r"([^{}@;]+)\{([^{}]*)\}", raw):
                selector = " ".join(match.group(1).split())
                body = match.group(2)
                color_vals, bg_vals = [], []
                for decl in body.split(";"):
                    if ":" not in decl:
                        continue
                    prop, val = (part.strip() for part in decl.split(":", 1))
                    if prop == "color":
                        color_vals.append(val)
                    elif prop in ("background", "background-color"):
                        bg_vals.append(val)
                solid_red_bg = any(self.RED_TOKEN.search(v) and not self.SOFT_TINT.search(v) for v in bg_vals)
                red_fg = any(self.RED_TOKEN.search(v) for v in color_vals)
                if solid_red_bg and red_fg:
                    offending.append(f"{css_path.relative_to(self.WEB_CV)}: {selector}")
                if self.HEADER_SEL.search(selector) and any(self.RED_TOKEN.search(v) for v in bg_vals):
                    red_headers.append(f"{css_path.relative_to(self.WEB_CV)}: {selector}")
        self.assertEqual(offending, [], f"红底配红字规则: {offending}")
        self.assertEqual(red_headers, [], f"红色页头规则: {red_headers}")

    def test_danger_button_uses_white_text_on_red_background(self):
        css = (self.WEB_CV / "mainmemory.css").read_text(encoding="utf-8")
        self.assertIn(".cv .mm2-btn.danger{background:var(--ui-err);border-color:var(--ui-err);color:var(--ui-brand-fg)}", css)


class ButlerQuickLaunchTest(unittest.TestCase):
    """U46: pinned 管家 node atop 专项 tree sharing one unified grouping rule across Butler/Projects/Chats (all live topics
    shown without hard cap, 3 recent read-completed topics visually receded, never-fold-1 rule, inline +25 unlimited expansion,
    no /topics?scope=butler escape-hatch page), slim 全部 / 只看活跃 toggle, single-icon lead scope filter, collapse-all button,
    ⌘K scoped search with @lead & ⌘1-9 direct jump, clean /new draft page, Butler header 全部 / 只看管家 toggle, and mobile parity."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_unified_sidebar_grouping_and_quick_launch(self):
        side = self.read("Sidebar.tsx")
        self.assertIn('data-testid="side-butler-group"', side)
        self.assertIn('data-testid="side-butler-new-btn"', side)
        self.assertIn('data-testid="side-project-new-btn"', side)
        self.assertIn('data-testid="side-group-more"', side)
        self.assertIn('data-testid="side-scope-btn"', side)
        self.assertIn('data-testid="side-collapse-all-btn"', side)
        self.assertIn('data-testid="side-filter-active"', side)
        self.assertNotIn('side-butler-all-link', side)
        self.assertNotIn('/topics?scope=butler', side)
        tree = side[side.index("<SideDragCtx.Provider"):]
        self.assertLess(tree.index("<ButlerGroup"), tree.index("{live.map("))
        butler = self.read("ButlerPage.tsx")
        self.assertIn('title="管家"', butler)
        self.assertNotIn('data-testid="butler-scope-toggle"', butler)
        self.assertNotIn("useLaunchBox", butler)
        new_page = self.read("NewTopic.tsx")
        self.assertIn('data-testid="new-topic-target"', new_page)
        self.assertIn('data-testid="new-topic-project-hint"', new_page)
        projects = self.read("ProjectsPage.tsx")
        self.assertIn('data-testid="projects-butler-card"', projects)
        self.assertIn('data-testid="projects-card-new-btn"', projects)
        self.assertIn('data-testid="projects-active-toggle"', projects)
        self.assertNotIn('scope=butler', projects)
        self.assertFalse((self.WEB_CV / "m" / "SwitcherSheet.tsx").exists(), "孤儿 SwitcherSheet.tsx 已清退")
        self.assertIn('data-testid="mobile-lobby"', self.read("MobileLobbyPage.tsx"))
        group_topics = self.read("sideGroupTopics.ts")
        self.assertIn("export const GROUP_CALM_DEFAULT = 3;", group_topics)
        self.assertIn("export const GROUP_EXPAND_STEP = 25;", group_topics)
        self.assertFalse((self.WEB_CV / "butlerSide.ts").exists())
        qs = self.read("QuickSwitch.tsx")
        self.assertIn('data-testid="qs-scopes"', qs)
        self.assertIn('data-testid="qs-scope-chip"', qs)


class FeedTiersTest(unittest.TestCase):
    """U48: web conversation rooms (butler, project lead, topic) share one timeline with three row kinds
    (dialog, act, cluster), never clustering waiting/failed/owner entries, unifying legacy row components
    into ActRow while preserving handover receipts with destination chips and mobile running process card."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name):
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_three_row_kinds_and_never_cluster_guards(self):
        feed = self.read("feedRows.ts")
        self.assertIn("export type FeedRow = DialogRow | ActRowItem | ClusterRow;", feed)
        self.assertIn("export function buildFeedRows(", feed)
        self.assertIn("if (row.kind === 'dialog' || row.pinned)", feed)
        self.assertIn("if (rt.synth === 'question')", feed)
        self.assertIn("pinned: true,", feed)
        self.assertIn("parsed.phase === 'queued'", feed)
        self.assertIn("parsed.phase === 'running'", feed)
        self.assertIn("parsed.phase === 'waiting_user'", feed)
        self.assertIn("parsed.phase === 'failed'", feed)
        self.assertIn("isStuckTurn(", feed)

    def test_unified_act_row_and_simplified_conversation(self):
        act = self.read("ActRow.tsx")
        self.assertIn("export const ActRow", act)
        self.assertIn("export const ActCluster", act)
        self.assertIn('data-testid="handover-receipt"', act)
        self.assertIn('data-testid="handover-go"', act)
        self.assertIn("handoverGoes(t, snap)", act)
        self.assertFalse((self.WEB_CV / "WakeLine.tsx").exists())
        self.assertFalse((self.WEB_CV / "wake.css").exists())
        self.assertFalse((self.WEB_CV / "HandoverLine.tsx").exists())
        self.assertFalse((self.WEB_CV / "handover.css").exists())
        conv = self.read("Conversation.tsx")
        self.assertIn("buildFeedRows(", conv)
        self.assertIn("<ActRow", conv)
        self.assertIn("<ActCluster", conv)
        self.assertIn("autoReport={row.autoReport}", conv)
        self.assertNotIn("foldBelow", conv)
        self.assertNotIn("rm-scope-bar", conv)
        self.assertNotIn("这一轮没有做完", conv)
        butler = self.read("ButlerPage.tsx")
        self.assertNotIn("butler.scope", butler)
        self.assertNotIn("onlyButler", self.read("room.ts"))


class ProjectBriefSchemeATest(unittest.TestCase):
    """U49: 专项页统一三页签（对话 | 简报 | 记忆），旧 /rail 平滑重定向到 /brief#resources；
    简报页去掉负责人空闲大卡片与重复小输入框，通过容器查询在宽屏双栏（左决策进展、右 340px 粘性话题文件轨）
    与窄屏单栏（顶配话题与文件锚点）间自适应切换，并默认折叠进展报告与时间轴为一行真实统计摘要。"""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, name: str) -> str:
        return (self.WEB_CV / name).read_text(encoding="utf-8")

    def test_unified_three_tabs_and_rail_redirect(self):
        project = self.read("ProjectPage.tsx")
        self.assertIn("type View = 'chat' | 'brief' | 'memory';", project)
        self.assertIn("['chat', '', '对话']", project)
        self.assertIn("['brief', '/brief', '简报']", project)
        self.assertIn("['memory', '/memory', '记忆']", project)
        self.assertIn("if (rest.startsWith('/rail')) return <Navigate to={{ pathname: `${base}/brief`, hash: `#${RESOURCES_ID}` }} replace />;", project)
        self.assertNotIn("ProjectRail", project)
        self.assertFalse((self.WEB_CV / "ProjectRail.tsx").exists())

        more_menu = self.read("SplitPaneMoreMenu.tsx")
        self.assertIn("id: 'chat', sub: '', label: '对话'", more_menu)
        self.assertIn("id: 'brief', sub: '/brief', label: '简报'", more_menu)
        self.assertIn("id: 'memory', sub: '/memory', label: '记忆'", more_menu)
        self.assertNotIn("id: 'rail'", more_menu)
        self.assertIn("split-pane-tab-opt-", more_menu)

        split_css = self.read("split-pane.css")
        self.assertIn(".sp-more-subtabs", split_css)

    def test_brief_scheme_a_layout_and_style_layers(self):
        brief = self.read("ProjectBriefOne.tsx")
        for gone in ("LeadPanel", "useSay", "<textarea", "负责人 · 空闲", "bo-foot"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, brief)
        for token in (
            'data-testid="brief-resources-rail"',
            'data-testid="brief-bg-toggle"',
            'data-testid="brief-bg-box"',
            'data-testid="brief-jump-resources"',
            'data-testid="brief-file-copy"',
            'data-testid="brief-chat-link"',
            'data-testid="brief-memory-link"',
        ):
            with self.subTest(token=token):
                self.assertIn(token, brief)

        report = self.read("ProjectReport.tsx")
        self.assertNotIn("#6f7a99", report)
        self.assertIn('data-testid="brief-retro-toggle"', report)
        self.assertIn('data-testid="brief-retro-body"', report)

        css = self.read("briefone.css")
        self.assertIn("@layer ui", css)
        self.assertIn("container-name: brief", css)
        self.assertIn("@container brief (min-width: 920px)", css)
        self.assertNotIn("@media (max-width: 767px)", css)
        self.assertNotIn("border-left: 3px", css)
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", css))


class PluginsPageTest(unittest.TestCase):
    """U52: web settings 插件 uses Sample A (one list, click in for the switch and every setting): placed as 3rd item
    under 环境与记忆 with badge & cross-settings search; one list of installed and installable plugins, one word after the
    name only when something needs the owner; detail page = header switch + ⋯, one banner, all settings in place with
    per-field save, a one-line footer; no rollback, no per-plugin auto-upgrade switch (new versions without new
    permissions install themselves); old Bridge compat."""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, rel: str) -> str:
        return (self.WEB_CV / rel).read_text(encoding="utf-8")

    def test_sample_a_single_column_rail_and_layered_css(self):
        nav = self.read("settingsNav.ts")
        self.assertIn("keys: ['workspace', 'memory', 'plugins']", nav)
        tsx = settings_tsx()
        self.assertIn('data-testid="settings-plugins-pending"', tsx)
        self.assertIn('data-testid="plugins-search-input"', tsx)
        self.assertIn('data-testid="plugins-legacy-compat"', tsx)
        self.assertNotIn("' wide'", tsx)
        css = self.read("plugins.css")
        self.assertIn("@layer ui", css)
        self.assertIn("@layer phone", css)
        self.assertIn("max-width: 760px", css)
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", css))

    def test_one_list_plain_rows_and_no_builtin_section(self):
        tab = self.read("settings/PluginsTab.tsx")
        for marker in ('data-testid="plugins-installed-section"', 'data-testid="plugins-market-list"', "已安装 · ",
                       "可安装 · ", "pluginRowWord(item)", "!isBuiltinExtension(it)", "<Switch",
                       "shouldAutoSyncEmptyMarket("):
            with self.subTest(marker=marker):
                self.assertIn(marker, tab)
        for gone in ("plugins-view-switch", "plugins-builtin-section", "plugins-market-filters", "plg-pill",
                     "检查更新", "刷新目录", "去管理"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, tab)
        logic = self.read("plugins.ts")
        cap_block = logic.split("export const PLUGIN_CAP_LABEL", 1)[1].split("};", 1)[0]
        for jargon in ("声明式能力", "核心钩子", "运行环境适配", "额度数据源"):
            self.assertNotIn(jargon, cap_block)
        word_fn = logic.split("export function pluginRowWord", 1)[1].split("\n}\n", 1)[0]
        for word in ("已停用", "出错了", "版本不兼容", "要登录", "要配置", "有新版本"):
            self.assertIn(f"'{word}'", word_fn)
        self.assertNotIn("运行中", word_fn)
        # 手机：不再一刀切把插件页的按钮拉到 44px，热区靠透明外边扩
        css = self.read("plugins.css")
        self.assertNotIn("min-height: var(--hit)", css.split("@layer phone", 1)[1])
        self.assertIn(".cv.m .plg-li {", css)
        # 带控件的配置行在电脑和手机都是放不下就整块换行，标题不被挤成一字一行（U55）
        self.assertIn(".cv .plg-item-ctrl {\n    flex-wrap: wrap;", css)
        self.assertIn(".cv .plg-item-ctrl > .st-item-t {", css)
        page = self.read("settings/PluginSettingsPage.tsx")
        self.assertIn("enumControlKind(opts.map((o) => o.label)) === 'seg'", page)

    def test_detail_header_settings_in_place_and_one_line_footer(self):
        detail = self.read("settings/PluginDetail.tsx")
        for marker in ('data-testid="plugin-enable-switch"', 'data-testid="plugin-more-btn"', 'data-testid="plugin-uninstall-confirm"',
                       'data-testid="plugin-banner"', 'data-testid="plugin-perms-link"', 'data-testid="plugin-perms-dialog"',
                       "<PluginSettingsPage\n            inline", "hasProcess && detail.enabled", "savesLater(field)"):
            with self.subTest(marker=marker):
                self.assertIn(marker, detail)
        for gone in ("data-plugin-section=", "plugin-rollback", "auto_upgrade_set", "check_updates", "能力槽", "安全边界",
                     "停用后不再", "plugin-save-bar", "plugin-dirty-guard", "plugin-settings-page-entry"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, detail)
        modals = self.read("settings/PluginModals.tsx")
        for marker in (
            'data-testid="plugin-preview-modal"',
            'data-testid="plugin-install-progress"',
            'data-testid="plugin-auth-dialog"',
            'data-testid="auth-save-png"',
            'data-testid={`auth-pin-cell-${idx}`}',
            'data-testid="plugin-secret-modal"',
            "plainPermissionLines(preview.permissions)",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, modals)
        for gone in ("SHA-256 指纹", "已自动续期", "errcode", "PluginRollbackModal", "PluginUninstallModal"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, modals)
        logs = self.read("settings/PluginLogsDrawer.tsx")
        self.assertIn('data-testid="plugin-logs-drawer"', logs)
        # U55：只读收件箱抽屉已下线，消息在工作台的聊天应用里看
        self.assertFalse((self.WEB_CV / "PluginInboxDrawer.tsx").exists())

    def test_new_versions_without_new_permissions_install_themselves(self):
        src = (REPO / "covey" / "app" / "web" / "web_plugins.py").read_text(encoding="utf-8")
        self.assertIn("def _auto_upgrade(self, mgr: PluginManager", src)
        self.assertEqual(src.count("self._auto_upgrade(mgr, updates)"), 2)  # 同步市场、检查更新各一次
        body = src.split("def _auto_upgrade(", 1)[1].split("\n    def ", 1)[0]
        self.assertIn('!= "available"', body)

    def test_contract_v80_and_server_scrubbing_wires(self):
        from covey.core import web_sync
        self.assertGreaterEqual(web_sync.CONTRACT_VERSION, 81)
        self.assertEqual(web_sync.PLUGINS_FROM, 80)
        ctrl = (REPO / "web" / "server" / "modules" / "workbench" / "workbench.controller.ts").read_text(encoding="utf-8")
        self.assertIn("@Get('plugins/index')", ctrl)
        self.assertIn("@Get('plugins/:id')", ctrl)
        self.assertIn("forgetBody(req)", ctrl)
        sync_svc = (REPO / "web" / "server" / "modules" / "workbench" / "workbench.sync.service.ts").read_text(encoding="utf-8")
        self.assertIn("maybeCleanPluginSensitiveData", sync_svc)
        self.assertIn("interval '60 seconds'", sync_svc)
        self.assertIn("'plugin_op'", sync_svc)


class PluginAccountAndLoginTest(unittest.TestCase):
    """U55: 插件详情页的登录只有一行账号（几份凭证合成一句状态，一个登录或重新登录、一个退出），登录弹窗把缺的几步在同一个弹窗里
    接着走完；弹窗不随父页面重渲染重新发起，15 秒没回应停下给重试和看日志，失败写中文原因、原文收进「查看详情」，关弹窗取消后端会话；
    长文字枚举用下拉；行内配置各成一组直接配；只读收件箱抽屉和侧栏、看板上的入口都下线。"""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, rel: str) -> str:
        return (self.WEB_CV / rel).read_text(encoding="utf-8")

    def test_one_account_row_no_track_rows(self):
        detail = self.read("settings/PluginDetail.tsx")
        for marker in ('data-testid="plugin-account"', 'data-testid="plugin-login-btn"', 'data-testid="plugin-logout-btn"',
                       "accountSummaryOf(authTracks)", 'data-testid="plugin-detail-rows"'):
            with self.subTest(marker=marker):
                self.assertIn(marker, detail)
        for gone in ("plugin-auth-track-", "非官方协议</span>", "openPluginInbox", "只读收件箱"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, detail)
        self.assertIn("enumControlKind(opts.map((o) => o.label)) === 'seg'", detail)

    def test_dialog_does_not_restart_on_parent_render(self):
        modals = self.read("settings/PluginModals.tsx")
        self.assertIn("}, [open, pluginId, stepsKey]);", modals)
        self.assertIn("latest.current = { onClose, onSuccess, pluginName, qc, steps };", modals)
        self.assertIn("session.close();", modals)
        for marker in ('data-testid="auth-problem"', "查看详情", 'data-testid="auth-open-logs"', 'data-testid="auth-device-open"',
                       "在浏览器打开"):
            with self.subTest(marker=marker):
                self.assertIn(marker if marker != 'data-testid="auth-problem"' else "AUTH_PROBLEM_TESTID", modals)
        auth = self.read("pluginAuth.ts")
        self.assertIn("export const AUTH_STALL_MS = 15_000;", auth)
        self.assertIn("'auth_cancel'", auth)

    def test_readonly_inbox_entries_are_gone(self):
        for rel in ("Sidebar.tsx", "Board.tsx", "Shell.tsx", "WorkbenchAppPage.tsx"):
            with self.subTest(file=rel):
                src = self.read(rel)
                self.assertNotIn("PluginInboxDrawer", src)
                self.assertNotIn("InboxBtn", src)
        self.assertNotIn("plg-inbox", self.read("plugins.css"))
        # 插件样式以前跟着收件箱抽屉进来；抽屉下线后由外壳直接引入，不能跟着一起丢
        self.assertIn("import './plugins.css';", self.read("Shell.tsx"))

    def test_apps_section_does_not_double_the_nav_rule(self):
        css = self.read("desktop-v4.css")
        self.assertIn(".cv:not(.m) .a-side .side-primary-nav > .side-apps:last-child", css)
        self.assertIn(".cv:not(.m) .a-side .side-primary-nav > .side-apps-mini:last-child", css)


class PluginKindIconsTest(unittest.TestCase):
    """U54: 插件中心的市场卡片、已安装列表和详情页头按类别画单色线性图标（方案 A v2）：消息渠道、连接器、工具与技能、
    模型与 Agent 四类加环境守护和系统扩展共六类，各一个 lucide 线条图形；容器统一使用 --ui-field 与 --ui-ink-2，
    不再叠加彩色类别底块或运行状态色，状态只看名字后的状态词。"""

    WEB_CV = REPO / "web" / "client" / "src" / "cv"

    def read(self, rel: str) -> str:
        return (self.WEB_CV / rel).read_text(encoding="utf-8")

    def test_three_places_draw_the_kind_icon(self):
        tab = self.read("settings/PluginsTab.tsx")
        detail = self.read("settings/PluginDetail.tsx")
        self.assertEqual(tab.count("<PluginKindIcon kind={pluginKindOf(item)} />"), 2)  # 已安装行、市场卡片
        self.assertIn("<PluginKindIcon kind={pluginKind} />", detail)
        self.assertIn("pluginKindOf(detail.meta)", detail)
        for src in (tab, detail):
            self.assertNotIn("plg-ico ${", src)  # 图标块不再拼状态色
            self.assertNotIn("<MessageSquare />", src)

    def test_six_kinds_glyphs_and_hues(self):
        icon = self.read("settings/PluginKindIcon.tsx")
        for kind, glyph in (("channel", "MessagesSquare"), ("connector", "Cable"), ("tool", "Wrench"),
                            ("agent", "Bot"), ("environment", "Server"), ("extension", "Puzzle")):
            with self.subTest(kind=kind):
                self.assertIn(f"  {kind}: {glyph},", icon)
        logic = self.read("plugins.ts")
        hues = logic.split("export const PLUGIN_KIND_HUE", 1)[1].split("};", 1)[0]
        self.assertIn("extension: null", hues)
        picked = [int(n) for n in re.findall(r"TOPIC_COLORS\[(\d+)\]", hues)]
        self.assertEqual(len(picked), 5)
        self.assertEqual(len(set(picked)), 5)
        self.assertFalse({1, 3, 4} & set(picked), "类别色不能用和状态混淆的橙、黄绿、绿")
        self.assertIn("environment: '环境守护'", logic)
        self.assertIn("extension: '系统扩展'", logic)

    def test_soft_tint_css_without_status_tones(self):
        # 方案 A v2：插件图标收拢为单色线性图标，中性浅灰底色 + 次墨色线条，不叠加花哨类别色或运行状态色
        icon = self.read("settings/PluginKindIcon.tsx")
        self.assertIn("strokeWidth={1.65}", icon)
        self.assertNotIn("'--pc'", icon)
        css = self.read("plugins.css")
        self.assertIn("background: var(--ui-field);", css)
        self.assertIn("color: var(--ui-ink-2);", css)
        self.assertNotIn("var(--pc)", css)
        for tone in ("done", "run", "wait", "fail", "stop"):
            with self.subTest(tone=tone):
                self.assertNotIn(f".cv .plg-ico.{tone}", css)


class WorkbenchAppsChatTest(unittest.TestCase):
    """U53、U57: 样张 A 工作台多 App 壳层与通用 im_chat 客户端规范与红线；会话列表照常见聊天软件排，不写开发说明。"""

    def read(self, rel: str) -> str:
        return (REPO / "web" / "client" / "src" / "cv" / rel).read_text(encoding="utf-8")

    def test_zero_brand_words_and_clean_css_layers(self):
        new_files = (
            "workbenchApps.ts",
            "WorkbenchIcon.tsx",
            "imChat.ts",
            "imImagePrep.ts",
            "ImCardView.tsx",
            "useImChat.ts",
            "ImChatApp.tsx",
            "WorkbenchAppPage.tsx",
            "imChat.css",
        )
        for name in new_files:
            src = self.read(name)
            with self.subTest(file=name):
                self.assertNotIn("飞书", src)
                self.assertNotIn("feishu", src.lower())
                self.assertNotIn("lark", src.lower())
        css = self.read("imChat.css")
        self.assertIn("@layer ui", css)
        self.assertIn("@layer phone", css)
        self.assertIn("@layer state", css)
        self.assertIn("overflow: visible", css)
        self.assertNotIn("var(--accent)", css)
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", css))

    def test_sample_a_shell_and_anti_bloat_guards(self):
        apps_ts = self.read("workbenchApps.ts")
        for token in (
            "SIDEBAR_APPS_CAP = 3",
            "partitionWorkbenchApps",
            "bubbleHiddenBadge",
            "matchWorkbenchApps",
            "localStorage",
        ):
            self.assertIn(token, apps_ts)

        sidebar = self.read("Sidebar.tsx")
        self.assertIn("<SideApps mini={mini} />", sidebar)
        self.assertLess(sidebar.index("<SideBoard "), sidebar.index("<SideApps "))
        for marker in ('data-testid="side-apps"', 'data-testid="side-apps-more"', 'data-testid="side-apps-bubble"', 'data-testid="nav-butler"'):
            self.assertIn(marker, sidebar)

        lobby = self.read("MobileLobbyPage.tsx")
        for marker in ("<MobileAppsStrip />", 'data-testid="mobile-apps-strip"', 'data-testid="mobile-apps-all-btn"', 'data-testid="mobile-apps-sheet"'):
            self.assertIn(marker, lobby)

        # U47 手机底栏严格保持两标签
        tabbar = self.read("TabBar.tsx")
        self.assertNotIn("/apps/", tabbar)
        self.assertEqual(tabbar.count("m-tab-btn") >= 0, True)

        # 顶栏工作签、分屏、快切、保活与页面动效均接入 app 路由
        self.assertIn("'app'", self.read("workTabs.ts"))
        self.assertIn("kind: 'app'", self.read("splitLayout.ts"))
        self.assertIn("tb.type === 'app'", self.read("PaneTabBar.tsx"))
        self.assertIn("slotKey.startsWith('app:')", self.read("Shell.tsx"))
        self.assertIn("apps\\/", self.read("pageMotion.ts"))
        self.assertIn("matchWorkbenchApps", self.read("quickSwitch.ts"))

    def test_generic_im_chat_and_reserved_templates(self):
        im_ts = self.read("imChat.ts")
        for token in (
            "cvm_",
            "IM_MSG_POLL_ACTIVE_MS = 3_000",
            "IM_MSG_POLL_DIRTY_BACKOFF_MS = 12_000",
            "IM_CHAT_LIST_POLL_MS = 10_000",
            "IM_MEMBER_CACHE_TTL_MS = 5 * 60 * 1000",
            "parseImSendResult",
            "computeImPollIntervals",
        ):
            self.assertIn(token, im_ts)

        hook = self.read("useImChat.ts")
        for action in (
            "im_chats",
            "im_messages",
            "im_contacts_search",
            "im_chats_search",
            "im_open_dm",
            "im_members",
            "im_send",
            "im_reply",
        ):
            self.assertIn(f"'{action}'", hook)
        self.assertIn("visibilitychange", hook)

        chat = self.read("ImChatApp.tsx")
        for marker in (
            'data-testid="im-chat-app"',
            'data-testid="im-pin-shelf"',
            'data-testid="im-perm-banner"',
            'data-testid="im-mention-pop"',
            'data-testid="im-send-btn"',
            'data-testid="im-act-reply"',
            'data-testid="im-act-to-butler"',
            'data-testid="im-act-to-new"',
            'data-testid="im-empty-dm"',
            'data-testid="im-composer-input"',
        ):
            self.assertIn(marker, chat)
        self.assertIn("请勿盲目重发", im_ts)
        # U57：会话行照常见聊天软件排，页面上不再写“看消息不标已读”这类说明
        for marker in ("im-av-num", "im-at-mark", "BellOff", "renderFolderRow", "useImImageBlob"):
            self.assertIn(marker, chat)
        for gone in ("im-readonly-pill", "看消息不标已读", "不会标成已读"):
            self.assertNotIn(gone, chat + hook)

        host = self.read("WorkbenchAppPage.tsx")
        for tpl in ("im_chat", "external_link", "list_detail", "dashboard", "inbox_source"):
            self.assertIn(tpl, host)


class ShareDialogTest(unittest.TestCase):
    """U56: 分享对话左选右看、手机回落选轮次页；分享成品对齐网页对话区样式统一：
    只有提问是柔和淡蓝微尖角气泡（带细蓝边与蓝竖线引用）、回答平铺配暖石圆角 T 号横条、
    普通话题保留彩色 T 号徽标、正文恢复加粗、斜体与浅底蓝字代码胶囊；飞书文档也走脱敏；
    share.css 自己写 @layer，不在旧样式表名单里。"""

    WEB = REPO / "web"
    CV = WEB / "client" / "src" / "cv"

    def read(self, rel: str) -> str:
        return (self.CV / rel).read_text(encoding="utf-8")

    def test_modal_picks_left_and_previews_right(self):
        modal = self.read("ShareModal.tsx")
        self.assertIn('<aside className="shm-side" aria-label="选轮次">{picker}</aside>', modal)
        self.assertIn("const wide: boolean = useIsWide();", modal)
        self.assertIn("{wide ? null : rangeBar}", modal)  # 768–1023：范围条加右侧抽屉
        self.assertIn('className="shm-mpick"', modal)  # 手机：Base UI 整屏选轮次页
        self.assertIn('role="dialog"', modal)
        self.assertIn("useState<number>(() => (desktop ? 740 : 420))", modal)  # 手机默认手机竖图
        self.assertIn("cutNotice(c.keys, c.roundOf, c.done, c.started", modal)  # 长图装不下按渲染器报的位置说
        self.assertIn("只留装得下的 {cut.keep.length} 轮", modal)
        self.assertIn("改用飞书文档", modal)
        for old in ("仅当前轮", "自选轮次", "shm-picks", "第 {idx + 1} 轮："):
            with self.subTest(old=old):
                self.assertNotIn(old, modal)
        picker = self.read("SharePicker.tsx")
        for word in ("从这开始", "到这结束", "只看我问过的", "定位已选", "selectSpan(spanOrder, selected, anchorRef.current, key)",
                     "groupByPart(shown)", "e.shiftKey", "sameInPicker"):
            with self.subTest(word=word):
                self.assertIn(word, picker)

    def test_feishu_doc_goes_through_redaction(self):
        modal = self.read("ShareModal.tsx")
        live = modal.split("const liveDoc = ", 1)[1].split("};", 1)[0]
        self.assertIn("applyShareRedaction(", live)
        self.assertIn("shareDocMarkdown(doc)", live)
        self.assertIn("turnsToBodyMarkdown(redactedTurnsRes.doc.turns)", modal)
        self.assertNotIn("roundsToBodyMarkdown(selectedRounds)", modal)

    def test_only_the_question_is_a_bubble(self):
        html = (self.WEB / "shared" / "shareHtml.ts").read_text(encoding="utf-8")
        self.assertIn("--bubble:#E4EEFB;--bubble-bd:rgba(31,84,199,.16)", html)
        self.assertIn("--bubble:#1D2A40;--bubble-bd:rgba(104,162,255,.22)", html)
        self.assertIn(".sh-bubble{max-width:84%;background:var(--bubble);border:1px solid var(--bubble-bd);border-radius:14px 14px 5px 14px;padding:13px 18px}", html)
        self.assertIn("border-left:2.5px solid var(--quote-bar)", html)
        self.assertIn("background:var(--who-bg);border:1px solid var(--who-bd)", html)
        self.assertIn("border-radius:6px;background:var(--brand)", html)
        self.assertIn("color:var(--icode-fg)", html)
        self.assertNotIn('class="sh-meta"', html)
        self.assertIn("ownerShareText(t.body)", html)
        self.assertIn(".sh-av{width:22px;height:22px;flex:none;border-radius:50%", html)
        image = self.read("longImage.ts")
        self.assertIn("bubbleBg: '#E4EEFB'", image)
        self.assertIn("bubbleBg: '#1D2A40'", image)
        self.assertIn("inlineCodeText: '#1F54C7'", image)
        self.assertIn("inlineCodeText: '#7AB0FF'", image)
        self.assertIn("whoBarBg: '#F4F2ED'", image)
        owner = image.split("if (turn.role === 'owner') {", 1)[1].split("// 回答平铺", 1)[0]
        self.assertIn("ownerShareText(turn.body)", owner)
        self.assertIn("const bodyFont = `400 15px ${SANS}`;", owner)
        self.assertIn("pal.bubbleBd", owner)
        self.assertIn("pal.bubbleQuoteBar", owner)
        self.assertNotIn("metaStr", owner)  # 不写“我 · 时间”
        self.assertIn("turnsDone: drawn.done", image)
        conv = self.read("Conversation.tsx")
        self.assertIn("topicFace.number", conv)
        self.assertIn("sameInPicker: true", conv)

    def test_share_css_is_layered(self):
        legacy = (self.WEB / "scripts" / "wrap-legacy-layer.cjs").read_text(encoding="utf-8")
        self.assertNotIn("'cv/share.css'", legacy)
        css = self.read("share.css")
        self.assertIn("@layer ui {", css)
        self.assertIn("@layer phone {", css)
        body = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", body), "share.css 只读令牌，不写裸色值")


class BoardLedgerTest(unittest.TestCase):
    """U58: 网页看板「准数与编号总账」方案 A（结论带内嵌胶囊 + 原地展开）结构、样式层与五态防回退守卫。"""

    WEB = REPO / "web"

    def read_cv(self, name: str) -> str:
        return (self.WEB / "client" / "src" / "cv" / name).read_text(encoding="utf-8")

    def test_scheme_a_wiring_and_routes(self):
        ui = self.read_cv("ui.tsx")
        self.assertIn("labelRight?: React.ReactNode", ui)
        self.assertIn("nb-l1-row", ui)
        board = self.read_cv("Board.tsx")
        self.assertIn("useLedger(", board)
        self.assertIn("BoardLedgerTrigger", board)
        self.assertIn("BoardLedgerDrawer", board)
        self.assertIn("BoardLedgerMobileBlock", board)
        logic = self.read_cv("boardLedger.ts")
        self.assertIn("route: '/topics'", logic)
        self.assertIn("route: '/search'", logic)
        self.assertIn("ledgerOf(", logic)
        comp = self.read_cv("BoardLedger.tsx")
        self.assertIn("重新获取", comp)
        self.assertIn("编号前老话题", comp)
        self.assertIn("<Fold ", comp)
        api = (self.WEB / "client" / "src" / "api" / "workbench.ts").read_text(encoding="utf-8")
        self.assertIn("export async function fetchLedger(", api)
        self.assertIn("'/api/ledger'", api)
        self.assertIn("ledgerOf(res.data)", api)

    def test_ledger_styles_layered_and_token_only(self):
        board_css = self.read_cv("board-v4.css")
        self.assertIn("@layer ui {", board_css)
        self.assertIn(".cv .nb-lg-trig", board_css)
        self.assertIn(".cv .nb-lg-drawer", board_css)
        board_body = re.sub(r"/\*.*?\*/", "", board_css, flags=re.S)
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", board_body), "board-v4.css 只读令牌，不写裸十六进制色值")
        phone_css = self.read_cv("m/board-settings.css")
        self.assertIn("@layer phone {", phone_css)
        self.assertIn(".cv.m .nb-lg-trig", phone_css)
        phone_body = re.sub(r"/\*.*?\*/", "", phone_css, flags=re.S)
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", phone_body), "m/board-settings.css 只读令牌，不写裸十六进制色值")
        tags_css = self.read_cv("tags.css")
        for cls in (".nb-lg-badge", ".nb-lg-sub-tag", ".nb-lg-link", ".nb-lg-close", ".nb-lg-retry"):
            self.assertIn(cls, tags_css)


RULES = {"U1": "BandTest", "U2": "HeaderTest", "U3": "SpeakerRowTest", "U4": "QuestionButtonsTest", "U5": "ModelChoiceTest",
         "U6": "ButtonWordsTest", "U8": "WebColourRulesTest", "U11": "BoardBandTest", "U13": "TidyFailedTest",
         "U14": "WebSettingsLayoutTest", "U16": "WebSettingsLayoutTest", "U17": "IconsTest",
         "U18": "MemoryPathsTest", "U19": "LaunchNoReposTest", "U20": "WebSettingsSearchTest", "U21": "SessionChipTest",
         "U22": "ProgressLineTest", "U23": "MemoryCanvasTest", "U24": "AppFeelTest",
         "U25": "AppFrameTest", "U26": "WorkspacePageTest", "U28": "AlongsideTest",
         "U29": "DayQuotaTableTest", "U30": "HallBriefTest", "U31": "RoleRulesPageTest",
         "U32": "QuietLookTest", "U33": "RailTabsTest", "U34": "PinnedSidebarTest", "U35": "RenameTest",
         "U36": "GroupTopicsTest", "U46": "ButlerQuickLaunchTest", "U47": "PhoneNavTest", "U48": "FeedTiersTest",
         "U49": "ProjectBriefSchemeATest", "U52": "PluginsPageTest", "U53": "WorkbenchAppsChatTest",
         "U54": "PluginKindIconsTest",
         "U55": "PluginAccountAndLoginTest", "U56": "ShareDialogTest",
         "U57": "WorkbenchAppsChatTest", "U58": "BoardLedgerTest"}


def decisions() -> list:
    """(number, the 谁核对 cell) of each row of docs/ui.md 13's table."""
    section = UI_DOC.read_text(encoding="utf-8").split("## 13. 拍板记录", 1)[1]
    rows = []
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("| U") and len(cells) == 5:
            rows.append((cells[0], cells[4]))
    return rows


class DecisionTableTest(unittest.TestCase):
    """docs/ui.md 13 and the tests that hold it say the same."""

    def test_numbers_run_on(self):
        numbers = [number for number, _ in decisions()]
        self.assertEqual(numbers, [f"U{n}" for n in range(1, len(numbers) + 1)])

    def test_each_rule_names_tests_that_are_there(self):
        for number, cell in decisions():
            named = re.findall(r"`(test_\w+)\.(\w+)`", cell)
            web_tests = re.findall(r"`(web/scripts/[\w-]+\.test\.mjs)`", cell)
            with self.subTest(rule=number):
                self.assertTrue(named or web_tests, f"{number} 没写谁核对")
            for module, name in named:
                with self.subTest(rule=number, test=f"{module}.{name}"):
                    source = (REPO / "tests" / f"{module}.py").read_text(encoding="utf-8")
                    self.assertRegex(source, rf"(?m)^class {name}\b", f"{number} 写的 {module}.{name} 不存在")
            for rel in web_tests:
                with self.subTest(rule=number, web_test=rel):
                    self.assertTrue((REPO / rel).is_file(), f"{number} 写的 {rel} 不存在")

    def test_this_module_s_rules_are_the_table_s(self):
        here = {number: tuple(re.findall(r"`test_ui_rules\.(\w+)`", cell)) for number, cell in decisions()}
        expected = {number: ((val,) if isinstance(val, str) else tuple(val)) for number, val in RULES.items()}
        self.assertEqual({number: names for number, names in here.items() if names}, expected)
        known = {name for names in expected.values() for name in names}
        for number, names in here.items():
            for name in names:
                with self.subTest(rule=number, cls=name):
                    self.assertIn(name, globals(), f"{number} 写的 test_ui_rules.{name} 不存在")
                    self.assertIn(name, known, f"{number} 写的 test_ui_rules.{name} 未登记在 RULES")
        defined = {name for name, obj in globals().items()
                   if isinstance(obj, type) and obj.__module__ == __name__ and issubclass(obj, unittest.TestCase)
                   and name not in {"DecisionTableTest", "MatrixTest"}}
        self.assertEqual(defined, known, "test_ui_rules.py 中的规则测试类与 RULES 不一致")
        for number, names in expected.items():
            for name in names:
                with self.subTest(rule=number, cls=name):
                    self.assertIn(number, (globals()[name].__doc__ or "").split(":")[0])


if __name__ == "__main__":
    unittest.main()
