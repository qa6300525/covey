"""scripts/web_shots.py --stability (docs/testing.md 网页稳定性检查): which measurements of the page break its rules."""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# 脚本不是包：按文件加载（它顶层只用标准库，Playwright、covey 的模块都在函数里才导入）
_SPEC = importlib.util.spec_from_file_location("web_shots", REPO / "scripts" / "web_shots.py")
web_shots = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(web_shots)


def look(**over):
    base = {"feed_gap": None, "shift": 0.0, "sources": [], "scrolls": False, "overflows": False, "title_y": 24, "tabs": False, "input_px": 16.0,
            "viewport": "width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no", "touch_action": "pan-x pan-y"}
    return {**base, **over}


def steady():
    return {"desktop": {"board": look(), "hall": look(), "topic": look(input_px=13.0)},
            "phone": {"board": look(title_y=None, tabs=False, switcher=True), "topic": look(title_y=None, switcher=True),
                      "running": look(title_y=None, switcher=True), "topics": look(title_y=None, tabs=False, switcher=True),
                      "settings": look(title_y=None, tabs=False, switcher=True)}}


class StabilityRulesTest(unittest.TestCase):
    def test_a_steady_page_passes(self):
        self.assertEqual(web_shots.stability_problems(steady()), [])

    def test_a_first_screen_that_jumps_fails(self):
        looks = steady()
        looks["phone"]["topic"]["shift"] = web_shots.MAX_SHIFT + 0.01
        self.assertEqual(len(web_shots.stability_problems(looks)), 1)
        self.assertIn("phone topic: 首屏位移", web_shots.stability_problems(looks)[0])

    def test_titles_at_different_heights_fail_on_a_computer(self):
        looks = steady()
        looks["desktop"]["hall"]["title_y"] = 14
        self.assertIn("desktop: 各页标题高度不一样", web_shots.stability_problems(looks)[0])

    def test_a_phone_page_that_zooms_scrolls_or_has_small_input_fails(self):
        for change, words in ((("topic", "input_px", 14.0), "小于 16px"), (("topic", "tabs", True), "底部标签栏"),
                              (("board", "scrolls", True), "整页能上下滚"), (("board", "overflows", True), "横向溢出"),
                              (("running", "viewport", "width=device-width, initial-scale=1.0"), "没禁缩放"),
                              (("board", "touch_action", "auto"), "touch-action")):
            looks = steady()
            page, key, value = change
            looks["phone"][page][key] = value
            problems = web_shots.stability_problems(looks)
            self.assertTrue(problems and words in problems[0], (change, problems))

    def test_a_page_whose_own_scroller_overflows_sideways_fails(self):
        # T1093：html、body 不滚，横向越界的是看板自己的滚动区（代发草稿撑宽了一行），手指能把整页左右拖
        looks = steady()
        looks["phone"]["board"]["wide"] = [".a-scroll.nb-scroll 840/390"]
        self.assertEqual(web_shots.stability_problems(looks), ["phone board: 页的滚动区横向溢出（.a-scroll.nb-scroll 840/390）"])
        looks["phone"]["board"]["wide"] = []
        self.assertEqual(web_shots.stability_problems(looks), [])

    def test_the_stability_data_has_drafts_wider_than_a_phone(self):
        self.assertIn("drafts", web_shots.STABLE_DATA)
        for box in ("nb-scroll", "tl-page", "feed", "st-wrap"):
            self.assertIn(box, web_shots.PAGE_SCROLLERS)

    def test_a_settings_control_cut_off_or_without_width_fails(self):
        # T1237：扩展一节的几行套在量成 0 宽的盒子（container-type:inline-size）里，控件全被裁掉，那一节只剩大片空白
        looks = steady()
        looks["desktop"]["config"] = look(cut=["input「触发词」 186px", "select「Harness」 260px"])
        self.assertEqual(web_shots.stability_problems(looks),
                         ["desktop config: 设置里的控件被裁掉或没有宽度（input「触发词」 186px；select「Harness」 260px）"])
        looks["desktop"]["config"]["cut"] = []
        self.assertEqual(web_shots.stability_problems(looks), [])
        self.assertIn("config", web_shots.STABLE_PAGES)
        self.assertIn(".st-wrap", web_shots.SETTINGS_CONTROLS)

    def test_the_stability_data_has_an_extension_section_in_config(self):
        # 量设置页控件的那份演示数据里要有扩展自己的一节（文字框和下拉都有），不然这条规矩量不到它
        self.assertIn("assist", web_shots.STABLE_DATA)
        with tempfile.TemporaryDirectory() as tmp:
            settings = web_shots.demo_assist(Path(tmp), 1_796_000_000.0)[0]["data"]
        sections = settings["config"]["extensions"]
        self.assertEqual(len(sections), 1)
        self.assertEqual({row["kind"] for row in sections[0]["rows"]}, {"text", "select"})

    def test_a_phone_first_level_page_uses_switcher_without_tab_bar(self):
        for name in ("board", "topics", "settings"):
            looks = steady()
            looks["phone"][name] = look(title_y=None, tabs=True, switcher=True)
            problems = web_shots.stability_problems(looks)
            self.assertTrue(problems and "底部标签栏" in problems[0], (name, problems))
            looks2 = steady()
            looks2["phone"][name] = look(title_y=None, tabs=False, switcher=False)
            self.assertEqual(web_shots.stability_problems(looks2), [f"phone {name}: 一级页缺少方向 B 切换入口"])

    def test_a_short_conversation_starts_at_the_top(self):
        # T1070：消息少时对话贴底排，内容压在输入框上面、顶上空一大块
        looks = steady()
        looks["desktop"]["topic"]["feed_gap"] = 16
        looks["phone"]["running"]["feed_gap"] = None  # 对话满了一屏：不量
        self.assertEqual(web_shots.stability_problems(looks), [])
        looks["desktop"]["hall"]["feed_gap"] = 520
        self.assertEqual(web_shots.stability_problems(looks), ["desktop hall: 对话不满一屏却没从顶上排，上面空了 520px"])

    def test_every_route_of_the_page_is_measured(self):
        self.assertTrue({"topics", "settings", "projects", "search", "new", "schedules"} <= set(web_shots.STABLE_PAGES))
        self.assertTrue({"topic", "running", "hall", "lead", "brief"} <= set(web_shots.STABLE_PAGES))
        # 专项简报自己竖着滚（.bo-page）：手机上它横向越界过，整页能左右拖
        self.assertIn(".bo-page", web_shots.PAGE_SCROLLERS)
        self.assertTrue(set(web_shots.PHONE_FIRST) <= set(web_shots.STABLE_PAGES))

    def test_console_errors_and_narrow_viewport_fail_stability(self):
        looks = steady()
        looks["narrow"] = {"board": look(), "hall": look()}
        self.assertEqual(web_shots.stability_problems(looks), [])
        looks["narrow"]["hall"]["console_errors"] = ["TypeError: demo boom"]
        problems = web_shots.stability_problems(looks)
        self.assertEqual(len(problems), 1)
        self.assertIn("控制台有 1 条报错", problems[0])

    def test_squeezed_desktop_header_and_pill_goal_overlap_fail_stability(self):
        looks = steady()
        looks["desktop"]["project"] = look(title_w=13, title_cut=True, hd_overlap="pill×goal")
        problems = web_shots.stability_problems(looks)
        self.assertEqual(len(problems), 2)
        self.assertIn("页头标题被挤成 13px", problems[0])
        self.assertIn("状态胶囊与副文重叠", problems[1])

    def test_hosted_watermark_and_desktop_header_guard_rules(self):
        ok_hosted = [{"size": "375x667", "badge": True, "in_w": 203, "has_stop": True, "has_queue": True, "overlaps": []}]
        self.assertEqual(web_shots.hosted_guard_problems(ok_hosted), [])
        bad_hosted = [{"size": "375x667", "badge": False, "in_w": 0, "has_stop": True, "has_queue": False, "overlaps": ["发送 叠 20×3"]}]
        probs = web_shots.hosted_guard_problems(bad_hosted)
        self.assertEqual(len(probs), 4)
        self.assertIn(".has-plat-badge", probs[0])
        self.assertIn("停止与排队双按钮", probs[1])
        self.assertIn("小于 120px", probs[2])
        self.assertIn("平台浮标重叠", probs[3])

        ok_header = [{"size": "1024x768", "h1_w": 218, "has_new_btn": True, "overlap": ""}]
        self.assertEqual(web_shots.header_guard_problems(ok_header), [])
        bad_header = [{"size": "1440x900", "h1_w": 13, "has_new_btn": False, "overlap": "pill×goal 18×12"}]
        hprobs = web_shots.header_guard_problems(bad_header)
        self.assertEqual(len(hprobs), 3)
        self.assertIn("+ 新话题", hprobs[0])
        self.assertIn("小于 120px", hprobs[1])
        self.assertIn("重叠", hprobs[2])

    def test_scale_fixture_matches_target_cardinality(self):
        items = web_shots.demo_scale_items(1_796_000_000.0)
        projects = [it for it in items if it["type"] == "project"]
        topics = [it for it in items if it["type"] == "topic" and it["data"].get("kind") == "topic"]
        butler_turns = [it for it in items if it["type"] == "turn" and it["data"].get("topic_key") != web_shots.SCALE_RUNNING_ID
                        and not it["data"].get("topic_key", "").startswith("sc")]
        running_turns = [it for it in items if it["type"] == "turn" and it["data"].get("topic_key") == web_shots.SCALE_RUNNING_ID
                         and it["data"].get("role") == "agent"]
        self.assertEqual(len(projects), web_shots.SCALE_COUNTS["projects"] - 1)
        self.assertEqual(len(topics), web_shots.SCALE_COUNTS["topics"] - 6)
        self.assertEqual(len(butler_turns), web_shots.SCALE_COUNTS["butler_turns"])
        self.assertEqual(len(running_turns), 1)
        self.assertEqual(running_turns[0]["data"]["total_steps"], web_shots.SCALE_COUNTS["running_steps"])
        self.assertEqual(set(web_shots.SCALE_SIZES), {"desktop", "narrow", "phone"})
        self.assertEqual(set(web_shots.SCALE_SWITCHES), {"desktop", "narrow", "phone"})


def found(**counts):
    """一页量到的（PROBE 的返回）：每个探针几处，每处一句"""
    return {"counts": counts, "lists": {probe: [f"{probe} 第 {i} 处" for i in range(n)] for probe, n in counts.items()}}


class PhoneMatrixTest(unittest.TestCase):
    """--stability 第二段，手机矩阵（docs/testing.md 手机矩阵）：量哪些视口和页面、压力夹具长什么样、红灯怎么和基线比"""

    def test_seven_sizes_with_a_keyboard_and_touch(self):
        sizes = {size: (o["viewport"]["width"], o["viewport"]["height"]) for size, o in web_shots.MATRIX_SIZES.items()}
        self.assertEqual(sizes, {"375x667": (375, 667), "390x844": (390, 844), "402x874": (402, 874), "402x768": (402, 768),
                                 "402x432": (402, 432), "430x932": (430, 932), "820x1180": (820, 1180)})
        # 手机几档按手指量（触屏、手机视口），窄电脑外壳按鼠标量
        self.assertEqual({size for size, o in web_shots.MATRIX_SIZES.items() if o.get("has_touch") and o.get("is_mobile")},
                         set(web_shots.MATRIX_SIZES) - {"820x1180"})
        self.assertEqual(web_shots.KEYBOARD, "402x432")
        self.assertEqual(set(web_shots.SAFE_AREAS), set(web_shots.MATRIX_SIZES))
        self.assertEqual(web_shots.SAFE_AREAS["402x874"], (62, 34))
        self.assertIn(web_shots.COLD, web_shots.MATRIX_SIZES)
        self.assertIn(web_shots.LINK, web_shots.MATRIX_SIZES)

    def test_every_route_and_the_open_dialogs_are_measured(self):
        paths = set(web_shots.MATRIX_PAGES.values())
        pid = web_shots.PID
        for path in ("/", "/butler", "/projects", "/topics", "/new", "/schedules", "/memory", f"/projects/{pid}/brief",
                     f"/projects/{pid}/rail", f"/projects/{pid}/memory", "/settings", "/settings/usage?r=7", "/settings/quota",
                     "/settings/workspace?at=devices", "/settings/about"):
            self.assertIn(path, paths)
        self.assertTrue({"usage_cal", "cfg_pop"} <= set(web_shots.MATRIX_OPEN) <= set(web_shots.MATRIX_PAGES))
        self.assertTrue(set(web_shots.CONVERSATIONS) <= set(web_shots.MATRIX_PAGES))
        # 第二段要的数据推在第一段量完之后：第一段的页面和以前一样
        self.assertFalse(set(web_shots.MATRIX_DATA) & set(web_shots.STABLE_DATA))

    def test_eleven_probes(self):
        self.assertEqual(len(web_shots.PROBES), 11)
        for probe in set(web_shots.PROBES) - {"cold-start", "deep-link"}:
            self.assertIn(f"'{probe}'" if "-" in probe else f"{probe}:", web_shots.PROBE)

    def test_the_stress_fixture_has_what_broke_phones(self):
        now = 1_796_000_000.0
        items, launch = web_shots.demo_stress(now)
        by = {}
        for item in items:
            by.setdefault(item["type"], []).append(item)
        project = next(p["data"] for p in by["project"] if p["key"] == web_shots.STRESS_PID)
        self.assertEqual(len(project["title"]), 40)
        lead = next(t["data"] for t in by["topic"] if t["key"] == project["lead_topic_key"])
        self.assertGreater(len(lead["title"]), 40)  # 名字和专项一样长的负责人
        member_turns = [t["data"] for t in by["turn"] if t["data"]["topic_key"] in project["topic_keys"]]
        span = max(t["started_at"] for t in member_turns) - min(t["started_at"] for t in member_turns)
        self.assertGreaterEqual(span, (web_shots.STRESS_DAYS - 2) * 86400)  # 简报的日期条一天一项
        ends = [max(t.get("ended_at", 0) for t in member_turns if t["topic_key"] == key) for key in project["topic_keys"]]
        self.assertEqual(ends.count(now - 120), 2)  # 两个话题同一刻刚做完
        answer = next(t["data"]["body"] for t in by["turn"] if t["key"] == f"{web_shots.STRESS_ANSWER}:2")
        self.assertIn("第30列", answer)
        self.assertIn("](https://example.com/docs/rollback)", answer)
        long = next(t["data"] for t in by["turn"] if t["key"] == f"{web_shots.STRESS_LONG}:2")
        self.assertEqual(len(long["steps"]), web_shots.STRESS_STEPS)
        # 看板「在做」长短标题混在一起：有折两行的长标题、两三个字的短标题，有跑了一个多小时的，在跑的一轮带开始时间（算跑了多久）
        running = [t for t in by["topic"] if t["data"]["tone"] == "running"]
        self.assertGreaterEqual(len(running), 5)
        lengths = [len(t["data"]["title"]) for t in running]
        self.assertGreaterEqual(max(lengths), 30)
        self.assertLessEqual(min(lengths), 4)
        live = {t["data"]["topic_key"]: t["data"] for t in by["turn"] if t["data"]["status"] == "running"}
        self.assertEqual({t["key"] for t in running} - set(live), set())
        self.assertGreaterEqual(max(now - turn["started_at"] for turn in live.values()), 3600)
        # 换配置：话题有 config、能 switch，设置里有它的模型
        topic = next(t["data"] for t in by["topic"] if t["key"] == web_shots.STRESS_ANSWER)
        self.assertIn("switch", topic["actions"])
        self.assertIn(topic["config"]["model"], {m["key"] for m in launch["models"]})

    def test_counts_take_the_worse_theme_and_leave_out_zeros(self):
        results = {("402x874", "dark"): {"brief": found(overflow=2, clipped=0)}, ("402x874", "light"): {"brief": found(overflow=3)},
                   ("402x432", "dark"): {"topic": found(keyboard=1)}}
        counts = web_shots.matrix_counts(results)
        self.assertEqual(counts["overflow"], {"brief@402x874": 3})
        self.assertEqual(counts["clipped"], {})
        self.assertEqual(counts["keyboard"], {"topic@402x432": 1})
        self.assertEqual(set(counts), set(web_shots.PROBES))

    def test_more_than_the_baseline_fails_and_fewer_says_tighten(self):
        known = {"overflow": {"brief@402x874": 2, "board@375x667": 1}, "corner": {"usage_cal@402x874": 1}}
        counts = {probe: {} for probe in web_shots.PROBES}
        counts["overflow"] = {"brief@402x874": 3}
        more, fewer = web_shots.matrix_ratchet(counts, known, {"402x874", "375x667"})
        self.assertEqual(more, [("overflow", "brief@402x874", 3, 2)])
        self.assertEqual(fewer, [("overflow", "board@375x667", 0, 1), ("corner", "usage_cal@402x874", 0, 1)])
        # 这次没量的视口不比
        self.assertEqual(web_shots.matrix_ratchet(counts, known, {"402x874"})[1], [("corner", "usage_cal@402x874", 0, 1)])
        results = {("402x874", "dark"): {"brief": found(overflow=3)}}
        line = web_shots.matrix_problems(results, more)[0]
        self.assertTrue(line.startswith("手机 brief@402x874 越界"), line)
        self.assertIn("3 处，基线 2 处", line)

    def test_the_baseline_names_only_probes_pages_and_sizes_there_are(self):
        known = json.loads(web_shots.PHONE_GOLDEN.read_text(encoding="utf-8"))["lights"]
        self.assertEqual(set(known), set(web_shots.PROBES))
        for rows in known.values():
            for key, n in rows.items():
                page, _, size = key.rpartition("@")
                self.assertIn(page, {*web_shots.MATRIX_PAGES, "cold", "deeplink"}, key)
                self.assertIn(size, web_shots.MATRIX_SIZES, key)
                self.assertGreater(n, 0, key)


class RouteSpy:
    """A Playwright route as static_router sees it: the request's URL, and what was done with it."""
    def __init__(self, url):
        self.request = type("Request", (), {"url": url})()
        self.done = None

    def continue_(self):
        self.done = ("server",)

    def fulfill(self, **how):
        if "path" in how:
            self.done = ("file", Path(how["path"]).name)
        else:
            self.done = ("status", how["status"]) if "status" in how else ("html", how["body"])


class CompareTest(unittest.TestCase):
    """--against (docs/testing.md 改样式不改样子): the older build's files, the same server's API, and what counts as a change."""

    def test_the_older_build_answers_for_the_page_and_the_server_for_the_api(self):
        import tempfile
        with tempfile.TemporaryDirectory() as older:
            older = Path(older).resolve()
            (older / "assets").mkdir()
            (older / "index.html").write_text('<!doctype html><meta name="covey-web-build" content="100">')
            (older / "assets" / "index-old.css").write_text("")
            (older / "manifest.webmanifest").write_text("{}")
            # index.html says it was built when the server's build was: the older page shows no 网页有新版本
            page = ("html", '<!doctype html><meta name="covey-web-build" content="200">')
            serve = web_shots.static_router(older, "200")
            for url, done in (("http://127.0.0.1:1/api/snapshot", ("server",)), ("http://127.0.0.1:1/openapi/sync/upsert", ("server",)),
                              ("http://127.0.0.1:1/healthz", ("server",)), ("http://127.0.0.1:1/assets/index-old.css", ("file", "index-old.css")),
                              ("http://127.0.0.1:1/manifest.webmanifest", ("file", "manifest.webmanifest")),
                              ("http://127.0.0.1:1/topics/abc?x=1", page), ("http://127.0.0.1:1/", page),
                              ("http://127.0.0.1:1/index.html", page),
                              ("http://127.0.0.1:1/assets/index-new.js", ("status", 404)),
                              ("http://127.0.0.1:1/../../etc/passwd", page)):
                route = RouteSpy(url)
                serve(route)
                self.assertEqual(route.done, done, url)

    def test_four_widths_two_computers_and_two_phones(self):
        widths = {name: options["viewport"]["width"] for name, options in web_shots.AGAINST_SIZES.items()}
        self.assertEqual(widths, {"desktop": 1440, "narrow": 1024, "phone": 390, "402x874": 402})
        self.assertTrue(web_shots.AGAINST_SIZES["402x874"]["has_touch"])

    def test_the_same_styles_are_no_change_and_a_different_one_says_which_property(self):
        prints = [["div.cv", "a1"], ["i.dot", "b2"]]
        self.assertEqual(web_shots.style_changes(prints, [list(p) for p in prints], None, None), {})
        changed = web_shots.style_changes(prints, [["div.cv", "a1"], ["i.dot", "c3"]],
                                          lambda at: [{"color": "red", "width": "4px"}] * len(at),
                                          lambda at: [{"color": "blue", "width": "4px"}] * len(at))
        self.assertEqual(changed, {"elements": 1, "first": [{"element": "i.dot", "props": {"color": ["red", "blue"]}}]})

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow")
    def test_an_antialiased_edge_a_step_off_is_no_change_and_more_is(self):
        import tempfile
        from PIL import Image
        with tempfile.TemporaryDirectory() as scratch:
            old, new = Path(scratch) / "old.png", Path(scratch) / "new.png"
            Image.new("RGB", (8, 6), (40, 80, 120)).save(old)
            for color, changed in (((40, 80, 120), None), ((42, 79, 120), None), ((40, 80, 123), 1)):
                image = Image.new("RGB", (8, 6), (40, 80, 120))
                image.putpixel((5, 2), color)
                image.save(new)
                seen = web_shots.picture_change(old, new)
                self.assertEqual(None if seen is None else seen[0], changed, color)
            self.assertEqual(seen[1], (5, 2, 6, 3))

    def test_words_that_moved_say_where(self):
        self.assertIsNone(web_shots.text_change("看板\n刚刚", "看板\n刚刚"))
        self.assertEqual(web_shots.text_change("看板\n最近使用 05:52", "看板\n最近使用 05:53"), ["最近使用 05:52", "最近使用 05:53"])
        self.assertEqual(web_shots.text_change("看板", "看板\n多一行"), ["1 行", "2 行"])

    def test_different_elements_are_a_change_of_the_page_not_of_its_styles(self):
        changed = web_shots.style_changes([["div.cv", "a1"]], [["div.cv", "a1"], ["i.dot", "b2"]], None, None)
        self.assertIn("元素不一样", changed["dom"])
        self.assertEqual(changed["where"], [])


if __name__ == "__main__":
    unittest.main()
