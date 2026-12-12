"""智能 UI (docs/configuration.md 智能 UI, docs/ui.md 2.6): ``covey ui`` checks a ```ui component tree, core/ui_spec.py
evaluates its expressions identically to web/client/src/cv/uiSpec.ts (shared tests/fixtures/ui/), cards/ui_card.py draws
it as card elements within Feishu's container and ID limits, app/clicks/ui_input.py recomputes and patches the card on a
choice, and web_collect.py sends raw blocks to v67+ pages and degrades older or oversized replies."""
from __future__ import annotations

import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import kept_cards, prompts
from covey.app.butler import relay_send
from covey.app.clicks import ui_input
from covey.app.turns import answer_cards, reply_docs, saved_send
from covey.cards import relay_card, rich_body, ui_card
from covey.cards.review import answer_card
from covey.core import rich_md, ui_command, ui_spec, web_sync
from covey.core.text import local_links

FENCE = "```"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ui"
ELEMENT_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,19}$")
CONTAINERS = {"column_set", "collapsible_panel", "interactive_container"}


def ui_text(spec_obj, before="先看结果。", after="结论如下。"):
    raw = json.dumps(spec_obj, ensure_ascii=False, separators=(",", ":")) if not isinstance(spec_obj, str) else spec_obj
    return f"{before}\n\n{FENCE}ui\n{raw}\n{FENCE}\n\n{after}"


def sample_spec():
    return {
        "title": "Decode batch size 和算术强度",
        "summary": "128 还是访存受限，512 越过拐点",
        "constants": {"N": 4096, "ridge": 295},
        "root": {"type": "stack", "children": [
            {"type": "segmented", "id": "b", "label": "Batch size", "options": [1, 32, 128, 512], "default": 128},
            {"type": "slider", "id": "step_n", "label": "步数", "min": 0, "max": 100, "step": 5, "default": 0.0},
            {"type": "switch", "id": "show", "label": "显示说明", "default": False},
            {"type": "grid", "columns": 2, "children": [
                {"type": "metric", "label": "浮点运算量", "expr": "fixed(2 * b * N * N / 1e9, 3)", "suffix": " GFLOP"},
                {"type": "metric", "label": "瓶颈", "expr": "b < ridge ? '访存受限' : '算力受限'",
                 "tone_expr": "b < ridge ? 'info' : 'warning'"},
            ]},
            {"type": "progress", "label": "进度", "expr": "step_n", "max": 100},
            {"type": "key_value", "items": [{"label": "拐点", "value": 295}, {"label": "比值", "expr": "fixed(b / ridge, 2)"}]},
            {"type": "callout", "text": "当前 b={{ b }}", "visible_if": "show"},
            {"type": "table", "columns": ["项", "值"], "rows": [["行\n1", "{{ b }}|x"]]},
            {"type": "chart", "kind": "bar", "title": "强度", "labels": ["1", "128", "当前"],
             "series": [{"name": "AI", "values": [1, 128, "b"]}]},
            {"type": "chart", "kind": "line", "labels": ["a", "b"], "series": [{"name": "s", "values": [1, "b"]}]},
            {"type": "chart", "kind": "pie", "labels": ["已用", "剩余"], "series": [{"name": "占比", "values": ["step_n", "100 - step_n"]}]},
            {"type": "button", "label": "看文档", "action": "open", "url": "https://example.com/doc"},
        ]},
    }


def walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def max_container_depth(node, depth=0):
    if isinstance(node, dict):
        here = depth + (1 if node.get("tag") in CONTAINERS else 0)
        return max([here, *(max_container_depth(v, here) for v in node.values())])
    if isinstance(node, list):
        return max([depth, *(max_container_depth(v, depth) for v in node)])
    return depth


class SharedFixturesTest(unittest.TestCase):
    """Python ui_spec matches every shared fixture that web/scripts/ui-spec.test.mjs checks."""

    def test_expressions_match_shared_fixture(self):
        data = json.loads((FIXTURES / "expr.json").read_text(encoding="utf-8"))
        for case in data["cases"]:
            with self.subTest(expr=case["expr"]):
                self.assertEqual(ui_spec.show(ui_spec.evaluate(case["expr"], data["names"])), case["shown"])

    def test_specs_match_shared_fixture(self):
        cases = json.loads((FIXTURES / "specs.json").read_text(encoding="utf-8"))
        for case in cases:
            with self.subTest(name=case["name"]):
                if not case["ok"]:
                    with self.assertRaises(ui_spec.SpecError):
                        ui_spec.parse(case["text"])
                    continue
                spec = ui_spec.parse(case["text"])
                self.assertEqual(ui_spec.defaults(spec), case["defaults"])
                for row in case["lines"]:
                    self.assertEqual(ui_spec.metric_lines(spec, row["values"]), row["lines"])

    def test_fill_and_check_expr(self):
        self.assertEqual(ui_spec.fill("a={{ 1 + 1 }}, b={{ nope }}", {}), "a=2, b=—")
        self.assertEqual(ui_spec.check_expr("a + b", {"a", "b"}), "")
        self.assertIn("没有 c", ui_spec.check_expr("a + c", {"a"}))
        self.assertTrue(ui_spec.check_expr("1 +", {"a"}))


class SpecLimitsAndEdgeTest(unittest.TestCase):
    def test_same_value_handles_int_float_and_bool(self):
        self.assertTrue(ui_spec.same_value(0, 0.0))
        self.assertTrue(ui_spec.same_value(1, 1.0))
        self.assertFalse(ui_spec.same_value(1, True))
        self.assertFalse(ui_spec.same_value(0, False))
        self.assertFalse(ui_spec.same_value(1, "1"))

    def test_limits_and_invalid_structures_fail_with_reason(self):
        too_big = json.dumps({"title": "t", "root": {"type": "text", "text": "x" * 30000}})
        with self.assertRaises(ui_spec.SpecError):
            ui_spec.parse(too_big)
        many_nodes = {"title": "t", "root": {"type": "stack", "children": [{"type": "text", "text": "x"}] * 120}}
        with self.assertRaises(ui_spec.SpecError):
            ui_spec.parse(json.dumps(many_nodes))
        many_inputs = {"title": "t", "root": {"type": "stack", "children": [{"type": "switch", "id": f"x{i}"} for i in range(21)]}}
        with self.assertRaises(ui_spec.SpecError):
            ui_spec.parse(json.dumps(many_inputs))
        for bad in (
            '{"title":"t","constants":{"a":Infinity},"root":{"type":"text","text":"x"}}',
            json.dumps({"title": "t", "root": {"type": "segmented", "id": "a", "options": [1, 1.0]}}),
            json.dumps({"title": "t", "root": {"type": "slider", "id": "a", "min": 10, "max": 5, "default": 7}}),
            json.dumps({"title": "t", "root": {"type": "slider", "id": "a", "min": 0, "max": 10, "step": -1}}),
            json.dumps({"title": "t", "root": {"type": "chart", "kind": "bar", "labels": ["a"], "series": [{"name": "s", "values": [True]}]}}),
            json.dumps({"title": "t", "root": {"type": "key_value", "items": [{"label": "k", "value": 1}] * 51}}),
            json.dumps({"title": "t", "root": {"type": "button", "label": "x", "action": "open", "url": "https://a b"}}),
        ):
            with self.subTest(bad=bad[:60]), self.assertRaises(ui_spec.SpecError):
                ui_spec.parse(bad)


class CommandTest(unittest.TestCase):
    def test_guide_check_and_switch(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            self.assertEqual(ui_command.main(["guide"]), 0)
        self.assertIn("covey ui check", out.getvalue())

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "demo.json"
            path.write_text(json.dumps(sample_spec(), ensure_ascii=False), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                self.assertEqual(ui_command.main(["check", str(path)]), 0)
            block = stdout.getvalue()
            self.assertTrue(block.startswith(FENCE + "ui\n"))
            self.assertIn("4.295 GFLOP", stderr.getvalue())
            parsed = [b for b in rich_md.blocks(block) if b.kind == rich_md.UI]
            self.assertEqual(len(parsed), 1)
            self.assertEqual(parsed[0].spec["title"], "Decode batch size 和算术强度")

            bad_out, bad_err = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdin", io.StringIO("{bad")), mock.patch("sys.stdout", bad_out), mock.patch("sys.stderr", bad_err):
                self.assertEqual(ui_command.main(["check", "-"]), 1)
            self.assertIn("不行", bad_err.getvalue())

            missing_err = io.StringIO()
            with mock.patch("sys.stderr", missing_err):
                self.assertEqual(ui_command.main(["check", str(Path(directory) / "missing.json")]), 2)


class RichAndStaticTest(unittest.TestCase):
    def test_static_render_degrades_ui_and_preserves_fence_for_local_links(self):
        text = ui_text(sample_spec())
        self.assertTrue(rich_md.rich(text))
        self.assertTrue(rich_md.has_ui(text))
        self.assertIn("4.295 GFLOP", rich_md.card_markdown(text))
        self.assertNotIn(FENCE + "ui", rich_md.card_markdown(text))
        self.assertIn("Decode batch size 和算术强度（交互界面）", rich_md.plain(text))
        self.assertNotIn(FENCE + "ui", rich_md.ui_summaries(text))
        self.assertIn("4.295 GFLOP", rich_md.ui_summaries(text))
        self.assertNotIn(FENCE + "ui", reply_docs.brief(text))

        # A ui block inside <details> renders statically on a card (no interactive bridge_ui buttons).
        nested = f"<details>\n<summary>展开</summary>\n\n{text}\n\n</details>"
        self.assertTrue(rich_md.has_ui(nested))
        self.assertFalse(ui_card.has_ui(rich_body.elements(nested, "ans")))
        self.assertNotIn(FENCE + "ui", rich_md.ui_summaries(nested))

        # local_links leaves fenced ui JSON untouched.
        with_link = text + "\n[file](/tmp/a.py)"
        cleaned = local_links(with_link)
        self.assertTrue(rich_md.has_ui(cleaned))
        self.assertIn("`a.py`", cleaned)

        # Bad ui block stays plain code.
        bad = f"{FENCE}ui\n{{nope}}\n{FENCE}"
        self.assertFalse(rich_md.has_ui(bad))
        self.assertFalse(rich_md.rich(bad))


class CardRenderTest(unittest.TestCase):
    def test_full_spec_card_elements_ids_and_controls(self):
        spec = ui_spec.parse(json.dumps(sample_spec(), ensure_ascii=False))
        drawn = ui_card.elements(spec, {}, ui_card.block_id("answer_0", 0), version=0)
        self.assertTrue(ui_card.has_ui(drawn))
        self.assertEqual(len(drawn), len({e["element_id"] for e in drawn}))
        for node in walk(drawn):
            if "element_id" in node:
                self.assertRegex(node["element_id"], ELEMENT_ID)
        # Slider has 21 steps -> capped at 20 -> drawn as a fold with tap rows, float default 0.0 highlighted.
        folds = [n for n in walk(drawn) if n.get("tag") == "collapsible_panel"]
        self.assertEqual(len(folds), 1)
        self.assertIn("✓ **<font color='blue'>0</font>**", json.dumps(folds[0], ensure_ascii=False))
        # Segmented has 4 options -> button row with 1 primary (128).
        seg_buttons = [n for n in walk(drawn) if n.get("tag") == "button"
                       and any((b.get("value") or {}).get("input") == "b" for b in n.get("behaviors") or ())]
        self.assertEqual([b["type"] for b in seg_buttons], ["text", "text", "primary", "text"])
        # Table newline sanitized; charts present.
        charts = [n for n in walk(drawn) if n.get("tag") == "chart"]
        self.assertEqual(len(charts), 3)
        table_md = next(e["content"] for e in drawn if e.get("tag") == "markdown" and "| 项 | 值 |" in e.get("content", ""))
        self.assertIn("| 行 1 | 128\\|x |", table_md)
        # Empty chart falls back to grey text instead of empty VChart data.
        empty_chart = ui_spec.parse(json.dumps({
            "title": "空图", "root": {"type": "chart", "kind": "bar", "labels": ["a"], "series": [{"name": "s", "values": ["1/0"]}]}}))
        empty_drawn = ui_card.elements(empty_chart, {}, "rich_u0")
        self.assertFalse(any(n.get("tag") == "chart" for n in walk(empty_drawn)))
        self.assertIn("无有效图表数据", json.dumps(empty_drawn, ensure_ascii=False))

    def test_deeply_nested_containers_flatten_under_feishu_limit(self):
        inner = {"type": "stack", "children": [
            {"type": "slider", "id": "s", "label": "滑块", "min": 0, "max": 100, "step": 5, "default": 50},
            {"type": "callout", "text": "深层提示"},
            {"type": "metric", "label": "值", "expr": "s"},
        ]}
        for i in range(5):
            inner = {"type": "card" if i % 2 == 0 else "grid", **({"title": f"层{i}"} if i % 2 == 0 else {"columns": 2}),
                     "children": [inner]}
        spec = ui_spec.parse(json.dumps({"title": "深层嵌套", "root": inner}, ensure_ascii=False))
        drawn = ui_card.elements(spec, {}, "rich_u0")
        self.assertLessEqual(max_container_depth(drawn), 5)

    def test_answer_card_relay_card_and_linked_skip_ui(self):
        text = ui_text(sample_spec(), before="见 T12 详情。")
        built = answer_card(text, "摘要")
        self.assertTrue(built["config"]["update_multi"])
        self.assertTrue(rich_body.has_inputs(built))

        # Relay card with large ui JSON pushing raw body past CARD_TEXT_BYTES does not prematurely paginate.
        big_spec = {"title": "大界面", "root": {"type": "stack", "children": [
            {"type": "table", "columns": ["A", "B"], "rows": [[f"r{i}", "x" * 120] for i in range(180)]},
        ]}}
        big_text = ui_text(big_spec, before="结论在这里。" + "说明" * 200)
        self.assertGreater(len(big_text.encode("utf-8")), relay_card.CARD_TEXT_BYTES)
        rcard, _ = relay_card.relay_card("T1", relay_card.DONE, text=big_text)
        self.assertIsNotNone(rcard)  # Degraded to card_markdown and fit on one card instead of returning None.

        # linked() skips ui elements so clicking later never diverges from initial relay card.
        ui_with_t = ui_text({"title": "看 T12", "root": {"type": "text", "text": "T12 在块里"}}, before="正文提 T12。")
        relay_built, _ = relay_card.relay_card("T1", relay_card.DONE, text=ui_with_t)
        with mock.patch("covey.app.topic_links.linkify", side_effect=lambda words, *a, **kw: words.replace("T12", "[T12](u)")):
            linked_card, _ = relay_send.linked(Path("/nowhere"), "oc_1", relay_built, ui_with_t)
        body_elements = linked_card["body"]["elements"]
        prose = [e["content"] for e in body_elements if e.get("tag") == "markdown" and not ui_card.is_element(e.get("element_id"))]
        ui_els = [e["content"] for e in body_elements if e.get("tag") == "markdown" and ui_card.is_element(e.get("element_id"))]
        self.assertTrue(any("[T12](u)" in p for p in prose))
        self.assertTrue(any("T12 在块里" in u and "[T12](u)" not in u for u in ui_els))


class UiInputClickTest(unittest.TestCase):
    def test_click_recomputes_patches_and_keeps_answer_card_memory(self):
        text = ui_text(sample_spec())
        card = answer_card(text, "摘要")
        btn = next(n for n in walk(card) if n.get("tag") == "button"
                   and any((b.get("value") or {}).get("input") == "b" and (b.get("value") or {}).get("value") == 512
                           for b in n.get("behaviors") or ()))
        raw = btn["behaviors"][0]["value"]

        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            ctx = SimpleNamespace(state_dir=state, profile="p", reply_to_message_id="om_ask")
            job = SimpleNamespace(message_id="om_ask", job_id=5, chat_id="oc_1")
            outgoing = saved_send.Outgoing("k", False, False, card, None, False, None)
            saved_send.send_saved(ctx, job, text, outgoing, send=lambda w, c, t, k, card=None, on_card=None: (on_card("om_ans"), True)[1],
                                  artifacts=None, log=lambda *_: None)
            key = saved_send.job_key("om_ask", 5)
            messenger = mock.Mock()
            messenger.patch_card.return_value = True
            line = {"tag": "markdown", "element_id": answer_cards.MEMORY_ID, "content": "记下了这条"}
            self.assertEqual(answer_cards.put_memory(state, "p", messenger, key, line, print, "om_ans"), 1)

            feature = ui_input.UiInput(SimpleNamespace(log=lambda *_: None), messenger)
            self.assertIsNone(feature.claim(ctx, {}, {"kind": "other"}, True))
            self.assertEqual(feature.claim(ctx, {"message_id": "om_ans"}, raw, False), "owner_only")
            self.assertEqual(feature.claim(ctx, {}, raw, True), "ui_stale")
            with mock.patch("covey.app.clicks.ui_input.after_ack", lambda call: call()):
                self.assertEqual(feature.claim(ctx, {"message_id": "om_ans"}, raw, True), "ui_input")
            patched = messenger.patch_card.call_args.args[2]
            dumped = json.dumps(patched, ensure_ascii=False)
            self.assertIn("算力受限", dumped)
            self.assertIn("17.180", dumped)
            self.assertIn("记下了这条", dumped)  # Preserved memory line.
            # Version bumped from 0 to 1 so folds close after redraw.
            self.assertTrue(any(str(e.get("element_id") or "").startswith(f"{raw['ui']}_1_") for e in patched["body"]["elements"]))

            # Invalid value type (bool True for numeric option 1) is ignored.
            messenger.patch_card.reset_mock()
            feature.change(ctx, "om_ans", {**raw, "value": True})
            messenger.patch_card.assert_not_called()

            # Float equivalent 45.0 matches slider step 45 (and 50.0, not among the 20 sampled steps, is ignored).
            feature.change(ctx, "om_ans", {**raw, "input": "step_n", "value": 50.0})
            messenger.patch_card.assert_not_called()
            feature.change(ctx, "om_ans", {**raw, "input": "step_n", "value": 45.0})
            messenger.patch_card.assert_called_once()
            self.assertIn("45%", json.dumps(messenger.patch_card.call_args.args[2], ensure_ascii=False))

            # Second put_memory keeps the updated ui state.
            self.assertEqual(answer_cards.put_memory(state, "p", messenger, key, line, print, "om_ans"), 1)
            self.assertIn("算力受限", json.dumps(messenger.patch_card.call_args.args[2], ensure_ascii=False))

    def test_kept_cards_remember_stores_ui_specs_only_when_interactive(self):
        text = ui_text(sample_spec())
        card = answer_card(text, "摘要")
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            kept_cards.remember(state, "om_ui", card, "job-1", text)
            saved = json.loads(kept_cards.path_of(state, "om_ui").read_text(encoding="utf-8"))
            self.assertEqual(len(saved["ui"]), 1)
            kept_cards.remember(state, "om_plain", answer_card("纯文字", "摘要"), "job-2", "纯文字")
            self.assertFalse(kept_cards.path_of(state, "om_plain").exists())


class WebContractTest(unittest.TestCase):
    def words(self, text, page_ui):
        from covey.app.web.web_collect import Collector

        me = SimpleNamespace(shared=SimpleNamespace(page_ui=page_ui))
        return Collector.ui_words(me, text)

    def test_v67_keeps_ui_older_degrades_and_oversized_degrades_before_clip(self):
        text = ui_text(sample_spec())
        self.assertEqual(self.words(text, True), text)
        old = self.words(text, False)
        self.assertNotIn(FENCE + "ui", old)
        self.assertIn("4.295 GFLOP", old)
        self.assertIn("交互界面，在飞书里能调", old)
        # Body over BODY_BYTES degrades ui block so web_sync.clip never slices a fence in half.
        huge = text + "\n" + ("字" * 30000)
        self.assertGreater(len(huge.encode("utf-8")), web_sync.BODY_BYTES)
        degraded = self.words(huge, True)
        self.assertNotIn(FENCE + "ui", degraded)
        self.assertIn("4.295 GFLOP", degraded)
        self.assertNotIn("在飞书里能调", degraded)

    def test_heard_answer_updates_page_ui_at_once(self):
        from covey.app.web.web_sync import WebSync

        sync = WebSync.__new__(WebSync)
        sync.contract_lock = __import__("threading").Lock()
        sync.page_contract = None
        sync.shared = SimpleNamespace(page_figures=False, page_ui=False, page_canvas=False, page_canvas_native=False)
        sync.runtime = SimpleNamespace(log=lambda *_: None)
        sync.heard_answer({"contract": 66})
        self.assertEqual((sync.shared.page_figures, sync.shared.page_ui), (True, False))
        sync.heard_answer({"contract": 67})
        self.assertEqual((sync.shared.page_figures, sync.shared.page_ui), (True, True))


class PromptTest(unittest.TestCase):
    def test_ui_rule_is_removed_from_default_prompts(self):
        self.assertNotIn("covey ui guide", prompts.constraints("Claude Code"))
        self.assertNotIn("covey ui guide", prompts.constraints("Claude Code", butler=True))
        self.assertFalse(hasattr(prompts, "UI_RULE"))
        self.assertFalse(hasattr(ui_command, "enabled"))


if __name__ == "__main__":
    unittest.main()
