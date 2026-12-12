"""图解 (docs/configuration.md 图解): ``covey figure`` (core/figure.py, core/figure_shot.py) makes the pictures, the
pictures of a reply's figure go up before its card (feishu/outgoing_images.py figure_images), the card draws the picture
with a button for each state (cards/rich_body.py) and a click shows that state's picture (app/clicks/figure_flip.py)
on the card kept by its message (app/kept_cards.py); COVEY_FIGURES only tells the model (app/prompts.py)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import kept_cards, prompts
from covey.app.clicks import figure_flip
from covey.app.turns import answer_cards
from covey.cards import rich_body
from covey.cards.review import answer_card
from covey.core import browser_env, figure, rich_md
from covey.feishu import outgoing_images

FENCE = "```"
SHOT_PYTHON = browser_env.playwright_python()
BROWSERS = browser_env.browsers_dir().is_dir()  # Chromium where Playwright looks for it.


def figure_text(*rows, caption="batch size 和算术强度"):
    return "讲一句。\n\n" + "\n".join([FENCE + "figure", caption, *rows, FENCE]) + "\n\n后面一句。"


def drawn(*paths):
    """Mark ``paths`` as ``covey figure`` drew them (core/figure.py made)."""
    for path in paths:
        figure.mark_of(path).write_text(figure.digest(path))


def walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


class RenderArgsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        self.fragment = self.dir / "batch.html"
        self.fragment.write_text('<div class="fig">x</div>', encoding="utf-8")

    def test_states_are_the_values_each_its_png_beside_the_fragment(self):
        states, pick = figure.states_of(self.fragment, "b=1,32,128", "32")
        self.assertEqual([s.label for s in states], ["1", "32", "128"])
        self.assertEqual([s.png.name for s in states], ["batch-1.png", "batch-2.png", "batch-3.png"])
        self.assertEqual(pick, 1)
        one, pick = figure.states_of(self.fragment)
        self.assertEqual((one[0].label, one[0].png.name, pick), ("", "batch.png", 0))

    def test_bad_states_are_refused_with_what_to_write(self):
        for vary, default in (("b=1", ""), ("b=" + ",".join(map(str, range(7))), ""), ("b=1,1", ""), ("1b=1,2", ""),
                              ("b=1,", ""), ("b=1,2", "3"), ("b=一二三四五六七八九,2", ""), ("b=a|b,c", "")):
            with self.subTest(vary=vary), self.assertRaises(figure.FigureError) as caught:
                figure.states_of(self.fragment, vary, default)
            self.assertEqual(caught.exception.code, 2)
        with self.assertRaises(figure.FigureError):
            figure.states_of(self.fragment, "", "1")  # --default without --vary.

    def test_the_block_is_the_one_rich_md_reads(self):
        states, pick = figure.states_of(self.fragment, "b=1,128", "128")
        text = figure.block("说明 | 带竖线", states, pick)
        found = [b for b in rich_md.blocks(text) if b.kind == rich_md.FIGURE][0]
        self.assertEqual(found.caption, "说明 | 带竖线")
        self.assertEqual(found.states, (("1", str(states[0].png)), ("128", str(states[1].png))))
        self.assertEqual(found.pick, 1)
        single, _ = figure.states_of(self.fragment)
        self.assertEqual(rich_md.blocks(figure.block("一张", single, 0))[0].states, (("", str(single[0].png)),))

    def test_what_stops_a_render_says_so_before_any_browser(self):
        whole = self.dir / "page.html"
        whole.write_text("<html><body>x</body></html>", encoding="utf-8")
        cases = [(whole, "说明", {}, "片段只写"), (self.fragment, " ", {}, "--caption"),
                 (self.fragment, "说明", {"python": None}, "Playwright"),
                 (self.fragment, "说明", {"python": "/bin/true", "chinese": False}, "中文字体")]
        for path, caption, env, words in cases:
            with self.subTest(words=words), \
                    mock.patch.object(browser_env, "playwright_python", return_value=env.get("python", "/bin/true")), \
                    mock.patch.object(figure, "system_has_chinese", return_value=env.get("chinese", True)), \
                    mock.patch.object(figure, "shoot") as shoot, self.assertRaises(figure.FigureError) as caught:
                figure.render(path, caption, data_root=self.dir)
            self.assertIn(words, str(caught.exception))
            self.assertEqual(caught.exception.code, 2)
            shoot.assert_not_called()

    def test_each_state_is_a_page_with_its_value_and_a_shot_error_fails_the_render(self):
        pages = []

        def shoot(found, conf, python, timeout):
            pages.extend(found)
            for page in found:
                Path(page["png"]).write_bytes(b"\x89PNG")
            return [{"png": page["png"], "ok": True, "warnings": ["1 处文字小于 11px"] if n == 0 else []}
                    for n, page in enumerate(found)]

        (self.dir / "fonts").mkdir()
        (self.dir / "fonts" / "Sans.ttf").write_bytes(b"font")
        with mock.patch.object(browser_env, "playwright_python", return_value="/bin/true"), \
                mock.patch.object(figure, "shoot", side_effect=shoot) as called:
            shown, warnings = figure.render(self.fragment, "说明", "b=1,2", "2", data_root=self.dir)
        self.assertIn('window.FIG = {"b": "1", "theme": "light"}', pages[0]["html"])
        self.assertIn('window.FIG = {"b": "2", "theme": "light"}', pages[1]["html"])
        self.assertIn("--hl:", pages[0]["html"])  # The stylesheet first.
        conf = called.call_args.args[1]
        self.assertIn(str(self.dir / "fonts"), conf.read_text())  # The data root's fonts through fontconfig.
        self.assertEqual(warnings, ["1：1 处文字小于 11px"])
        self.assertTrue(shown.startswith(FENCE + "figure\n说明\n1 | "))
        self.assertIn(" | 默认", shown.splitlines()[3])
        self.assertTrue(figure.made(self.dir / "batch-1.png"))
        with mock.patch.object(browser_env, "playwright_python", return_value="/bin/true"), \
                mock.patch.object(figure, "shoot", return_value=[{"png": "x", "ok": False, "error": "图里的脚本报错：boom"}]), \
                self.assertRaises(figure.FigureError) as caught:
            figure.render(self.fragment, "说明", data_root=self.dir)
        self.assertEqual((caught.exception.code, str(caught.exception)), (1, "图里的脚本报错：boom"))

    def test_guide_and_help_run_from_the_entry(self):
        with mock.patch("sys.stdout") as out:
            self.assertEqual(figure.main(["guide"]), 0)
        self.assertIn("covey figure render", "".join(call.args[0] for call in out.write.call_args_list))


@unittest.skipUnless(SHOT_PYTHON and BROWSERS and Path("/etc/fonts/fonts.conf").exists(), "no Playwright with its browser here")
class ShotTest(unittest.TestCase):
    """The real browser: a figure draws, reads no file and reaches no network, and a page that never loads is stopped."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def shoot(self, body, **kw):
        path = self.dir / "probe.html"
        path.write_text(body, encoding="utf-8")
        with mock.patch.object(figure, "system_has_chinese", return_value=True), \
                mock.patch.dict(os.environ, {"FONTCONFIG_FILE": "/etc/fonts/fonts.conf"}):
            return figure.render(path, "探测", data_root=self.dir, **kw)

    # What the probe reaches shows as tiny words, which the render warns about: no warning, nothing reached.
    PROBE = ('<div class="fig"><div id="o">start</div><img id="im" src="{img}"></div><script>'
             "const leak = () => {{ const x = document.createElement('span'); x.style.fontSize = '5px'; x.textContent = 'leak';"
             " document.getElementById('o').append(x); }};"
             "fetch('{url}').then(leak, () => {{}}); new WebSocket('wss://example.com/').onopen = leak;"
             "document.getElementById('im').onload = leak;</script>")

    def test_a_figure_is_drawn_without_files_or_network(self):
        shown, warnings = self.shoot(self.PROBE.format(img="file:///etc/hostname", url="https://example.com/"))
        png = self.dir / "probe.png"
        self.assertTrue(png.read_bytes().startswith(b"\x89PNG"))
        self.assertTrue(figure.made(png))  # Marked as drawn: the one picture a figure uploads.
        self.assertIn(str(png), shown)
        self.assertEqual(warnings, [])
        for img, url in (("file:///etc/hostname", "file:///etc/hostname"), ("https://example.com/x.png", "data:,x")):
            with self.subTest(url=url):
                _, warnings = self.shoot(self.PROBE.format(img=img, url=url))
                self.assertEqual(warnings, [] if url.startswith("file") else ["probe.png：1 处文字小于 11px（手机上看不清）"])  # data: is the control.

    def test_a_script_that_never_ends_is_stopped(self):
        with mock.patch.object(figure, "PAGE_MS", 2000), self.assertRaises(figure.FigureError) as caught:
            self.shoot('<div class="fig">x</div><script>while (true) {}</script>')
        self.assertIn("出图失败", str(caught.exception))

    def test_a_script_error_fails_the_render(self):
        with self.assertRaises(figure.FigureError) as caught:
            self.shoot('<div class="fig">x</div><script>nope();</script>')
        self.assertIn("脚本报错", str(caught.exception))

    def test_native_specs_render_clean_320px_pngs_with_zero_warnings(self):
        specs = {
            "flow": {
                "kind": "flow",
                "caption": "发布流程与旧单对照",
                "views": [
                    {
                        "label": "整体流程",
                        "stages": [
                            {"title": "1. 输入", "nodes": [{"id": "n1", "title": "收集任务", "tone": "blue", "tag": "入口"}]},
                            {"title": "2. 校验", "nodes": [{"id": "n2", "title": "合并检查", "tone": "red", "sub": "旧单曾跳过"}]},
                        ],
                    },
                    {
                        "label": "旧单对比",
                        "stages": [
                            {"title": "旧路", "nodes": [{"id": "n3", "title": "直接入库", "tone": "warn"}]},
                        ],
                    },
                ],
            },
            "chart": {
                "kind": "chart",
                "caption": "24 小时并发峰值与供给",
                "y_unit": "槽",
                "x": ["00:00", "08:00", "14:00", "20:00"],
                "kpis": [{"label": "底盘", "value": "2,800", "unit": "槽", "tone": "blue"}],
                "series": [
                    {"name": "常驻", "type": "bar", "stack": "cap", "tone": "blue", "data": [1600, 1600, 1600, 1600]},
                    {"name": "Spot", "type": "bar", "stack": "cap", "tone": "ok", "data": [1200, 1200, 1200, 1200]},
                    {"name": "峰值", "type": "line", "tone": "red", "data": [1100, 1800, 2508, 1750]},
                ],
                "lines": [{"label": "底盘", "value": 2800, "tone": "blue", "dashed": True}],
            },
            "dual_chart": {
                "kind": "chart",
                "caption": "QPS 与错误率双轴对照",
                "y_label": "QPS",
                "y2_label": "错误率",
                "y2_unit": "%",
                "x": ["10:00", "11:00", "12:00", "13:00"],
                "kpis": [
                    {"label": "峰值 QPS", "value": "3,000", "tone": "blue"},
                    {"label": "错误率", "value": "3.0", "unit": "%", "tone": "red"},
                ],
                "series": [
                    {"name": "QPS", "type": "bar", "tone": "blue", "data": [1000, 2000, 3000, 2400]},
                    {"name": "错误率", "type": "line", "tone": "red", "y_axis": 1, "data": [1.0, 2.0, 3.0, 1.8]},
                ],
                "lines": [{"label": "SLO", "value": 2.0, "tone": "warn", "y_axis": 1}],
            },
            "big_right_chart": {
                "kind": "chart",
                "caption": "大数值右轴与全右轴紧凑刻度",
                "y2_label": "请求总量",
                "x": ["D1", "D2", "D3"],
                "series": [
                    {"name": "总量", "type": "bar", "tone": "blue", "y_axis": 1, "data": [120000000, 240000000, 355800000]},
                ],
                "lines": [{"label": "上限 400M", "value": 400000000, "tone": "red", "y_axis": 1}],
            },
            "small_decimal_chart": {
                "kind": "chart",
                "caption": "小数错误率与 SLO",
                "y_label": "错误率",
                "x": ["10:00", "11:00", "12:00"],
                "series": [
                    {"name": "错误率", "type": "line", "tone": "blue", "data": [0.001, 0.002, 0.003]},
                ],
                "lines": [{"label": "SLO 0.002", "value": 0.002, "tone": "warn"}],
            },
            "table": {
                "kind": "table",
                "caption": "读写耗时拆解",
                "columns": [
                    {"key": "op", "label": "操作"},
                    {"key": "p50", "label": "P50", "type": "number", "unit": "ms"},
                    {"key": "p90", "label": "P90", "type": "number", "unit": "ms", "red_above": 5000},
                    {"key": "parts", "label": "构成", "type": "bar", "hide_mobile": True},
                ],
                "rows": [
                    {"id": "r1", "cells": {"op": "冷会话翻页", "p50": 1820, "p90": 7450, "parts": [{"label": "排队", "value": 6210, "tone": "red"}]}},
                    {"id": "r2", "cells": {"op": "搜联系人", "p50": 180, "p90": 420, "parts": [{"label": "往返", "value": 420, "tone": "blue"}]}},
                ],
            },
        }
        for name, spec in specs.items():
            with self.subTest(kind=name):
                path = self.dir / f"{name}.json"
                path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
                with mock.patch.object(figure, "system_has_chinese", return_value=True), \
                        mock.patch.dict(os.environ, {"FONTCONFIG_FILE": "/etc/fonts/fonts.conf"}):
                    shown, warnings = figure.render(path, data_root=self.dir)
                self.assertEqual(warnings, [], f"{name} 320px 静态截图不应产生溢出或字号警告")
                png = self.dir / (f"{name}-1.png" if name == "flow" else f"{name}.png")
                self.assertTrue(png.read_bytes().startswith(b"\x89PNG"))
                self.assertTrue(figure.made(png))
                canvas = figure.read_canvas(png)
                self.assertIsNotNone(canvas)
                self.assertEqual(canvas["kind"], "native")
                self.assertEqual(canvas["spec"]["kind"], spec["kind"])
                self.assertIn(str(png), shown)


class UploadTest(unittest.TestCase):
    def setUp(self):
        outgoing_images.clear_upload_cache()

    def tearDown(self):
        outgoing_images.clear_upload_cache()

    def test_local_pictures_go_up_once_a_failed_state_is_left_out_none_left_is_the_caption(self):
        with tempfile.TemporaryDirectory() as directory:
            a, b, c = Path(directory) / "a.png", Path(directory) / "b.png", Path(directory) / "c.png"
            a.write_bytes(b"a")
            b.write_bytes(b"b")
            c.write_bytes(b"c")  # Not drawn by covey figure: never goes up.
            drawn(a, b)
            text = figure_text(f"1 | {a}", f"2 | {b} | 默认", f"3 | {a}", f"4 | {directory}/gone.png", f"5 | {c}")
            with mock.patch.object(outgoing_images, "upload_image", side_effect=lambda p, _: "img_a" if p == a else None) as up:
                out = outgoing_images.figure_images(text, "p")
            self.assertEqual(up.call_count, 2)  # a once, b once; gone.png is no file.
            found = [x for x in rich_md.blocks(out) if x.kind == rich_md.FIGURE][0]
            self.assertEqual(found.states, (("1", "img_a"), ("3", "img_a")))
            self.assertEqual(found.pick, 0)  # The one shown first did not go up: the first left.
            self.assertTrue(out.startswith("讲一句。") and out.endswith("后面一句。"))
            outgoing_images.clear_upload_cache()
            with mock.patch.object(outgoing_images, "upload_image", return_value=None):
                self.assertEqual(outgoing_images.figure_images(text, "p"), "讲一句。\n\nbatch size 和算术强度\n\n后面一句。")
        self.assertEqual(outgoing_images.figure_images("没有图解", "p"), "没有图解")

    def test_a_picture_is_made_only_as_covey_figure_left_it(self):
        with tempfile.TemporaryDirectory() as directory:
            a = Path(directory) / "a.png"
            a.write_bytes(b"a")
            self.assertFalse(figure.made(a))
            drawn(a)
            self.assertTrue(figure.made(a))
            a.write_bytes(b"changed")
            self.assertFalse(figure.made(a))
            self.assertFalse(figure.made(Path("a.png")))  # Not absolute.

    def test_a_figure_in_a_fold_goes_up_too_and_a_summary_says_its_caption(self):
        with tempfile.TemporaryDirectory() as directory:
            a = Path(directory) / "a.png"
            a.write_bytes(b"a")
            drawn(a)
            text = "<details>\n<summary>细节</summary>\n\n" + figure_text(f"1 | {a}", f"2 | {a}") + "\n\n</details>"
            with mock.patch.object(outgoing_images, "upload_image", return_value="img_a"):
                out = outgoing_images.figure_images(text, "p")
            self.assertNotIn(directory, out)
            self.assertIn("1 | img_a", out)
            self.assertNotIn("figure", rich_md.figure_captions(text))
        from covey.app.turns import reply_docs

        self.assertNotIn("figure", reply_docs.brief(figure_text("1 | img_a", "2 | img_b")))

    def test_the_task_card_path_uploads_figures_too(self):
        with mock.patch.object(outgoing_images, "figure_images", return_value="改过") as done:
            self.assertEqual(outgoing_images.prepare_outgoing_markdown_images("原文", "p"), "改过")
        done.assert_called_once_with("原文", "p")


class CardTest(unittest.TestCase):
    def test_a_figure_is_its_picture_its_state_buttons_and_its_caption(self):
        text = figure_text("1 | img_a", "32 | img_b", "一二三四五六七八九 | img_c | 默认", "4 | /local/d.png")
        elements = rich_body.reply_elements(text, "ans")
        picture = next(e for e in walk(elements) if e.get("tag") == "img")
        self.assertEqual((picture["element_id"], picture["img_key"], picture["scale_type"]), ("ans_g0", "img_c", "fit_horizontal"))
        buttons = rich_body.figure_buttons(elements)
        self.assertEqual([b["text"]["content"] for b in buttons], ["1", "32", "一二三四五六七…"])  # Not uploaded: no button.
        self.assertEqual([b["type"] for b in buttons], ["text", "text", "primary"])
        self.assertEqual(buttons[0]["behaviors"][0]["value"], {"kind": "bridge_figure", "fig": "ans_g0", "key": "img_a", "i": 0})
        self.assertIn("batch size 和算术强度", elements[-2]["content"])
        self.assertEqual(sum(1 for e in walk(elements) if e.get("tag") == "button" and e.get("type") == "primary"), 1)

    def test_one_picture_has_no_button_and_none_uploaded_is_its_caption(self):
        one = rich_body.reply_elements(figure_text("img_a"), "ans")
        self.assertEqual(rich_body.figure_buttons(one), [])
        self.assertTrue(any(e.get("tag") == "img" for e in walk(one)))
        none = rich_body.reply_elements(figure_text("1 | /local/a.png", "2 | /local/b.png"), "ans")
        self.assertFalse(any(e.get("tag") == "img" for e in walk(none)))
        self.assertIn("batch size 和算术强度", json.dumps(none, ensure_ascii=False))

    def test_one_text_cards_show_the_first_picture_and_words_show_the_caption(self):
        text = figure_text("1 | img_a", "2 | img_b | 默认")
        self.assertIn("![图解](img_b)", rich_md.card_markdown(text))
        self.assertNotIn("/local", rich_md.card_markdown(figure_text("1 | /local/a.png", "2 | img_b")).split("![")[0])
        self.assertIn("batch size 和算术强度（图解）", rich_md.plain(text))

    def test_an_answer_card_with_state_buttons_can_be_written_again(self):
        built = answer_card(figure_text("1 | img_a", "2 | img_b"), "摘要")
        self.assertTrue(built["config"]["update_multi"])
        plain = answer_card("只有字", "摘要")
        self.assertFalse(plain.get("config", {}).get("update_multi", False))


class FlipTest(unittest.TestCase):
    def card(self):
        return answer_card(figure_text("1 | img_a", "2 | img_b | 默认", "3 | img_c"), "摘要")

    def test_flipped_shows_the_picture_and_chooses_its_button(self):
        card = self.card()
        picture_id = next(e for e in walk(card) if e.get("tag") == "img")["element_id"]
        done = figure_flip.flipped(card, picture_id, "img_c", 2)
        self.assertEqual(next(e for e in walk(done) if e.get("tag") == "img")["img_key"], "img_c")
        self.assertEqual([b["type"] for b in rich_body.figure_buttons(done)], ["text", "text", "primary"])
        self.assertEqual(next(e for e in walk(card) if e.get("tag") == "img")["img_key"], "img_b")  # Its input untouched.
        self.assertIsNone(figure_flip.flipped(card, picture_id, "img_other", 2))
        self.assertIsNone(figure_flip.flipped(card, picture_id, "img_c", 0))  # Not that state's picture.
        self.assertIsNone(figure_flip.flipped(card, "nope_g0", "img_c", 2))
        same = answer_card(figure_text("1 | img_a", "2 | img_a"), "摘要")  # Two states, one picture: one button chosen.
        same_id = next(e for e in walk(same) if e.get("tag") == "img")["element_id"]
        self.assertEqual([b["type"] for b in rich_body.figure_buttons(figure_flip.flipped(same, same_id, "img_a", 1))],
                         ["text", "primary"])

    def test_figures_in_two_folds_never_share_an_id(self):
        text = "\n\n".join(f"<details>\n<summary>第 {n} 段</summary>\n\n" + figure_text("1 | img_a", "2 | img_b") + "\n\n</details>"
                           for n in (1, 2))
        ids = [e["element_id"] for e in walk(rich_body.elements(text, "ans")) if e.get("tag") == "img"]
        self.assertEqual(len(ids), 2)
        self.assertEqual(len(set(ids)), 2)

    def test_a_click_writes_the_kept_card_again_and_keeps_it(self):
        card = self.card()
        picture_id = next(e for e in walk(card) if e.get("tag") == "img")["element_id"]
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            messenger = mock.Mock()
            messenger.patch_card.return_value = True
            feature = figure_flip.FigureFlip(SimpleNamespace(log=lambda *_: None), messenger)
            ctx = SimpleNamespace(state_dir=state, profile="p")
            raw = {"kind": "bridge_figure", "fig": picture_id, "key": "img_a", "i": 0}
            self.assertIsNone(feature.claim(ctx, {}, {"kind": "other"}, True))
            self.assertEqual(feature.claim(ctx, {"message_id": "om_1"}, raw, False), "owner_only")
            self.assertEqual(feature.claim(ctx, {}, raw, True), "figure_stale")
            with mock.patch("covey.app.clicks.figure_flip.after_ack", lambda call: call()):
                self.assertEqual(feature.claim(ctx, {"message_id": "om_1"}, raw, True), "figure_flip")  # Not kept.
                messenger.patch_card.assert_not_called()
                kept_cards.remember(state, "om_0", {"body": {"elements": []}}, "job-1")  # Nothing a click changes.
                self.assertFalse(kept_cards.path_of(state, "om_0").exists())
                kept_cards.remember(state, "om_1", card, "job-1")
                answer_cards.register(state, "job-1", "answer", "om_1", {**card, "marker": "产物"}, "done")
                feature.claim(ctx, {"message_id": "om_1"}, raw, True)
            sent = messenger.patch_card.call_args.args[2]
            self.assertEqual(sent["marker"], "产物")  # The copy its 产物 are kept in is the one written.
            self.assertEqual(next(e for e in walk(sent) if e.get("tag") == "img")["img_key"], "img_a")
            self.assertEqual(next(e for e in walk(answer_cards.kept_card(state, "job-1", "om_1"))
                                  if e.get("tag") == "img")["img_key"], "img_a")


class SharedCardTest(unittest.TestCase):
    """An answer card with a figure and no 产物 is listed (app/turns/saved_send.py send_saved), so its memory lines
    (answer_cards.put_memory) and a click on its figure write one card, neither taking back the other's."""

    def test_memory_lines_and_a_flip_keep_each_other(self):
        from covey.app.turns import saved_send

        card = answer_card(figure_text("1 | img_a", "2 | img_b"), "摘要")
        picture_id = next(e for e in walk(card) if e.get("tag") == "img")["element_id"]
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            ctx = SimpleNamespace(state_dir=state, reply_to_message_id="om_ask")
            job = SimpleNamespace(message_id="om_ask", job_id=3, chat_id="oc_1")
            outgoing = saved_send.Outgoing("k", False, False, card, None, False, None)

            def send(where, chat, text, key, card=None, on_card=None):
                on_card("om_answer")
                return True

            saved_send.send_saved(ctx, job, "答案", outgoing, send=send, artifacts=None, log=lambda *_: None)
            key = saved_send.job_key("om_ask", 3)
            messenger = mock.Mock()
            messenger.patch_card.return_value = True
            line = {"tag": "markdown", "element_id": answer_cards.MEMORY_ID, "content": "记下了"}
            self.assertEqual(answer_cards.put_memory(state, "p", messenger, key, line, print, "om_answer"), 1)
            feature = figure_flip.FigureFlip(SimpleNamespace(log=print), messenger)
            feature.flip(SimpleNamespace(state_dir=state, profile="p"), "om_answer", picture_id, "img_a", 0)
            flipped = messenger.patch_card.call_args.args[2]
            self.assertIn("记下了", json.dumps(flipped, ensure_ascii=False))  # The flip kept the memory lines.
            self.assertEqual(answer_cards.put_memory(state, "p", messenger, key, line, print, "om_answer"), 1)
            again = messenger.patch_card.call_args.args[2]
            self.assertEqual(next(e for e in walk(again) if e.get("tag") == "img")["img_key"], "img_a")  # And they the flip.
            self.assertFalse(answer_cards.holds_files(state, key))  # Listed for its figure, it shows no 产物.

    def test_the_card_carries_the_keys_and_is_signed_with_the_text_as_authorized(self):
        from covey.app.turns import saved_send

        text = figure_text("1 | /local/a.png", "2 | /local/b.png")
        with tempfile.TemporaryDirectory() as directory:
            ctx = SimpleNamespace(state_dir=Path(directory), topic_id="e" * 32, profile="p")
            with mock.patch.object(saved_send, "figure_images", side_effect=lambda t, _: t.replace("/local/a.png", "img_a")
                                   .replace("/local/b.png", "img_b")), \
                    mock.patch("covey.app.turns.answer_cards.saved_answer_card",
                               side_effect=lambda ctx, job_id, status, reply, words, *rest, **kw: answer_card(words, "摘要")):
                out = saved_send.plan(ctx, 7, "done", None, text, key="k1", file=False, top=False, tail=[], head=[],
                                      bare=False, files=False, upload_status=None)
        self.assertEqual(rich_body.figure_buttons(out.answer)[1]["behaviors"][0]["value"]["key"], "img_b")
        self.assertEqual(out.digest, saved_send.digest_of(out, text))  # Signed with the reply as authorized.

    def test_a_document_or_a_file_says_a_figure_s_caption(self):
        text = figure_text("1 | /local/a.png", "2 | img_b")
        self.assertEqual(rich_md.figure_captions(text), "讲一句。\n\nbatch size 和算术强度\n\n后面一句。")
        from covey.app.turns import reply_docs

        with mock.patch.object(reply_docs, "threshold", return_value=10), mock.patch.object(reply_docs, "long", return_value=True), \
                mock.patch.object(reply_docs, "document", return_value=("https://doc", "")) as made, \
                mock.patch.object(reply_docs, "_owner", return_value=""):
            reply_docs.shown("/nowhere", "p", text)
        self.assertNotIn("figure", made.call_args.args[2])


class WebTest(unittest.TestCase):
    """What the page gets of a figure (app/web/web_collect.py _resolve_figures, data contract v65 / v89)."""

    def words(self, text, page_figures, images):
        from covey.app.web.web_collect import _resolve_figures

        shared = SimpleNamespace(page_figures=page_figures, page_canvas=False, page_canvas_native=False)
        shown, _ = _resolve_figures(shared, images, 100.0, text, "topic-1", 50)
        return shown

    def test_a_page_that_draws_figures_gets_each_picture_by_its_id_and_no_path(self):
        with tempfile.TemporaryDirectory() as directory:
            a, b, c = Path(directory) / "a.png", Path(directory) / "b.png", Path(directory) / "c.png"
            a.write_bytes(b"a")
            b.write_bytes(b"b")
            c.write_bytes(b"c")
            drawn(a, b)
            images = mock.Mock(bad={})
            images.known.side_effect = lambda path: {a: "aa" * 16, b: "bb" * 16}.get(path)
            images.refs.return_value = []  # Not on the page yet: it goes up, the page fetches it again until it is there.
            text = figure_text(f"1 | {a}", f"2 | {b} | 默认", "3 | img_feishu", f"4 | {c}")
            out = self.words(text, True, images)
            self.assertNotIn(directory, out)
            found = [x for x in rich_md.blocks(out) if x.kind == rich_md.FIGURE][0]
            self.assertEqual(found.states, (("1", "img:" + "aa" * 16), ("2", "img:" + "bb" * 16)))  # A Feishu key, c: left out.
            self.assertEqual(found.pick, 1)
            self.assertEqual([call.args[1] for call in images.refs.call_args_list], ["figure", "figure"])  # Sent as images.

    def test_a_picture_past_the_days_the_page_keeps_is_left_out(self):
        with tempfile.TemporaryDirectory() as directory:
            a = Path(directory) / "a.png"
            a.write_bytes(b"a")
            drawn(a)
            images = mock.Mock(bad={})
            images.known.return_value = "aa" * 16
            images.refs.return_value = [{"id": "", "kind": "figure", "gone": True}]
            out = self.words(figure_text(f"1 | {a}", f"2 | {a}"), True, images)
        self.assertIn("（这里有一张图解，在飞书里看）", out)

    def test_an_older_page_gets_the_caption_and_where_to_see_it(self):
        with tempfile.TemporaryDirectory() as directory:
            text = figure_text(f"1 | {directory}/a.png", f"2 | {directory}/b.png")
            for page_figures, images in ((False, mock.Mock(bad={})), (True, None)):
                out = self.words(text, page_figures, images)
                self.assertNotIn(directory, out)
                self.assertIn("batch size 和算术强度\n\n（这里有一张图解，在飞书里看）", out)
        self.assertEqual(self.words("没有图解", True, None), "没有图解")

    def test_canvas_sidecar_is_verified_and_gated_by_v89(self):
        from covey.app.web.web_collect import _resolve_figures

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            frag = root / "flow.html"
            frag.write_text('<div class="fig"><div class="box" data-node="step1">阶段一</div></div>', encoding="utf-8")
            (root / "fonts").mkdir()
            (root / "fonts" / "Sans.ttf").write_bytes(b"font")

            def fake_shoot(found, conf, python, timeout):
                for row in found:
                    Path(row["png"]).write_bytes(b"\x89PNG-v89")
                return [{"png": row["png"], "ok": True, "warnings": []} for row in found]

            with mock.patch.object(browser_env, "playwright_python", return_value="/bin/true"), \
                    mock.patch.object(figure, "shoot", side_effect=fake_shoot):
                shown, warnings = figure.render(frag, "验证流程", "m=a,b", "b", data_root=root)
            self.assertEqual(warnings, [])
            png_a = root / "flow-1.png"
            png_b = root / "flow-2.png"
            self.assertTrue(figure.canvas_mark_of(png_b).is_file())
            self.assertFalse(figure.canvas_mark_of(png_a).exists())
            parsed = figure.read_canvas(png_b)
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed["vary_name"], "m")
            self.assertEqual(parsed["pick"], 1)
            self.assertIn('data-node="step1"', parsed["html"])

            images = mock.Mock(bad={})
            images.known.side_effect = lambda p: {png_a: "aa" * 16, png_b: "bb" * 16}.get(p)
            images.refs.return_value = []
            shared_v88 = SimpleNamespace(page_figures=True, page_canvas=False, page_canvas_native=False)
            out_v88, canvases_v88 = _resolve_figures(shared_v88, images, 100.0, shown, "topic-1", 50)
            self.assertEqual(canvases_v88, [])
            self.assertIn("img:" + "bb" * 16, out_v88)

            shared_v89 = SimpleNamespace(page_figures=True, page_canvas=True, page_canvas_native=False)
            _, canvases_v89 = _resolve_figures(shared_v89, images, 100.0, shown, "topic-1", 50)
            self.assertEqual(len(canvases_v89), 1)
            self.assertEqual(canvases_v89[0]["image_id"], "bb" * 16)
            self.assertEqual(canvases_v89[0]["vary_name"], "m")
            self.assertEqual(canvases_v89[0]["pick"], 1)

            # Tampering PNG invalidates canvas sidecar immediately.
            png_b.write_bytes(b"\x89PNG-tampered")
            self.assertIsNone(figure.read_canvas(png_b))

            # Oversize fragment (>48 KiB) skips canvas sidecar cleanly.
            big = root / "big.html"
            big.write_text('<div class="fig">' + ("a" * (figure.CANVAS_MAX_BYTES + 16)) + "</div>", encoding="utf-8")
            with mock.patch.object(browser_env, "playwright_python", return_value="/bin/true"), \
                    mock.patch.object(figure, "shoot", side_effect=fake_shoot):
                figure.render(big, "超大片段", data_root=root)
            self.assertFalse(figure.canvas_mark_of(root / "big.png").exists())
            self.assertIsNone(figure.read_canvas(root / "big.png"))

    def test_native_structured_spec_validation_static_export_and_v90_gating(self):
        from covey.app.web.web_collect import _resolve_figures
        from covey.core import figure_native

        flow_spec = {
            "kind": "flow",
            "caption": "发布流程：旧单跳过校验",
            "subtitle": "点击节点查看原因",
            "views": [
                {
                    "label": "整体流程",
                    "stages": [
                        {"title": "1. 入口", "nodes": [{"id": "a", "title": "提交收集", "tone": "blue", "tag": "起点"}]},
                        {"title": "2. 校验", "nodes": [{"id": "b", "title": "合并检查 <script>x</script>", "tone": "red"}]},
                    ],
                },
                {
                    "label": "旧单对比",
                    "stages": [
                        {"title": "旧路", "nodes": [{"id": "c", "title": "直出冲突", "tone": "warn"}]},
                    ],
                },
            ],
        }
        parsed_flow = figure_native.parse_native_spec(flow_spec)
        self.assertEqual(len(parsed_flow["views"]), 2)
        flow_html = figure_native.render_native_html(parsed_flow, 0)
        self.assertNotIn("<script>x</script>", flow_html)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", flow_html)

        chart_spec = {
            "kind": "chart",
            "caption": "24 小时供给对比",
            "y_unit": "槽",
            "x": ["00:00", "14:00"],
            "kpis": [{"label": "峰余量", "value": "+292", "unit": "槽", "tone": "ok"}],
            "series": [
                {"name": "常驻", "type": "bar", "stack": "cap", "tone": "blue", "data": [1600, 1600]},
                {"name": "峰值", "type": "line", "tone": "red", "data": [1100, 2508]},
            ],
            "lines": [{"label": "底盘", "value": 2800, "tone": "blue", "dashed": True}],
        }
        parsed_chart = figure_native.parse_native_spec(chart_spec)
        chart_html = figure_native.render_native_html(parsed_chart, 0)
        self.assertIn("<svg ", chart_html)
        self.assertIn("峰余量", chart_html)

        table_spec = {
            "kind": "table",
            "caption": "耗时拆解",
            "default_sort": {"col": "p90", "dir": "desc"},
            "columns": [
                {"key": "op", "label": "操作"},
                {"key": "p90", "label": "P90", "type": "number", "unit": "ms", "red_above": 5000},
                {"key": "parts", "label": "构成", "type": "bar", "hide_mobile": True},
            ],
            "rows": [
                {
                    "id": "r1",
                    "cells": {"op": "冷会话翻页", "p90": 7450, "parts": [{"label": "排队", "value": 6210, "tone": "red"}]},
                    "detail": "全量同步持锁",
                }
            ],
        }
        parsed_table = figure_native.parse_native_spec(table_spec)
        table_html = figure_native.render_native_html(parsed_table, 0)
        self.assertIn("冷会话翻页", table_html)
        self.assertNotIn("构成", table_html)  # hide_mobile column omitted on 320px Feishu card.
        self.assertIn("其余 1 列请在网页端交互展开筛选排序", table_html)

        # Dual Y-axis static chart: QPS (1000..3000) on left + error rate (1..3%) & SLO (2%) on right.
        dual_chart = figure_native.parse_native_spec({
            "kind": "chart",
            "caption": "QPS 与错误率双轴对比",
            "y_label": "QPS",
            "y2_label": "错误率",
            "y2_unit": "%",
            "x": ["10:00", "11:00", "12:00"],
            "kpis": [
                {"label": f"指标{i}", "value": str(i)} for i in range(1, 6)
            ],
            "series": [
                {"name": "QPS", "type": "bar", "tone": "blue", "data": [1000, 2000, 3000]},
                {"name": "错误率", "type": "line", "tone": "red", "y_axis": 1, "data": [1, 2, 3]},
            ],
            "lines": [
                {"label": "SLO", "value": 2, "tone": "warn", "y_axis": 1},
            ],
        })
        dual_html = figure_native.render_native_html(dual_chart, 0)
        self.assertIn('data-axis="right"', dual_html)
        self.assertIn('data-ref-label="1">SLO</text>', dual_html)
        self.assertIn("错误率（右轴）", dual_html)
        self.assertIn("其余 1 项指标请在网页端查看", dual_html)

        self.assertIn("3.6K", dual_html)
        self.assertNotIn("2,273", dual_html)

        # All-right-axis + huge numbers: omit bogus left ticks and format ticks compactly (M/K).
        all_right = figure_native.parse_native_spec({
            "kind": "chart",
            "caption": "仅右轴大数",
            "y2_label": "总量",
            "x": ["A", "B"],
            "series": [{"name": "请求", "type": "bar", "y_axis": 1, "data": [120000000, 355800000]}],
            "lines": [{"label": "红线", "value": 400000000, "tone": "red", "y_axis": 1}],
        })
        all_right_html = figure_native.render_native_html(all_right, 0)
        self.assertNotIn('data-axis="left"', all_right_html)
        self.assertIn('data-axis="right"', all_right_html)
        self.assertIn("450M", all_right_html)
        self.assertIn("150M", all_right_html)
        self.assertIn('data-ref-label="1">红线</text>', all_right_html)

        # Small decimal data (0.001..0.003 + SLO 0.002): all 4 left-axis ticks must be distinct, never all "0".
        small_dec = figure_native.parse_native_spec({
            "kind": "chart",
            "caption": "小数错误率",
            "x": ["10:00", "11:00", "12:00"],
            "series": [{"name": "错误率", "type": "line", "data": [0.001, 0.002, 0.003]}],
            "lines": [{"label": "SLO 0.002", "value": 0.002, "tone": "warn"}],
        })
        small_dec_html = figure_native.render_native_html(small_dec, 0)
        import re as _re
        small_ticks = _re.findall(r'data-axis="left">([^<]+)</text>', small_dec_html)
        self.assertEqual(len(small_ticks), 4)
        self.assertEqual(len(set(small_ticks)), 4, f"小数图 4 个刻度应互不相同，实际 {small_ticks}")
        self.assertTrue(any(t.startswith("0.00") for t in small_ticks), f"小数图应带精确小数刻度，实际 {small_ticks}")
        right_path = _re.search(r'<path d="([^"]+)"[^>]*data-y-axis="1"', dual_html)
        self.assertIsNotNone(right_path)
        ys = [float(m.group(1)) for m in _re.finditer(r'[ML][\d.]+,([\d.]+)', right_path.group(1))]
        self.assertEqual(len(ys), 3)
        # Error rate 1 -> 3 must span vertically across the right axis, not squash near baseline y=140.
        self.assertGreater(ys[0] - ys[2], 60.0)
        self.assertLess(ys[2], 40.0)
        right_line = _re.search(r'<line[^>]*y1="([\d.]+)"[^>]*data-y-axis="1"', dual_html)
        self.assertIsNotNone(right_line)
        self.assertAlmostEqual(float(right_line.group(1)), ys[1], places=1)

        # Reject invalid finite numbers, 400-digit huge ints, unknown kinds, and over-limit arrays.
        with self.assertRaises(ValueError):
            figure_native.parse_native_spec({"kind": "unknown", "caption": "bad"})
        with self.assertRaises(ValueError):
            figure_native.parse_native_spec({
                "kind": "chart", "caption": "bad", "x": ["a"],
                "series": [{"name": "s", "type": "line", "data": [float("nan")]}],
            })
        with self.assertRaises(ValueError):
            figure_native.parse_native_spec({
                "kind": "chart", "caption": "huge", "x": ["a"],
                "series": [{"name": "s", "type": "line", "data": [10**400]}],
            })
        with self.assertRaises(ValueError):
            figure_native.parse_native_spec({
                "kind": "chart", "caption": "many-kpis", "x": ["a"],
                "kpis": [{"label": f"k{i}", "value": str(i)} for i in range(7)],
                "series": [{"name": "s", "type": "line", "data": [1]}],
            })
        with self.assertRaises(ValueError):
            figure_native.parse_native_spec({
                "kind": "chart", "caption": "many-lines", "x": ["a"],
                "lines": [{"label": f"l{i}", "value": i} for i in range(5)],
                "series": [{"name": "s", "type": "line", "data": [1]}],
            })
        with self.assertRaises(ValueError):
            figure_native.parse_native_spec({
                "kind": "table", "caption": "many-bar-segs",
                "columns": [{"key": "op", "label": "操作"}, {"key": "b", "label": "构成", "type": "bar"}],
                "rows": [{"cells": {"op": "a", "b": [{"label": f"s{i}", "value": 1} for i in range(7)]}}],
            })

        # Deduplicate explicit, auto-generated, and >40-char truncated node & row IDs.
        long_prefix = "x" * 45
        dedup_flow = figure_native.parse_native_spec({
            "kind": "flow", "caption": "ID 去重",
            "stages": [{
                "title": "阶段",
                "nodes": [
                    {"title": "无ID节点"},
                    {"id": "n1", "title": "显式占n1"},
                    {"id": "dup", "title": "重复1"},
                    {"id": "dup", "title": "重复2"},
                    {"id": "dup-2", "title": "显式dup-2"},
                    {"id": long_prefix + "A", "title": "长ID1"},
                    {"id": long_prefix + "B", "title": "长ID2"},
                ],
            }],
        })
        flow_ids = [n["id"] for n in dedup_flow["views"][0]["stages"][0]["nodes"]]
        self.assertEqual(len(flow_ids), len(set(flow_ids)))
        self.assertEqual(flow_ids[:5], ["n2", "n1", "dup", "dup-3", "dup-2"])
        self.assertTrue(all(len(nid) <= 40 for nid in flow_ids))

        dedup_table = figure_native.parse_native_spec({
            "kind": "table", "caption": "行ID去重",
            "columns": [{"key": "op", "label": "操作"}],
            "rows": [
                {"cells": {"op": "无ID"}},
                {"id": "r1", "cells": {"op": "显式r1"}},
                {"id": "row", "cells": {"op": "重复1"}},
                {"id": "row", "cells": {"op": "重复2"}},
            ],
        })
        row_ids = [r["id"] for r in dedup_table["views"][0]["rows"]]
        self.assertEqual(row_ids, ["r2", "r1", "row", "row-2"])

        # Huge integer in JSON file produces a clean FigureError via figure.render (no OverflowError traceback).
        with tempfile.TemporaryDirectory() as directory:
            huge_file = Path(directory) / "huge.json"
            huge_file.write_text(
                '{"kind":"chart","caption":"超大数","x":["a"],"series":[{"name":"s","type":"line","data":['
                + ("9" * 400) + ']}]}',
                encoding="utf-8",
            )
            with self.assertRaises(figure.FigureError) as ctx:
                figure.render(huge_file, data_root=Path(directory))
            self.assertIn("有限数字", str(ctx.exception))

        # End-to-end render + v89 vs v90 gating.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec_file = root / "flow.json"
            spec_file.write_text(json.dumps(flow_spec, ensure_ascii=False), encoding="utf-8")
            (root / "fonts").mkdir()
            (root / "fonts" / "Sans.ttf").write_bytes(b"font")

            def fake_shoot(found, conf, python, timeout):
                for row in found:
                    Path(row["png"]).write_bytes(b"\x89PNG-v90")
                return [{"png": row["png"], "ok": True, "warnings": []} for row in found]

            with mock.patch.object(browser_env, "playwright_python", return_value="/bin/true"), \
                    mock.patch.object(figure, "shoot", side_effect=fake_shoot):
                shown, warnings = figure.render(spec_file, default="旧单对比", data_root=root)
            self.assertEqual(warnings, [])
            png1 = root / "flow-1.png"
            png2 = root / "flow-2.png"
            self.assertTrue(figure.canvas_mark_of(png2).is_file())
            sidecar = figure.read_canvas(png2)
            self.assertIsNotNone(sidecar)
            self.assertEqual(sidecar["kind"], "native")
            self.assertEqual(sidecar["spec"]["kind"], "flow")
            self.assertEqual(sidecar["pick"], 1)

            images = mock.Mock(bad={})
            images.known.side_effect = lambda p: {png1: "11" * 16, png2: "22" * 16}.get(p)
            images.refs.return_value = []
            # v89 page (page_canvas=True, page_canvas_native=False) skips native canvas and shows static PNG.
            shared_v89 = SimpleNamespace(page_figures=True, page_canvas=True, page_canvas_native=False)
            out_v89, canvases_v89 = _resolve_figures(shared_v89, images, 100.0, shown, "topic-1", 50)
            self.assertEqual(canvases_v89, [])
            self.assertIn("img:" + "22" * 16, out_v89)

            # v90 page gets structured native spec with zero HTML payload.
            shared_v90 = SimpleNamespace(page_figures=True, page_canvas=True, page_canvas_native=True)
            _, canvases_v90 = _resolve_figures(shared_v90, images, 100.0, shown, "topic-1", 50)
            self.assertEqual(len(canvases_v90), 1)
            self.assertEqual(canvases_v90[0]["kind"], "native")
            self.assertNotIn("html", canvases_v90[0])
            self.assertEqual(canvases_v90[0]["spec"]["kind"], "flow")
            self.assertEqual(canvases_v90[0]["pick"], 1)


class PromptTest(unittest.TestCase):
    def test_the_rule_is_there_only_when_figures_are_on(self):
        rules = prompts.constraints("Claude Code")
        self.assertIn(prompts.FIGURE_RULE, rules)
        self.assertIn("结构化 JSON", rules)
        self.assertNotIn("covey ui guide", rules)
        self.assertNotIn("covey figure guide", prompts.constraints("Claude Code", butler=True))
        with mock.patch("covey.core.figure.enabled", return_value=False):
            self.assertNotIn("covey figure guide", prompts.constraints("Claude Code"))


if __name__ == "__main__":
    unittest.main()
