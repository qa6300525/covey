"""T152 c18 Feishu narrow-screen card absorption & customization preservation tests:
- Narrow-screen row button stacking (ui.stacked / ui.beside / ui.topic_row)
- Project card 3-bordered button cap, pj_btns_more text row, direct web link (pj_web), and preserved 48h cold-topic fold
- Recovery card result_actions flow wrapping and 3-bordered button cap (复制诊断 always text)
- 12px side padding across all cards, unframed nested collapsible panels, hairline rule before answer_facts, artifact panel sizing
- Preserved top-level origin_note deep-links and full copyable paths / 40-char commit SHAs
- Action table routing compatibility for bordered and text-demoted buttons"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import REPO  # noqa: E402
from support.cards import walk_dicts  # noqa: E402
from support.world import QuestionFixture  # noqa: E402

from covey.app.card_actions import ACTIONS  # noqa: E402
from covey.cards import answer_card, artifact_panels, elements, project_card as pc, relay_card, ui  # noqa: E402
from covey.cards.elements import find_element  # noqa: E402
from covey.cards.recovery import OTHER_HARNESS, REPORT_KIND, SWITCH_MODEL, result_actions  # noqa: E402
from covey.cards.topic_actions import SWITCH_OPEN  # noqa: E402
from covey.core import web_sync  # noqa: E402

BUTTON = ui.row_button("去回答", tone="primary", url="https://example.invalid/t1")


def buttons_of(element):
    return [column["elements"][0] for column in element["columns"]]


def framed(element):
    return element.get("tag") == "collapsible_panel" and bool(element.get("border"))


class NarrowRowStackingTest(unittest.TestCase):
    def test_topic_row_with_buttons_stacks_under_words_on_narrow_screen(self):
        row = ui.topic_row("waiting", "T505 优化 Bootstrap", "要你定：6 件事", url="https://example.invalid/t505", buttons=[BUTTON])
        outer = row["elements"][0]
        self.assertEqual(outer["flex_mode"], "stretch")
        words, right = outer["columns"]
        self.assertEqual((words["width"], right["width"]), ("weighted", "auto"))
        inner = words["elements"][0]
        self.assertEqual((inner["tag"], inner["flex_mode"], len(inner["columns"])), ("column_set", "none", 2))
        self.assertEqual(right["elements"], [BUTTON])

    def test_topic_row_without_buttons_keeps_non_stacking_row(self):
        row = ui.topic_row("running", "T505 优化 Bootstrap", "现在：在审", url="https://example.invalid/t505")
        outer = row["elements"][0]
        self.assertEqual((outer["flex_mode"], [column["width"] for column in outer["columns"]]), ("none", ["auto", "weighted"]))

    def test_beside_stacks_buttons_when_present(self):
        row = ui.beside([ui.md("提议")], [BUTTON, ui.row_button("不管了", tone="text", value={})])
        self.assertEqual(row["flex_mode"], "stretch")
        self.assertEqual([column["width"] for column in row["columns"]], ["weighted", "auto"])
        self.assertEqual(ui.beside([ui.md("提议")], [])["flex_mode"], "none")


class ProjectCardButtonsWebAndColdFoldTest(unittest.TestCase):
    def project(self, status=pc.RUNNING, **fields):
        return pc.Project(project_id="pj/1", lead_topic="f" * 32, name="迁移", status=status, **fields)

    def test_three_bordered_buttons_and_text_more_row_with_web_link(self):
        with mock.patch.dict(os.environ, {web_sync.ENV: "0"}, clear=False):
            card = pc.project_card(self.project())
        first, second = find_element(card, "pj_btns"), find_element(card, "pj_btns_more")
        self.assertEqual([b["text"]["content"] for b in buttons_of(first)], ["补充", "换配置", "停止专项"])
        self.assertEqual([b["type"] for b in buttons_of(first)], ["default", "default", "danger"])
        self.assertEqual([(b["text"]["content"], b["type"]) for b in buttons_of(second)], [("不要专项", "text")])
        self.assertEqual(find_element(card, "pj_down")["value"]["kind"], pc.DOWN_KIND)

        folder = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or None)
        self.addCleanup(folder.cleanup)
        cfg = Path(folder.name) / "web.json"
        cfg.write_text(json.dumps({"page_url": "https://example.invalid/app/x/"}))
        with mock.patch.dict(os.environ, {web_sync.ENV: "1", web_sync.CONFIG_ENV: str(cfg)}):
            with_web = pc.project_card(self.project())
            done_with_web = pc.project_card(self.project(status=pc.DONE))
        more = buttons_of(find_element(with_web, "pj_btns_more"))
        self.assertEqual([(b["text"]["content"], b["type"]) for b in more], [("不要专项", "text")])
        entry, = buttons_of(find_element(with_web, "pj_open"))
        self.assertEqual(entry["text"]["content"], "打开 Covey")
        self.assertEqual(entry["element_id"], "pj_web")
        self.assertEqual(entry["behaviors"][0]["default_url"], "https://example.invalid/app/x/projects/pj%2F1")
        done_more = buttons_of(find_element(done_with_web, "pj_btns_more"))
        self.assertEqual([b["element_id"] for b in done_more], ["pj_web"])
        self.assertIsNone(find_element(done_with_web, "pj_btns"))

    def test_cold_member_auto_fold_is_preserved(self):
        hot = pc.Member(topic_id="a1b2c3000000", status=pc.RUNNING, label="T101", title="活跃改造")
        cold = pc.Member(topic_id="d4e5f6000000", status=pc.STOPPED, label="T102", title="48h冷话题", cold=True)
        card = pc.project_card(self.project(members=(hot, cold)))
        self.assertIsNotNone(find_element(card, "pt_a1b2c3_r"))
        self.assertIsNone(find_element(card, "pt_d4e5f6_s"))
        ended = find_element(card, "pj_ended")
        self.assertIn("已收起 1 个", ended["header"]["title"]["content"])


class RecoveryRowAndActionRoutingTest(unittest.TestCase):
    def test_recovery_row_wraps_and_caps_bordered_buttons_at_three(self):
        row = result_actions("t" * 16, 7, "现在重试", stop_kind="bridge_auto_retry_stop",
                             follow_ups=(SWITCH_MODEL, OTHER_HARNESS), route=("claude", 3))
        self.assertEqual((row["element_id"], row["flex_mode"]), ("result_actions", "flow"))
        self.assertEqual({col["width"] for col in row["columns"]}, {"auto"})
        shown = buttons_of(row)
        self.assertEqual([(b["text"]["content"], b["type"]) for b in shown],
                         [("现在重试", "default"), ("停止自动重试", "default"), ("换个模型", "default"), ("换个 Harness", "text")])
        self.assertEqual([b["value"]["kind"] for b in shown],
                         ["bridge_job_retry", "bridge_auto_retry_stop", SWITCH_OPEN, SWITCH_OPEN])
        self.assertTrue(shown[3]["value"]["other"])

        diag_row = result_actions("t" * 16, 7, "检查并继续", follow_ups=("diagnose", "split"))
        diag_shown = buttons_of(diag_row)
        self.assertEqual([(b["text"]["content"], b["type"]) for b in diag_shown],
                         [("检查并继续", "default"), ("看原因", "default"), ("拆小再试", "default"), ("复制诊断", "text")])
        self.assertEqual(diag_shown[3]["value"]["kind"], REPORT_KIND)
        self.assertNotIn('"weighted"', json.dumps(diag_row))

    def test_all_project_and_recovery_callback_kinds_remain_registered(self):
        from covey.app.auto_retry import CANCEL_KIND

        proj = pc.Project(project_id="p1", lead_topic="f" * 32, name="专项", status=pc.RUNNING)
        proj_rows = pc.buttons(proj)
        rec_row = result_actions("t" * 16, 7, "检查并继续", stop_kind=CANCEL_KIND,
                                 follow_ups=("diagnose", "split", SWITCH_MODEL, OTHER_HARNESS), route=("claude", 3))
        for btn in [*buttons_of(proj_rows[0]), *buttons_of(proj_rows[1]), *buttons_of(rec_row)]:
            if "value" in btn:
                kind = btn["value"]["kind"]
                self.assertTrue(kind == SWITCH_OPEN or kind in ACTIONS, f"Unregistered button kind: {kind}")


class PaddingNestedBorderAndOriginPreservationTest(unittest.TestCase):
    def test_panel_sides_are_12px_and_no_card_pads_sides_by_14px(self):
        head = elements.panel_header("usage", "用量")
        built = elements.styled_panel(head, [elements.md("x")], "用量")
        self.assertEqual(built["header"]["padding"], "10px 12px 0px 12px")
        self.assertEqual(built["body"]["padding"], "6px 12px 12px 12px")
        found = []
        for path in sorted((REPO / "covey" / "cards").glob("*.py")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"padding\W+\d+px \d+px \d+px \d+px", line) and re.search(r"\d+px 14px", line):
                    found.append(f"{path.name}:{number}")
        self.assertEqual(found, [])

    def test_unframed_strips_nested_fold_borders_and_subtask_trace_panel_is_borderless(self):
        files = elements.markdown_panel(answer_card.ARTIFACTS_ID, "产物 2 个 · a.md 等", "- a\n- b", quiet=True)
        change = {"commit": "a6bc148d38ce8c230e96e", "deployed": "第 98 代", "verified": "全量通过"}
        parts = answer_card.tail(files, inputs=["Claude Code"], outputs=["用时 5秒"], change=change)
        outer = next(p for p in parts if isinstance(p, dict) and p.get("element_id") == answer_card.DETAILS_ID)
        self.assertTrue(framed(outer))
        self.assertFalse([p for p in outer["elements"] if framed(p)])
        # No double <hr> right below collapsible relay_details.
        self.assertFalse([p for p in parts if isinstance(p, dict) and p.get("tag") == "hr"])
        source = (REPO / "covey" / "cards" / "trace_view.py").read_text(encoding="utf-8")
        self.assertRegex(source, r'markdown_panel\("sub_".*border=False\)')

    def test_artifact_panel_note_and_retry_button_sizes_and_origin_deep_link_preserved(self):
        panel = artifact_panels.drive_artifact_panel(["/abs/report.md"], {"job_id": 9}, "t1", ledger=None)
        self.assertEqual(panel["elements"][1]["text_size"], "notation")
        self.assertEqual(panel["elements"][2]["size"], "small")

        ask = answer_card.ask_block("帮我看下", who="T152 我想和你探讨一下", doing="done",
                                    scope="covey", project_id="p1",
                                    web_url="https://example.invalid/projects/p1/graph?sel=t152",
                                    web_label="在全图里看 ↗")
        built, _ = relay_card.relay_card("T152", relay_card.DONE, text="已完成。", inputs=["AGY"], outputs=["用时 2秒"], ask=ask)
        origin = find_element(built, answer_card.ORIGIN_ID)
        self.assertIsNotNone(origin)
        self.assertIn("[在全图里看 ↗](https://example.invalid/projects/p1/graph?sel=t152)", origin["content"])


class FeishuQuietProjectWebEntryTest(unittest.TestCase):
    """When COVEY_FEISHU_QUIET=1 suppresses standalone project cards, every Feishu card surface representing a project
    (the lead's top-level question card, answer card, pause ask_card, and the 看板's project blocks) carries 「打开 Covey」
    straight to /projects/<id>."""

    def test_lead_question_answer_pause_and_board_cards_carry_project_web_entry_under_feishu_quiet(self):
        from types import SimpleNamespace
        from covey.app import answer_cards as app_answer_cards, question_display
        from covey.cards import board, review
        from covey.core import butler, projects as core_projects

        folder = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or None)
        self.addCleanup(folder.cleanup)
        state = Path(folder.name) / "state"
        state.mkdir(parents=True, exist_ok=True)
        prev_state = butler.configure_state(state)
        self.addCleanup(butler.configure_state, prev_state)
        cfg = Path(folder.name) / "web.json"
        cfg.write_text(json.dumps({"page_url": "https://bytedance.feishuapp.com/app/app_demo"}))

        pid = "demo0001"
        chat = "oc_owner"
        proj_rec = core_projects.new_record(chat_id=chat, name="Covey协作体验改造", project_id=pid)
        lead_topic = proj_rec["lead_topic_id"]
        core_projects.create(state, proj_rec)
        lead_tdir = state / "topics" / lead_topic
        lead_tdir.mkdir(parents=True, exist_ok=True)
        (lead_tdir / "topic.json").write_text(json.dumps({"chat_id": chat, "project": {"id": pid, "role": "lead"}}))

        with mock.patch.dict(os.environ, {
            "COVEY_BUTLER": "1",
            "COVEY_MANAGED": "1",
            "COVEY_PROJECTS": "1",
            "COVEY_FEISHU_QUIET": "1",
            web_sync.ENV: "1",
            web_sync.CONFIG_ENV: str(cfg),
        }):
            # 1. Lead wake-up / project_ask job builds ask_block with project web link
            lead_job = {
                "job_id": 3478,
                "job_key": f"lead-{pid}-58",
                "topic_id": lead_topic,
                "chat_id": chat,
                "message_id": f"lead-{pid}-58",
                "created_at": 1796400215.0,
            }
            ask = app_answer_cards.asked(state, lead_job, doing="waiting")
            q_rec = {
                "token": "246e96940a3015f8",
                "topic_id": lead_topic,
                "chat_id": chat,
                "job_id": 3478,
                "blocking": True,
                "status": "pending",
                "at_top": True,
                "mirror_ask": ask,
                "questions": [{"id": "q1", "header": "专项卡实点", "question": "你看到的「打开 Covey」按钮显示完整吗？"}],
            }
            ctx = SimpleNamespace(state_dir=state)
            q_card = question_display.top_card(ctx, q_rec)
            q_web = find_element(q_card, "pj_web")
            self.assertIsNotNone(q_web)
            self.assertEqual((q_web["text"]["content"], q_web["type"]), ("打开 Covey", "text"))
            self.assertEqual(q_web["behaviors"][0]["default_url"],
                             f"https://bytedance.feishuapp.com/app/app_demo/projects/{pid}")

            # 2. Pre-existing pending question record whose saved mirror_ask lacked web_url is enriched on repaint
            legacy_ask = {**ask, "_ask": {k: v for k, v in ask["_ask"].items() if k not in ("project_id", "web_url", "web_label")}}
            legacy_card = question_display.top_card(ctx, {**q_rec, "mirror_ask": legacy_ask})
            legacy_web = find_element(legacy_card, "pj_web")
            self.assertIsNotNone(legacy_web)
            self.assertEqual(legacy_web["behaviors"][0]["default_url"],
                             f"https://bytedance.feishuapp.com/app/app_demo/projects/{pid}")

            # 3. Lead top-level answer card also carries pj_web
            ans_card = review.answer_card("三线改动已上线。", "Covey协作体验改造 · 有结果", head=[ask])
            ans_web = find_element(ans_card, "pj_web")
            self.assertIsNotNone(ans_web)
            self.assertEqual(ans_web["behaviors"][0]["default_url"],
                             f"https://bytedance.feishuapp.com/app/app_demo/projects/{pid}")

            # 4. Guard pause ask_card (still sent in FEISHU_QUIET=1) carries pj_web
            pause_card = pc.ask_card("Covey协作体验改造", "token 用到上限", project_id=pid, lead_topic=lead_topic)
            pause_web = find_element(pause_card, "pj_web")
            self.assertIsNotNone(pause_web)
            self.assertEqual(pause_web["behaviors"][0]["default_url"],
                             f"https://bytedance.feishuapp.com/app/app_demo/projects/{pid}")

            # 5. Bot-menu 看板 project block carries 打开 Covey button & fallback open_url when Feishu project card url is ''
            b_card = board.board_card({
                "waiting": [], "stale": [], "running": [], "done": [],
                "projects": [{"id": pid, "name": "Covey协作体验改造", "goal": "协作体验升级",
                              "waiting": 1, "stopped": 0, "stuck": 0, "running": 1,
                              "url": "", "web": web_sync.project_url(pid)}],
                "stamp": "00:45",
                "web": web_sync.page_url(),
            })
            with self.subTest("T287: all four links stay under the installed app's scope"):
                root = "https://bytedance.feishuapp.com/app/app_demo/"
                links = [node["behaviors"][0]["default_url"] for node in walk_dicts(b_card)
                         if node.get("tag") == "button" and node["text"]["content"] == "打开 Covey"]
                self.assertCountEqual(links, [root, f"{root}projects/{pid}"])
                self.assertEqual(web_sync.topic_url("t1"), f"{root}topics/t1")
                self.assertEqual(web_sync.topic_url("t1", project_id=pid), f"{root}projects/{pid}/graph?sel=t1")


    def test_multi_project_board_links_stay_with_their_projects_and_ids_are_unique(self):
        from covey.cards import board

        projects = [{"id": pid, "name": name, "waiting": 1, "running": 1, "url": "",
                     "web": f"https://example.invalid/projects/{pid}"}
                    for pid, name in (("demo-a", "示例甲"), ("demo-b", "示例乙"), ("demo-c", "示例丙"))]
        card = board.board_card({"waiting": [], "stale": [], "running": [], "done": [],
                                 "projects": projects, "stamp": "12:00"})
        nodes = list(walk_dicts(card))
        ids = [node["element_id"] for node in nodes if node.get("element_id")]
        self.assertEqual(len(ids), len(set(ids)))
        links = [node for node in nodes if node.get("tag") == "button" and
                 node.get("text", {}).get("content") == "打开 Covey"]
        self.assertEqual([node["behaviors"][0]["default_url"] for node in links], [p["web"] for p in projects])
        for project in projects:
            block, = [node for node in nodes if node.get("tag") == "interactive_container" and
                      node.get("behaviors") == [{"type": "open_url", "default_url": project["web"]}]]
            self.assertIn(project["name"], json.dumps(block, ensure_ascii=False))
            block_links = [node for node in walk_dicts(block) if node.get("tag") == "button"]
            self.assertEqual([b["behaviors"][0]["default_url"] for b in block_links], [project["web"]])


class SubmittedProjectQuestionEntryTest(QuestionFixture, unittest.TestCase):
    def test_submitting_and_acknowledging_answer_keeps_the_project_link(self):
        from covey.app import question_display

        url = "https://example.invalid/projects/demo-project"
        self.record["mirror_ask"] = answer_card.ask_block("继续处理示例专项", who="专项负责人",
                                                         project_id="demo-project", web_url=url, web_label="打开网页")
        self.path.write_text(json.dumps(self.record))

        def check_link(record):
            card = question_display.top_card(self.ctx_topic, record)
            self.assertEqual(find_element(card, "pj_web")["text"]["content"], "打开 Covey")
            self.assertEqual(find_element(card, "pj_web")["behaviors"][0]["default_url"], url)
            ids = [node["element_id"] for node in walk_dicts(card) if node.get("element_id")]
            self.assertEqual(len(ids), len(set(ids)))

        check_link(self.record)
        self.app.questions.submit_answer(self.ctx_topic, "oc_chat", self.token, {"answer_0": "全部"}, "demo-submit")
        saved = json.loads(self.path.read_text())
        self.assertEqual((saved["status"], saved["delivery_state"]), ("answered", "awaiting_ack"))
        check_link(saved)
        self.app.interaction.structured_harness_event(self.ctx_topic, self.job, "question_resolved", {"requestId": 17}, self.rpc)
        self.job.card_updates.close()
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["delivery_state"], "delivered")
        check_link(saved)
        self.rpc.answer.assert_called_once()


if __name__ == "__main__":
    unittest.main()
