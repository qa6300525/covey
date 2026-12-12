"""docs/ui.md's shared look: core/look.py's table, tone and band colours, cards/ui.py's parts and who stopped a job."""
from __future__ import annotations

import colorsys
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

from covey.cards import board, ui
from covey.cards.elements import walk
from covey.core import jobs, look

REPO = Path(__file__).resolve().parents[1]


class OwnerStoppedTest(unittest.TestCase):
    """core/jobs.py owner_stopped: one reading of who stopped a task (W2-B, shared with W2-C)."""

    def test_who_counts_as_the_owner(self):
        table = [
            ({"cancel_requested_by": "card"}, True), ({"cancel_requested_by": "word"}, True),
            ({"cancel_requested_by": "web"}, True), ({"cancel_requested_by": "project"}, True),
            ({"cancel_requested_by": "recall"}, True), ({"cancel_reason": "butler_stop"}, True),
            ({"cancel_requested_by": "word", "cancel_reason": "butler_stop"}, True),
            ({"never_started": True}, True), ({"merged_into_job_id": "4"}, True),
            ({"cancel_requested_by": "lead"}, False), ({"cancel_requested_by": "guard"}, False),
            ({"cancel_requested_by": "proxy"}, False), ({"status": "failed"}, False), ({"status": "interrupted"}, False),
            ({"status": "timed_out"}, False), ({}, False), (None, False),
        ]
        for record, expected in table:
            self.assertIs(jobs.owner_stopped(record), expected, record)

    def test_a_job_object_reads_the_same(self):
        self.assertTrue(jobs.owner_stopped(type("J", (), {"cancel_requested_by": "word"})()))
        self.assertFalse(jobs.owner_stopped(type("J", (), {"cancel_requested_by": "guard"})()))


RAN = {"timings": {"backend_requested": 1.0}, "execution_status": "cancelled"}


def task(job_id, status="done", **fields):
    """A record of one topic's task numbered ``job_id`` that a backend ran, ending ``status``."""
    return {"job_id": job_id, "status": status, **(RAN if status in ("cancelled", "cancel_requested") else {}), **fields}


class NewestTurnTest(unittest.TestCase):
    """core/jobs.py newest_turn: a topic's newest turn, past the records that are no turn of it."""

    def test_a_merged_supplement_and_a_job_out_of_the_queue_are_passed_over(self):
        waiting = task(7, "waiting_user")
        merged = {"job_id": 8, "status": "cancelled", "merged_into_job_id": 7}
        dropped = {"job_id": 9, "status": "cancelled", "never_started": True, "cancel_requested_by": "card"}
        self.assertIs(jobs.newest_turn([waiting, merged, dropped]), waiting)
        stopped = task(11, "cancelled", cancel_requested_by="card")  # Stopped while it ran: a turn.
        self.assertIs(jobs.newest_turn([waiting, merged, stopped]), stopped)
        launch = {"job_id": 12, "status": "waiting_workspace"}  # A launch card still waiting: the topic's newest.
        self.assertIs(jobs.newest_turn([waiting, launch]), launch)
        self.assertIsNone(jobs.newest_turn([merged, dropped]))
        self.assertIsNone(jobs.newest_turn([]))


class StoppedByOwnerTest(unittest.TestCase):
    """core/jobs.py stopped_by_owner (T990): a topic's latest task, when the owner stopped it himself."""

    def test_the_latest_task_decides_whoever_started_it(self):
        from covey.core import turn_source

        lead = turn_source.stamp(turn_source.LEAD)
        stopped = task(7, "cancelled", cancel_requested_by="card", turn_source=lead)
        self.assertIs(jobs.stopped_by_owner([task(6), stopped]), stopped)  # A lead's hand-on he stopped counts.
        self.assertIsNone(jobs.stopped_by_owner([stopped, task(8)]))  # It ran again since.
        self.assertIsNone(jobs.stopped_by_owner([task(6), task(7, "cancelled", cancel_requested_by="lead")]))
        self.assertIsNone(jobs.stopped_by_owner([task(7, "cancelled", cancel_requested_by="guard")]))
        self.assertIsNone(jobs.stopped_by_owner([task(7, "cancelled")]))  # The Bridge's own: a timeout, an interruption.
        self.assertIsNone(jobs.stopped_by_owner([task(7, "failed")]))
        self.assertIsNone(jobs.stopped_by_owner([]))
        butler = task(7, "cancelled", cancel_reason="butler_stop")
        self.assertIs(jobs.stopped_by_owner([butler]), butler)
        going = task(9, "cancel_requested", cancel_requested_by="web")
        self.assertIs(jobs.stopped_by_owner([task(6), going]), going)  # Being stopped: his already.
        self.assertIsNone(jobs.stopped_by_owner([task(6), {"job_id": 9, "status": "running"}]))

    def test_a_task_that_never_ran_counts_only_when_it_says_who_took_it_out_of_the_queue(self):
        queued = {"job_id": 8, "status": "cancelled", "never_started": True, "cancel_requested_by": "card"}
        self.assertIs(jobs.stopped_by_owner([task(6), queued]), queued)
        self.assertIsNone(jobs.stopped_by_owner([task(6), {**queued, "cancel_requested_by": "lead"}]))
        # A launch card closed, an older record of a queued one (nobody named), a supplement merged into a running task:
        # none is the topic's task, the one before decides.
        for other in ({"job_id": 8, "status": "cancelled", "never_started": True},
                      {"job_id": 8, "status": "cancelled", "merged_into_job_id": "6", "never_started": True}):
            self.assertIsNone(jobs.stopped_by_owner([task(6), other]), other)
            stopped = task(6, "cancelled", cancel_requested_by="card")
            self.assertIs(jobs.stopped_by_owner([stopped, other]), stopped, other)


class TableTest(unittest.TestCase):
    def test_the_board_states_read_as_the_table(self):
        """The 看板's five states (cards/board.py LOOKS) are the table's words and colours, so it moves here unchanged."""
        for key, (word, color, tint) in board.LOOKS.items():
            self.assertEqual((look.STATES[key].word, look.STATES[key].color, look.STATES[key].tint), (word, color, tint), key)

    def test_retired_words_are_not_the_words(self):
        words = {found.word for found in look.STATES.values()}
        for key, old in look.RETIRED.items():
            self.assertIn(key, set(look.STATES) | {"revisit"}, key)  # "revisit": rows of 到点回来看, not a state
            self.assertFalse(words & set(old), key)

    def test_pressing_names_states(self):
        self.assertTrue(set(look.PRESSING) <= set(look.STATES))

    def test_export_is_json_of_the_table(self):
        out = subprocess.run([sys.executable, "-B", str(REPO / "scripts" / "export_look.py")], capture_output=True,
                             text=True, check=True, timeout=60)
        data = json.loads(out.stdout)
        self.assertEqual(data, json.loads(json.dumps(look.export())))
        self.assertEqual(data["states"]["result"]["heading"], "有结果没看")
        self.assertEqual(data["states"]["stopped"]["word"], "停住了")
        # The retired words go out with it: the web page's test reads them from look.json, not from a copy of its own.
        self.assertEqual(data["retired"], {key: list(words) for key, words in look.RETIRED.items()})

    def test_web_copy_is_the_export(self):
        """web/client/src/cv/look.json is this export, re-run when core/look.py changes (scripts/export_look.py --out)."""
        copy = REPO / "web" / "client" / "src" / "cv" / "look.json"
        if not copy.exists():
            self.skipTest("no web/ in this tree")
        self.assertEqual(json.loads(copy.read_text(encoding="utf-8")), json.loads(json.dumps(look.export())),
                         "web/client/src/cv/look.json is stale: python3 -B scripts/export_look.py --out web/client/src/cv/look.json")


class RecommendedMarkTest(unittest.TestCase):
    """G9: an option's 推荐 mark is read with one pattern, look.RECOMMENDED_MARK; no module writes its own."""

    # (path, a piece of the literal, why it is not the mark)
    OTHERS = (
        ("covey/core/look.py", "", "the pattern itself"),
        ("covey/app/questions/question_dedup.py", "按推荐", "the owner's words 按推荐 in an answer, not an option's mark"),
        ("covey/core/menu_choice.py", "推荐", "the 推荐 · of a thinking budget in the settings"),
        ("covey/app/memory/memory_weekly.py", "（推荐）", "_NOT_HIS: a line that is an option's words is not the owner's (a match, not a strip)"),
        ("covey/core/question_gate.py", "推荐|建议", "PLAN_PARTS: a plan's 推荐做法 said in a reply, not an option's mark"),
    )

    def test_one_pattern(self):
        import ast
        repo = Path(__file__).resolve().parent.parent
        found, used = [], set()
        for path in sorted([*(repo / "covey").rglob("*.py"), *(repo / "scripts").glob("*.py")]):
            relative = path.relative_to(repo).as_posix()
            if relative in ("scripts/question_stats.py", "scripts/owner_metrics.py"):
                continue  # Copies the tests compare with the core's (tests/test_question_stats.py, tests/test_owner_metrics.py).
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in ("compile", "sub", "search", "match", "findall", "fullmatch", "replace")):
                    continue
                for arg in node.args[:1]:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and re.search("推荐|recommended", arg.value, re.I):
                        kept = [entry for entry in self.OTHERS if entry[0] == relative and entry[1] in arg.value]
                        if kept:
                            used.update(entry[:2] for entry in kept)
                        else:
                            found.append(f"{relative}:{node.lineno}: {arg.value[:40]!r}")
        self.assertEqual(found, [], "read an option's 推荐 mark with covey/core/look.py RECOMMENDED_MARK or strip_recommended")
        self.assertEqual({entry[:2] for entry in self.OTHERS}, used, "an OTHERS entry matches nothing any more: remove it")

    def test_the_mark_and_not_its_lookalikes(self):
        for label in ("A（推荐）", "A (Recommended)", "A （ 推荐 ）", "Default (recommended)", "A（推荐）：理由"):
            self.assertIsNotNone(look.RECOMMENDED_MARK.search(label), label)
        for label in ("不推荐", "A（不推荐）", "推荐方案 A", "A（推荐方案）", "推荐：A"):
            self.assertIsNone(look.RECOMMENDED_MARK.search(label), label)
        self.assertEqual(look.strip_recommended("A（推荐）：理由"), "A：理由")


class ToneTest(unittest.TestCase):
    def test_statuses(self):
        cases = [("waiting_user", {}, "waiting"), ("waiting_workspace", {}, "waiting"), ("queued", {}, "queued"),
                 ("running", {}, "running"), ("running", {"stuck": True}, "stuck"), ("cancel_requested", {}, "running"),
                 ("done", {}, "result"), ("done", {"seen": True}, "done"), ("continued", {}, "result"),
                 ("failed", {}, "stopped"), ("interrupted", {}, "stopped"), ("cancelled", {}, "stopped"),
                 ("cancelled", {"chosen": False}, "stopped"), ("cancelled", {"chosen": True}, "cancelled"),
                 ("strange", {}, "idle"), ("", {}, "idle")]
        for status, kw, want in cases:
            self.assertEqual(look.tone(status, **kw), want, (status, kw))

    def test_who_stopped(self):
        """The owner's own stops and a project lead's are 已停止 (CHOSEN_STOPS: the lead stopped it on purpose and said why, so
        nothing asks for the owner); a group member's (A2), the guard's and 代答's are 停住了, as an unknown one is."""
        for by, want in (("card", "cancelled"), ("word", "cancelled"), ("web", "cancelled"), ("project", "cancelled"),
                         (jobs.RECALLED, "cancelled"), (jobs.MEMBER, "stopped"),
                         ("lead", "cancelled"), ("guard", "stopped"), ("proxy", "stopped"), ("", "stopped")):
            record = {"status": "cancelled", "cancel_requested_by": by}
            self.assertEqual(look.record_tone(record), want, by)
        self.assertLessEqual(look.OWNER_STOPS, jobs.STOP_SOURCES)
        self.assertEqual(look.record_tone({"status": "cancelled", "never_started": True}), "cancelled")
        self.assertEqual(look.record_tone({"status": "cancelled", "merged_into_job_id": 3}), "cancelled")
        self.assertEqual(look.record_tone({"status": "cancelled", "never_started": True, "cancel_requested_by": "lead"}),
                         "cancelled")
        self.assertLessEqual(look.CHOSEN_STOPS, jobs.STOP_SOURCES)
        self.assertFalse(jobs.owner_stopped({"cancel_requested_by": "lead"}))  # Still not his: his stop alone goes unrelayed.
        self.assertEqual(look.record_tone({"status": "cancelled", "never_started": True, "cancel_requested_by": jobs.MEMBER,
                                           "cancel_requested_by_id": "ou_member"}), "stopped")

    def test_a_stop_says_who_and_why_and_a_failure_after_its_reply_is_no_stop(self):
        """The status line and the 看板's line of a stop say the why it gave (core/jobs.py cancel_why); a failed turn whose
        saved reply reached its topic (core/failure.py: no failure to tell) was said to be 被停止了 by nobody."""
        from covey.core import board_read, turn_words
        self.assertEqual(turn_words.stop_line("lead", " 和 T12 重了。 "), "负责人停下了这一轮：和 T12 重了")
        self.assertEqual(turn_words.stop_line("lead"), "负责人停下了这一轮")
        self.assertEqual(turn_words.stop_line("card", "不要了"), "你停下了这一轮：不要了")
        self.assertEqual(board_read.ended_line({"status": "cancelled", "cancel_requested_by": "lead", "cancel_why": "和 T12 重了",
                                                "phase": "写测试"}), "负责人停下了它：和 T12 重了；停在：写测试")
        sent = {"status": "failed", "result_retry_policy": "saved_delivery_only", "verified_reply_authorized": True,
                "verified_reply_state": "authorized", "delivery_ok": True, "phase": "审查完成，结论不放行"}
        self.assertEqual(board_read.ended_line(sent), "这一轮没正常收尾，已保存的回复已送到话题；停在：审查完成，结论不放行")

    def test_a_group_members_stop_is_no_owners_stop_anywhere(self):
        """A2: a group member's click (MEMBER) is not the owner's stop for any reader of core/jobs.py owner_stopped; a record of
        an older release's task runner (his click and a member's alike "card", no ``cancel_requested_by_id``) reads as before."""
        member = {"status": "cancelled", "job_id": 2, "cancel_requested_by": jobs.MEMBER, "cancel_requested_by_id": "ou_member"}
        older = {"status": "cancelled", "job_id": 2, "cancel_requested_by": "card"}
        self.assertIn(jobs.MEMBER, jobs.STOP_SOURCES)
        self.assertNotIn(jobs.MEMBER, look.OWNER_STOPS)
        self.assertFalse(jobs.owner_stopped(member))
        self.assertIsNone(jobs.stopped_by_owner([member]))
        self.assertTrue(jobs.owner_stopped(older))
        self.assertIs(jobs.stopped_by_owner([older]), older)

    def test_pressing(self):
        self.assertEqual(look.pressing({"running": 3, "result": 1, "stopped": 1}), "stopped")
        self.assertEqual(look.pressing(["running", "waiting"]), "waiting")
        self.assertEqual(look.pressing({"done": 4, "queued": 1}), None)
        self.assertEqual(look.pressing({}), None)

    def test_band_steps_are_too_fine_to_see(self):
        """The owner, 2026-11-19: stripes of 3% showed; 1% did not. Each row lighter than the one above, by at most 1%,
        never under the floor; dark mode stronger; every colour has both modes."""
        colors = look.band_colors()
        alphas = [float(re.search(r",([0-9.]+)\)$", colors[f"band-{n}"]["light_mode"]).group(1))
                  for n in range(look.BAND["rows"])]
        for upper, lower in zip(alphas, alphas[1:]):
            self.assertTrue(0 <= upper - lower <= 0.0101, alphas)
        self.assertGreaterEqual(min(alphas), look.BAND["floor"])
        for name, value in colors.items():
            self.assertEqual(set(value), {"light_mode", "dark_mode"}, name)


class StopSourceTest(unittest.TestCase):
    def test_the_click_value_keeps_a_known_source_only(self):
        value = {"kind": jobs.JOB_STOP_ACTION_KIND, "job_id": "7", "message_id": "om_1"}
        self.assertNotIn("by", jobs.parse_job_stop_action_value(value))
        self.assertEqual(jobs.parse_job_stop_action_value({**value, "by": "web"})["by"], "web")
        self.assertNotIn("by", jobs.parse_job_stop_action_value({**value, "by": "somebody"}))

    def test_each_stop_names_its_source(self):
        """Each way a job is stopped other than its card's button says who: core/look.py tells the owner's apart."""
        sources = {"app/butler/butler_tracks.py": '"by": "word"', "app/web/web_ops.py": '"by": "web"', "app/proxy/proxy.py": '"by": "proxy"',
                   "app/project/project_tools.py": 'by="lead"', "app/project/project_loop.py": 'by="guard"',
                   "app/project/project_clicks.py": 'by="project"', "app/clicks/task_controls.py": 'action.get("by") in STOP_SOURCES',
                   "app/steer/source_watch.py": "by=RECALLED"}
        for path, needle in sources.items():
            self.assertIn(needle, (REPO / "covey" / path).read_text(encoding="utf-8"), path)


class PartsTest(unittest.TestCase):
    def test_band_is_rows_a_step_lighter_inside_one_line(self):
        band = ui.conclusion_band("要你处理", ui.number(2, "件事"), "T531 等你选风格", below=ui.seg_bar({"waiting": 1}),
                                  url="https://x/y")
        self.assertEqual((band["border_color"], band["has_border"]), ("band-line", True))
        self.assertNotIn("background_style", band)  # One line, no ring around it (the owner: no blur at the edge).
        self.assertEqual([row["background_style"] for row in band["elements"]], ["band-0", "band-1", "band-2", "band-3"])
        self.assertEqual(len(band["elements"][3]["elements"]), 2)  # The segment bar and its legend: one row.
        self.assertEqual(band["behaviors"][0]["default_url"], "https://x/y")
        self.assertFalse([element for _, _, element in walk([band]) if element.get("tag") == "img"])
        short = ui.conclusion_band("要你处理", "暂无待处理")
        self.assertEqual(len(short["elements"]), 2)
        self.assertTrue(short["elements"][1]["padding"].endswith(f"{ui.EDGE} {ui.SIDE}"))

    def test_styled_names_every_colour_the_band_uses(self):
        card = ui.styled({"schema": "2.0", "config": {"style": {"color": {"mine": {"light_mode": "rgba(0,0,0,1)",
                                                                                     "dark_mode": "rgba(0,0,0,1)"}}}},
                          "body": {"elements": [ui.conclusion_band("看板", "2 件事", "x", below=[ui.todo_bar("y")])]}})
        named = card["config"]["style"]["color"]
        self.assertIn("mine", named)
        used = {element.get(key) for _, _, element in walk(card["body"]["elements"])
                for key in ("background_style", "border_color")} - {None, "bg-white"}
        self.assertTrue(used <= set(named), used - set(named))

    def test_seg_bar_is_as_long_as_its_counts(self):
        bar, legend = ui.seg_bar({"waiting": 1, "stopped": 1, "result": 1, "running": 3})
        self.assertEqual(bar["content"].count(ui.SEG_CHAR), ui.SEG_WIDTH)
        self.assertEqual(bar["content"].count(ui.SEG_CHAR * 12), 1)  # 3 of 6: half of it.
        self.assertIn("1 停住了", legend["content"])
        self.assertEqual(ui.seg_bar({"waiting": 0}), [])

    def test_row_escapes_what_it_is_given(self):
        row = ui.topic_row("stopped", "T526 a*b", "测试没过 <x>", ["23:10 停住"], url="https://x/y")
        text = json.dumps(row, ensure_ascii=False)
        self.assertNotIn("a*b", text)
        self.assertNotIn("<x>", text)
        self.assertIn("停住了", text)
        self.assertEqual(row["behaviors"][0]["default_url"], "https://x/y")


    def test_receipt_is_one_grey_line_and_a_problem_stays(self):
        self.assertEqual(ui.receipt("✓ 已停用"), {"tag": "markdown", "text_size": "notation",
                                                 "content": "<font color='grey'>已停用</font>"})
        self.assertEqual(ui.receipt("⚠️ 没有保存")["content"], f"{ui.dot('stopped')} 没有保存")
        self.assertNotIn("text_size", ui.receipt("⚠️ 没有保存"))


def buttons_of(card):
    """The callback values of every button in ``card``."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("tag") == "button":
                found.extend(b.get("value") for b in node.get("behaviors") or () if b.get("type") == "callback")
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(card)
    return found


class BoardTest(unittest.TestCase):
    def test_a_stop_is_grouped_by_who_stopped_it(self):
        """The 看板: a stop that asks for the owner is 停住了, a chosen one 已停止 in the fold; a row without ``tone`` reads as before."""
        done = [{"topic": "a", "status": "cancelled", "tone": "stopped"},
                {"topic": "b", "status": "cancelled", "tone": "cancelled"},
                {"topic": "c", "status": "cancelled"}, {"topic": "d", "status": "done", "tone": "result"},
                {"topic": "e", "status": "done", "seen": True}]
        found = board.groups({"done": done})
        self.assertEqual({key: [row["topic"] for row in rows] for key, rows in found.items() if rows},
                         {"stopped": ["a", "c"], "cancelled": ["b"], "result": ["d"], "seen": ["e"]})
        card = json.dumps(board.board_card({"done": done, "waiting": [], "running": [{"topic": "f", "stuck": True}]}),
                          ensure_ascii=False)
        self.assertIn("做完 1 个 · 已停止 1 个", card)
        # 要你处理: the two stopped and the one that may be stuck; the band leads with 停住了, the most pressing there is.
        self.assertIn("**3**</font> **件事**", card)
        self.assertIn("先看：停住了", card)

    def test_the_title_bar_counts_as_the_band_and_rows_open_what_they_say(self):
        """看板走查 4, 5, 11: the title bar's tags count as the band (one that may be stuck is not also 在做); a folded row
        is a link; a row without a link says why."""
        view = {"done": [{"topic": "s", "label": "T2", "status": "done", "tone": "done", "url": "https://x/2"}],
                "waiting": [], "running": [{"topic": "r", "stuck": True, "url": "https://x/r", "card": "om_r"},
                                           {"topic": "q", "label": "T3"}]}
        card = board.board_card(view)
        self.assertEqual([tag["text"]["content"] for tag in card["header"]["text_tag_list"]], ["1 可能卡住", "1 在做"])
        text = json.dumps(card, ensure_ascii=False)
        self.assertIn("[T2](https://x/2)", text)
        self.assertIn(board.NO_LINK, text)
        self.assertIn("去任务卡", text)  # The one that may be stuck.

    def test_what_may_be_stuck_comes_right_after_what_stopped(self):
        """B4 (T647): 可能卡住 is a group of its own right after 停住了 (docs/ui.md 5.1), not the end of 在做. What asks for him is
        listed whoever's it is (a live project's topic that stopped or may be stuck too); its other topics are not."""
        view = {"waiting": [], "stale": [],
                "running": [{"topic": "r", "label": "T2", "title": "在跑"},
                            {"topic": "s", "label": "T3", "title": "卡住", "stuck": True, "card": "om_s", "url": "https://x/s"},
                            {"topic": "m", "label": "T5", "title": "专项里卡住", "stuck": True},
                            {"topic": "n", "label": "T6", "title": "专项里在跑"}],
                "done": [{"topic": "f", "label": "T1", "status": "failed", "tone": "stopped"},
                         {"topic": "p", "label": "T7", "status": "failed", "tone": "stopped"},
                         {"topic": "d", "label": "T4", "status": "done", "tone": "result"}],
                "projects": [{"name": "迁库", "topics": ["m", "n", "p"], "running": 1, "stuck": 1, "stopped": 1}]}
        card = board.board_card(view)
        headings = [element["content"].split("**")[1] for element in card["body"]["elements"]
                    if element.get("tag") == "markdown" and element.get("icon")]
        self.assertEqual(headings, ["停住了", "可能卡住", "专项", "有结果没看", "在做"])
        text = json.dumps(card, ensure_ascii=False)
        for number, title in (("T1", ""), ("T7", ""), ("T3", "**卡住**"), ("T5", "**专项里卡住**"), ("T2", "**在跑**")):
            self.assertIn(f"<font color='white'>**{number}**</font>", text)  # Its badge (cards/ui.py topic_row, T657 B6).
            self.assertIn(title, text)
        self.assertNotIn("T6", text)  # A live project's topic at work: its block counts it.
        self.assertIn("1 个停住了、1 个可能卡住、1 个在做", text)
        self.assertEqual([tag["text"]["content"] for tag in card["header"]["text_tag_list"]], ["2 停住了", "2 可能卡住", "1 在做"])
        self.assertIn("**4**</font> **件事**", text)

    def test_a_project_a_guard_paused_asks_for_him_and_one_he_stopped_does_not(self):
        """P0-3 (T647): 停住了 and why in red, counted among 要你处理 and led with when nothing else asks (its 继续 is on the pause
        card: the 看板's row buttons are gone); the owner's own stop is 已停止, background; a folded one 收起."""
        view = {"projects": [{"id": "a1b2c3d4e5f6", "name": "迁库", "topics": [], "halted": "token 用完了", "url": "https://x/p"},
                             {"id": "b2c3d4e5f6a7", "name": "周报", "topics": [], "cancelled": True},
                             {"id": "c3d4e5f6a7b8", "name": "旧的", "topics": [], "folded": True}]}
        card = board.board_card(view)
        text = json.dumps(card, ensure_ascii=False)
        self.assertIn("**1**</font> **件事**", text)
        self.assertIn("先看：停住了 · 专项「迁库」", text)
        self.assertIn("<font color='red'>**停住了**</font><font color='grey'> · token 用完了</font>", text)
        self.assertIn("<font color='grey'>**已停止**</font>", text)
        go = [button for button in buttons_of(card) if button.get("kind") == board.PROJECT_GO_KIND]
        self.assertEqual(go, [])
        self.assertEqual([tag["text"]["content"] for tag in card["header"]["text_tag_list"]], ["1 停住了"])
        self.assertIn("旧的", text)
        self.assertIn("收起", text)

    def test_a_crowded_board_fits_what_cardkit_takes_and_still_counts_everything(self):
        """P0-10 (T647): with every group full (50 projects on, folded ones piling up), the card shows fewer rows a group
        (board.FIT_SHOWN) until CardKit takes it (cards/elements.py CARD_NODES, CARD_BYTES); the band counts them all."""
        from covey.cards.elements import CARD_BYTES, CARD_NODES, element_count, json_size
        long = "很长的标题" * 6

        def rows(prefix, count, **fields):
            return [{"topic": f"{prefix}{n}", "label": f"T{n}", "title": long, "url": f"https://x/{prefix}{n}",
                     "card": f"om_{prefix}{n}", "line": "现在：" + long, "meta": ["3/7 步", "2 分钟前有动静"], **fields}
                    for n in range(count)]
        view = {"waiting": rows("w", 12), "stale": rows("s", 5), "dismissable": True, "can_dismiss": True,
                "running": rows("r", 12) + rows("k", 12, stuck=True),
                "done": rows("f", 12, status="failed", tone="stopped") + rows("d", 12, status="done", tone="result")
                + rows("c", 20, status="cancelled", tone="cancelled", state="已停止"),
                "revisits": [{"topic": f"v{n}", "label": f"T{n}", "title": long, "at": "15:30", "look": long, "set_at": n}
                             for n in range(12)],
                "projects": [{"id": f"{n:012x}", "name": long, "goal": long, "topics": [], "waiting": 1, "running": 2,
                              **({"halted": "很久没有动静"} if n % 5 == 0 else {})} for n in range(50)]
                + [{"id": f"f{n:011x}", "name": long, "topics": [], "folded": True} for n in range(60)],
                "pending": [{"id": f"p{n}", "name": long, "goal": long, "rows": rows("pr", 3)} for n in range(12)],
                "tidy": {}, "stamp": "20:59"}
        card = board.board_card(view)
        self.assertLessEqual(element_count(card), CARD_NODES)
        self.assertLessEqual(json_size(card), CARD_BYTES)
        text = json.dumps(card, ensure_ascii=False)
        # 等你 29 (12, the 5 old and the 12 proposals: T657 B3), 停住了 12 and the 10 projects a guard paused, 可能卡住 12.
        self.assertIn("**63**</font> **件事**", text)
        self.assertEqual([tag["text"]["content"] for tag in card["header"]["text_tag_list"]], ["29 等你", "22 停住了", "12 可能卡住"])
        self.assertIn("另有", text)  # What is left out is said in one line.
        # A board that fits is drawn whole as before: every row. (A row with its T number's badge, T657 B6, costs more than
        # one without: two groups of SHOWN rows this long no longer fit, two of six do.)
        few = {"waiting": rows("w", 6), "running": rows("k", 6, stuck=True), "done": [], "stale": []}
        drawn = json.dumps(board.board_card(few), ensure_ascii=False)
        self.assertNotIn("另有", drawn)
        self.assertEqual(drawn.count("去任务卡"), 6)
        full = {"waiting": rows("w", board.SHOWN), "running": rows("k", board.SHOWN, stuck=True), "done": [], "stale": []}
        drawn = board.board_card(full)
        self.assertLessEqual(element_count(drawn), CARD_NODES)
        self.assertLessEqual(json_size(drawn), CARD_BYTES)
        self.assertIn("另有", json.dumps(drawn, ensure_ascii=False))  # Fewer a group, the rest one line.

    def test_a_goal_in_paragraphs_is_one_line_on_the_board(self):
        """T545's dark screenshot (2026-11-19): a goal with blank lines read \\n\\n on the 看板."""
        card = json.dumps(board.board_card({"projects": [{"name": "Covey", "goal": "收进专项。\n\n目标：\n1. 定稿"}]}),
                          ensure_ascii=False)
        self.assertIn("目标：收进专项。 目标： 1&#46; 定稿", card)
        self.assertNotIn("\\\\n", card)

    def test_wait_words_are_whole_minutes(self):
        from covey.core.turn_words import wait_words
        self.assertEqual([wait_words(s) for s in (30, 2728, 7500, 2 * 86400 + 7300)],
                         ["不到 1 分钟", "45 分钟", "2 小时 5 分钟", "2 天 2 小时"])

    def test_the_band_says_all_is_in_hand_when_nothing_asks(self):
        card = json.dumps(board.board_card({"done": [{"topic": "d", "status": "done", "tone": "result", "label": "T1"}]}),
                          ensure_ascii=False)
        self.assertIn("**暂无待处理**", card)
        self.assertIn("1 有结果", card)

    def test_an_empty_card_tells_a_first_use_from_a_record_from_a_clear_board(self):
        """T604 #53: 暂无待处理 only for a board that is clear now; the others say what they are."""
        first = board.board_card({"first_use": True})
        text = json.dumps(first, ensure_ascii=False)
        self.assertIn("**还没有话题**", text)
        self.assertIn("第一个话题从这里开始", text)
        self.assertNotIn("暂无待处理", text)
        self.assertEqual([tag["text"]["content"] for tag in first["header"]["text_tag_list"]], ["还没有话题"])
        # A first use with something listed (or a project) is not one.
        self.assertIn("**暂无待处理**", json.dumps(board.board_card({"first_use": True, "running": [{"label": "T1"}]}), ensure_ascii=False))
        old = {"at": 1000.0, "stamp": "10:05"}
        self.assertIn("**暂无待处理**", json.dumps(board.board_card(old), ensure_ascii=False))  # Not told the time: as before.
        self.assertIn("**暂无待处理**", json.dumps(board.board_card(old, 1000.0 + board.SNAPSHOT_AGE), ensure_ascii=False))
        later = json.dumps(board.board_card(old, 1000.0 + board.SNAPSHOT_AGE + 1), ensure_ascii=False)
        self.assertIn("**10:05 时没有等你的事**", later)
        self.assertIn("这是 10:05 的记录，不是现在的；点刷新看现在的", later)
        self.assertNotIn("暂无待处理", later)


if __name__ == "__main__":
    unittest.main()


class ColourRulesTest(unittest.TestCase):
    """docs/ui.md 2.2 (T604 #50), over every card sample the golden file has, as the builders draw them now
    (tests/test_card_golden.py render): orange says 等你 (and what waits for the owner's choice) and 可能卡住 alone; no red
    text sits on a red ground, there being no red ground at all."""

    FONT = re.compile(r"<font color='(orange|red)'>(.*?)</font>")
    TAG = re.compile(r"<text_tag color='(orange|red)'>(.*?)</text_tag>")
    # What orange may say: the two states (with their count), a group or a choice waiting for the owner, the state's dot and
    # segment of the 看板's bar, a 要你做 bar's label (cards/ui.py todo_bar), and the icons of those states.
    ORANGE_WORDS = re.compile(r"^\**(\d+ )?(等你|可能卡住|等你确认|要你确认)\**$|^\d+ 条建议$|^\d+ 个匹配$|^●$|^━+$|^\*\*要\S{1,3}\*\*$")
    ORANGE_ICONS = {"time_outlined", "warning_outlined", "chat_outlined"}

    @classmethod
    def setUpClass(cls):
        from test_card_golden import render

        cls.samples = json.loads(json.dumps(render(), ensure_ascii=False))

    def uses(self):
        samples = self.samples
        found = []

        def visit(node, sample):
            if isinstance(node, dict):
                if node.get("tag") == "text_tag" and node.get("color") in ("orange", "red"):
                    found.append((sample, node["color"], "words", str((node.get("text") or {}).get("content"))))
                if node.get("tag") == "standard_icon" and node.get("color") in ("orange", "red"):
                    found.append((sample, node["color"], "icon", str(node.get("token"))))
                if str(node.get("background_style") or "").startswith(("orange", "red", "carmine")) or \
                        str(node.get("template") or "") in ("orange", "red", "carmine"):
                    found.append((sample, "ground", "ground", str(node.get("background_style") or node.get("template"))))
                for value in node.values():
                    if isinstance(value, str):
                        found.extend((sample, color, "words", text) for color, text in
                                     self.FONT.findall(value) + self.TAG.findall(value))
                    else:
                        visit(value, sample)
            elif isinstance(node, list):
                for value in node:
                    visit(value, sample)
        for sample, card in samples.items():
            visit(card, sample)
        return found

    def test_orange_says_waiting_or_maybe_stuck_alone(self):
        off = [(sample, kind, text) for sample, color, kind, text in self.uses() if color == "orange" and not (
            self.ORANGE_WORDS.match(text) if kind == "words" else text in self.ORANGE_ICONS)]
        self.assertEqual(off, [])

    def test_no_red_ground_so_no_red_text_on_one(self):
        self.assertEqual([use for use in self.uses() if use[1] == "ground"], [])

    def test_the_cards_it_was_said_by_say_it_so(self):
        from covey.cards import proxy_panel, status_card, workspace_manager
        from covey.cards.project_card import ask_card

        head = ask_card("迁库", "62 分钟没有进展", project_id="p", lead_topic="t")["header"]
        self.assertEqual((head["text_tag_list"][0]["text"]["content"], head["text_tag_list"][0]["color"]), ("停住了", "red"))
        self.assertIn("<text_tag color='blue'>处理中 2</text_tag>", proxy_panel.state_tags(0, 0, 2))
        self.assertEqual(workspace_manager.tag_words({"name": "w", "state": None}, "d"), [("未确认", "neutral")])
        self.assertIn("color='orange'>等你<", status_card.status_tag("等你"))
        self.assertIn("color='red'>停住了<", status_card.status_tag("停住了"))


class TokensTest(unittest.TestCase):
    """core/tokens.py, the one table of the web page's colours and scales: 方案 A v2's pairs read at WCAG AA in both themes,
    the topics' soft tints keep their hue and read, look.py's web colours are the ones tokens.css gives the page, and the
    generated tokens.css is this table."""

    @staticmethod
    def pair(name):
        from covey.core import tokens

        return {key: value for _, row in tokens.ui_groups() for key, value in row.items()}[name]

    def test_every_token_has_a_light_and_a_dark_value(self):
        from covey.core import tokens

        for note, row in tokens.ui_groups():
            for name, value in row.items():
                with self.subTest(name=name):
                    self.assertTrue(name.startswith("--ui-") and note, name)
                    self.assertEqual(len(value), 2)
                    self.assertTrue(all(value), name)

    def test_words_read_on_every_ground_they_sit_on(self):
        from covey.core import tokens

        pairs = [(ink, ground) for ink in ("--ui-ink", "--ui-ink-2", "--ui-ink-3", "--ui-brand-ink")
                 for ground in ("--ui-page", "--ui-canvas", "--ui-surface", "--ui-inset")]
        pairs += [("--ui-placeholder", "--ui-field"), ("--ui-placeholder", "--ui-surface"), ("--ui-brand-fg", "--ui-brand"),
                  ("--ui-danger-fg", "--ui-danger-bg"), ("--ui-pri-fg", "--ui-pri-bg")]
        pairs += [(f"--ui-{tone}-ink", ground) for tone in ("ok", "warn", "err") for ground in (f"--ui-{tone}-tint", "--ui-surface")]
        for ink, ground in pairs:
            for side, theme in ((0, "light"), (1, "dark")):
                with self.subTest(ink=ink, ground=ground, theme=theme):
                    self.assertGreaterEqual(tokens.contrast(self.pair(ink)[side], self.pair(ground)[side]), tokens.AA)

    def test_the_soft_t_numbers_read_and_keep_their_topic(self):
        from covey.core import tokens

        tints = tokens.topic_tints()
        self.assertEqual(len(tints), 2 * len(tokens.TOPIC_COLORS))
        for i, color in enumerate(tokens.TOPIC_COLORS):
            for side, theme in ((0, "light"), (1, "dark")):
                with self.subTest(topic=i, theme=theme):
                    fg, bg = tints[f"--ui-tid-{i}-fg"][side], tints[f"--ui-tid-{i}-bg"][side]
                    self.assertGreaterEqual(tokens.contrast(fg, bg), tokens.AA)
                    # The wash and the words keep the topic's own hue (the slate one has next to none to keep).
                    hue = colorsys.rgb_to_hls(*tokens._rgb(color))
                    if hue[2] > 0.4:
                        for shade in (bg, fg):
                            got = colorsys.rgb_to_hls(*tokens._rgb(shade))[0]
                            self.assertLess(min(abs(got - hue[0]), 1 - abs(got - hue[0])) * 360, 30, shade)
        self.assertEqual(look.TOPIC_COLORS, tokens.TOPIC_COLORS)

    def test_look_says_the_colours_the_page_draws(self):
        from covey.core import tokens

        dark = {key: value for _, row in tokens.LEGACY_DARK for key, value in row.items()}
        self.assertEqual(look.STATES["waiting"].web, dark["--st-waiting"])
        self.assertEqual(look.STATES["stopped"].web, dark["--st-stopped"])
        self.assertEqual(look.PROJECT.web, dark["--t3"], "--st-project is var(--t3), followed")
        self.assertEqual(look.BRAND["web"], dark["--a1"])
        self.assertFalse(hasattr(look, "WEB"), "the 夜航 neutrals are gone: nothing outside .cv read them")
        self.assertNotIn("web", look.export())

    def test_tokens_css_is_the_table(self):
        """web/client/src/cv/tokens.css is generated from look.export()["tokens"] (web/scripts/gen-look.mjs): every token
        of the table is in it with its value, under the same selector, and nothing else is."""
        from covey.core import tokens

        css = REPO / "web" / "client" / "src" / "cv" / "tokens.css"
        if not css.is_file():
            self.skipTest("no web/ in this tree")
        found, selector = set(), None
        for line in css.read_text(encoding="utf-8").splitlines():
            head = re.match(r"\s{2}(\S.*?)\s*\{$", line) or re.match(r"\s{2}(\S.*,)$", line)
            if head and not line.lstrip().startswith("@"):
                selector = head.group(1) if selector is None or not selector.endswith(",") else f"{selector} {head.group(1)}"
                continue
            decl = re.match(r"\s{4}(--[\w-]+): (.*);$", line)
            if decl:
                found.add((selector, decl.group(1), decl.group(2)))
            elif line.strip() == "}":
                selector = None
        want = {(block["selector"], name, value) for block in tokens.sheet() for group in block["groups"]
                for name, value in group["values"].items()}
        self.assertEqual(found, want)
