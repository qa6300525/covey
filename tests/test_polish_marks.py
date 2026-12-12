"""One look across the cards (docs/ui.md 1 第 5 条, 反例清单第 2 条): no frame inside a frame, one body padding at the
sides, and a state said by its word or its coloured dot, never by a coloured emoji."""
from __future__ import annotations

import ast
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import REPO  # noqa: E402

from covey.cards import (answer_card, app_setup, dispatch_card, elements, held_note, node_cards,
                         owner_send, project_card, project_slash, proxy_panel, question_cards, steer_form,
                         steer_receipts, ui)  # noqa: E402

# The status & decorative marks card templates and user-facing emitters must not draw as colour emoji;
# a model's answer keeps its own.
STATUS_EMOJI = "✅⏳📌🟠🔴🟢⚪📁📂📦❌📡⏹💤▶🏁🔗⚠📝📄✉🤝⚙📋🔍💬🔀📥🔁⏸⏭⏰⚡🔄❗❓🚫🔔🛑"
# Symbol-scoped protocol-decoding allowlist (NO whole-file skips):
# - node_cards.py keeps leading 🟢🟠🔴⚪ markers in MACHINE_DOTS / machine_lines for app/web/web_panels.py
#   and strips legacy " ⚠" in dotted(); any emoji elsewhere in node_cards.py fails.
# - ui.py keeps legacy warning prefixes strictly in PROBLEM_PREFIX for strip_problem_mark(); any emoji elsewhere fails.
PROTOCOL_SCOPES = {
    ("node_cards.py", "MACHINE_DOTS"): frozenset({"🟢", "🟠", "🔴", "⚪"}),
    ("node_cards.py", "machine_lines"): frozenset({"🟢", "🟠", "🔴", "⚪"}),
    ("node_cards.py", "dotted"): frozenset({" \u26a0"}),
    ("ui.py", "PROBLEM_PREFIX"): frozenset({"\u26a0\ufe0f", "\u26a0"}),
}
APP_SCANNED = (
    REPO / "covey" / "app" / "form_cards.py",
    REPO / "covey" / "app" / "launch" / "directory_picker.py",
    REPO / "covey" / "app" / "launch" / "harness_switch.py",
    REPO / "covey" / "app" / "launch" / "launch.py",
    REPO / "covey" / "app" / "launch" / "launch_submit.py",
    REPO / "covey" / "app" / "menu_panel.py",
    REPO / "covey" / "app" / "project" / "project_talk.py",
    REPO / "covey" / "app" / "project" / "project_slash.py",
    REPO / "covey" / "app" / "proxy" / "proxy_resend.py",
    REPO / "covey" / "app" / "questions" / "question_display.py",
    REPO / "covey" / "app" / "steer" / "steer_forms.py",
    REPO / "covey" / "app" / "steer" / "steering.py",
    REPO / "covey" / "app" / "turns" / "record_cards.py",
    REPO / "covey" / "app" / "turns" / "reply_docs.py",
    REPO / "covey" / "app" / "turns" / "turn_settle.py",
    REPO / "covey" / "app" / "web" / "web_switch.py",
    REPO / "covey" / "feishu" / "messenger.py",
)


def non_docstring_strings(path: Path):
    """Yield (lineno, scope, value) for every non-docstring string literal in ``path``."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    doc_ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                doc_ids.add(id(first.value))

    def walk(node, scope: str):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = node.name
        elif not scope and isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            scope = node.targets[0].id
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
            yield node.lineno, scope, node.value
            return
        for child in ast.iter_child_nodes(node):
            yield from walk(child, scope)

    yield from walk(tree, "")


def framed(element):
    return element.get("tag") == "collapsible_panel" and bool(element.get("border"))


class NoFrameInFrameTest(unittest.TestCase):
    def test_the_answer_cards_parts_have_no_frame_inside_the_details_fold(self):
        files = elements.markdown_panel(answer_card.ARTIFACTS_ID, "产物 2 个 · a.md 等", "- a\n- b", quiet=True)
        change = {"commit": "a6bc148d38ce8c230e96e", "deployed": "第 322 代", "verified": "全量测试通过"}
        parts = answer_card.tail(files, change=change)
        outer = next(part for part in parts if part.get("element_id") == answer_card.DETAILS_ID)
        self.assertTrue(framed(outer))
        inner = outer["elements"]
        self.assertEqual({part.get("element_id") for part in inner}, {answer_card.ARTIFACTS_ID, answer_card.CHANGE_ID})
        self.assertFalse([part for part in inner if framed(part)])
        self.assertTrue(all(part.get("padding") for part in inner))  # The indent stays.

    def test_a_fold_alone_keeps_its_frame(self):
        files = elements.markdown_panel(answer_card.ARTIFACTS_ID, "产物 1 个", "- a", quiet=True)
        self.assertTrue(framed(answer_card.tail(files)[0]))

    def test_unframed_copies_and_reaches_nested_folds(self):
        inner = elements.collapsible("b", "b", [elements.md("x")])
        outer = [elements.collapsible("a", "a", [inner])]
        shown = elements.unframed(outer)
        self.assertFalse(framed(shown[0]) or framed(shown[0]["elements"][0]))
        self.assertTrue(framed(outer[0]) and framed(inner))  # The input is not changed.

    def test_a_sub_task_panel_in_the_trace_has_no_frame(self):
        source = (REPO / "covey" / "cards" / "trace_view.py").read_text(encoding="utf-8")
        self.assertRegex(source, r'markdown_panel\("sub_".*border=False\)')


class BodyPaddingTest(unittest.TestCase):
    def test_a_panel_and_its_title_bar_have_the_same_sides(self):
        head = elements.panel_header("usage", "用量")
        built = elements.styled_panel(head, [elements.md("x")], "用量")
        self.assertEqual(built["header"]["padding"], "10px 12px 0px 12px")
        self.assertEqual(built["body"]["padding"], "6px 12px 12px 12px")

    def test_no_card_pads_its_sides_by_14px(self):
        found = []
        for path in sorted((REPO / "covey" / "cards").glob("*.py")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"padding\W+\d+px \d+px \d+px \d+px", line) and re.search(r"\d+px 14px", line):
                    found.append(f"{path.name}:{number}")
        self.assertEqual(found, [])

    def test_headerless_form_and_small_cards_set_explicit_padding(self):
        qrec = {"token": "t" * 16, "status": "pending", "topic_id": "a" * 64, "chat_id": "oc_c", "job_id": 1,
                "blocking": True, "questions": [{"id": "q1", "question": "继续吗？"}]}
        nrec = {"token": "n" * 16, "topic_id": "a" * 64, "status": "held", "text": "补充"}
        srec = {"token": "s" * 16, "topic_id": "a" * 64, "job_id": 1, "status": "sent", "text": "补充"}
        cards = {
            "steer_form": steer_form.steer_form(1, "T1", {"kind": "x"}),
            "project_talk_form": steer_form.project_talk_form("专项", {"kind": "x"}),
            "project_talk_sent": steer_form.project_talk_sent("专项", "你好"),
            "closed_card": steer_form.closed_card("已关闭", "已关闭"),
            "question_card": question_cards.question_card(qrec),
            "answer_notice_card": question_cards.answer_notice_card("已提交"),
            "question_feedback_card": question_cards.question_feedback_card(qrec),
            "note_card": held_note.note_card(nrec),
            "feedback_chooser": held_note.feedback_chooser("a" * 64, "t", [qrec]),
            "receipt_card": steer_receipts.receipt_card(srec),
            "disambig_card": project_slash.disambig_card("q", [{"id": "p1", "name": "A", "state": "进行中"}]),
            "not_found_card": project_slash.not_found_card("q", []),
            "opened_pick_card": project_slash.opened_pick_card("A"),
        }
        for name, built in cards.items():
            with self.subTest(name=name):
                self.assertEqual(built["body"].get("padding"), "12px")

    def test_sensitive_cards_disable_forwarding(self):
        settings = {"enabled": True, "group_chat_id": "oc_g", "user_profile": "me"}
        project_rows = [{"id": "p1", "name": "专项A", "state": "进行中"}]
        sensitive = {
            "owner_send_top": owner_send.top_card("T1", "张三", "https://example.invalid/t"),
            "proxy_panel": proxy_panel.proxy_panel_card("t" * 24, {"revision": 1}, settings=settings, contacts=[],
                                                        batches=[], choices={}, current=None),
            "proxy_web": proxy_panel.proxy_panel_card("t" * 24, {"revision": 1}, settings=settings, contacts=[],
                                                      batches=[], choices={}, current=None, web="https://example.invalid/p"),
            "proxy_folded": proxy_panel.folded_card(),
            "proxy_expired": proxy_panel.expired_card(),
            "project_slash_picker": project_slash.picker_card(project_rows),
            "project_slash_picker_empty": project_slash.picker_card([]),
            "project_slash_folded_picker": project_slash.folded_picker_card(),
            "project_slash_disambig": project_slash.disambig_card("q", project_rows),
            "project_slash_not_found": project_slash.not_found_card("q", project_rows),
            "project_slash_not_found_empty": project_slash.not_found_card("q", []),
            "project_slash_opened_pick": project_slash.opened_pick_card("专项A"),
        }
        for name, built in sensitive.items():
            with self.subTest(name=name):
                self.assertIs(built.get("config", {}).get("enable_forward"), False)


class StatusMarksTest(unittest.TestCase):
    def test_no_card_template_or_audited_app_emitter_draws_a_status_emoji(self):
        found = []
        targets = [*sorted((REPO / "covey" / "cards").glob("*.py")), *APP_SCANNED]
        for path in targets:
            for number, scope, text in non_docstring_strings(path):
                allowed = PROTOCOL_SCOPES.get((path.name, scope), frozenset())
                stripped = text
                for token in allowed:
                    stripped = stripped.replace(token, "")
                hits = [mark for mark in STATUS_EMOJI if mark in stripped]
                if hits:
                    found.append(f"{path.relative_to(REPO)}:{number} [{scope or '<module>'}] ({''.join(hits)})")
        self.assertEqual(found, [])

    def test_proxy_panel_unsaved_fallback_strips_warning_emoji(self):
        from types import SimpleNamespace
        from covey.app.menu_panel import MenuPanel
        from covey.app.proxy.proxy_panel import ProxyPanel
        from covey.feishu.messenger import Voice

        sent = []
        panel = ProxyPanel(SimpleNamespace())
        panel.menu = SimpleNamespace(unsaved=lambda ctx, record, text, key, **kw: sent.append(text))
        panel.unsaved(None, {"card_id": "c1", "message_id": "om_1"}, {"revision": 2}, "⚠️ 操作未完成：超时")
        self.assertEqual(len(sent), 1)
        self.assertIn("操作未完成：超时", sent[0])
        self.assertNotIn("⚠", sent[0])

        generic_sent = []
        via = SimpleNamespace(
            voice=Voice("t", "COVEY_TEST"),
            messenger=SimpleNamespace(send_message=lambda p, chat, text, key, **kw: generic_sent.append(text)),
        )
        MenuPanel(via, "usage-card", "usage-cards", "usage-card").unsaved(
            SimpleNamespace(profile="p"), {"chat_id": "oc_1"}, "⚠️ 用量卡未能刷新", "ev1")
        self.assertEqual(generic_sent, ["用量卡未能刷新"])

    def test_receipt_and_problem_line_strip_warning_emoji_and_use_red_dot(self):
        for built in (ui.receipt("⚠️ 没有保存"), ui.problem_line("⚠️ 没有保存"), ui.problem_line("没有保存")):
            self.assertNotIn("⚠", built["content"])
            self.assertIn("color='red'", built["content"])
            self.assertIn("没有保存", built["content"])
            self.assertNotIn("text_size", built)

    def test_node_cards_alert_and_machine_lines_have_no_warning_emoji(self):
        alert = node_cards.alert_text({"rule": "mem", "pct": 95, "at": 100}, "gpu1", [])
        self.assertNotIn("⚠", alert)
        line, _ = node_cards.machine_lines("gpu1", {}, {"cpu": {"pct": 12}, "mem": {"pct": 90},
                                                        "disk": [{"path": "/", "pct": 87}]}, online=True, now=100)
        self.assertNotIn("⚠", line)
        self.assertIn("（偏满）", line)
        self.assertNotIn("⚠", node_cards.dotted("🟠 gpu1 · 盘 87% ⚠"))

    def test_a_settled_line_leads_with_its_state_word(self):
        done = dispatch_card.settled_card(dispatch_card.DONE, "请求", url="https://example.invalid/x")
        stopped = dispatch_card.settled_card(dispatch_card.STOPPED, "请求")
        failed = dispatch_card.settled_card(dispatch_card.FAILED, "请求", reason="后端退出")
        text = json.dumps([done, stopped, failed], ensure_ascii=False)
        self.assertIn("做完 · 结论在下方", text)
        self.assertIn("**已停止**", text)
        self.assertIn("**停住了 · 后端退出**", text)
        self.assertFalse([mark for mark in STATUS_EMOJI + "⚠" if mark in text])
        self.assertEqual(project_card.settled_card("专项")["config"]["summary"]["content"].split(" · ")[0], "做完")

    def test_the_setup_steps_are_coloured_dots(self):
        lines = app_setup.step_lines({"login": "done", "read": "doing", "manifest": "failed", "menu": "skipped"}).split("\n")
        self.assertIn("color='green'", lines[0])
        self.assertIn("color='blue'", lines[1])
        self.assertIn("color='red'", lines[2])
        self.assertTrue(lines[3].endswith("（跳过）"))
        self.assertFalse([mark for line in lines for mark in "✅⏳❌▫️➖" if mark in line])

    def test_a_machine_line_becomes_the_dot_of_its_state(self):
        for mark, color in (("🟢", "green"), ("🟠", "orange"), ("🔴", "red"), ("⚪", "grey")):
            shown = node_cards.dotted(f"{mark} gpu1 · CPU 12%")
            self.assertIn(f"color='{color}'", shown)
            self.assertTrue(shown.endswith(" gpu1 · CPU 12%"))
        self.assertEqual(node_cards.dotted("gpu1 · 没有标记"), "gpu1 · 没有标记")

    def test_the_stream_status_has_no_emoji_and_the_slim_start_still_reads_it(self):
        from covey.cards.review import render_stream_status
        from covey.cards.task_status import slim_start
        text = render_stream_status(None, "已入队", ["a"])
        self.assertFalse([mark for mark in STATUS_EMOJI if mark in text])
        self.assertEqual(slim_start(text), ("已入队\na", ""))


if __name__ == "__main__":
    unittest.main()
