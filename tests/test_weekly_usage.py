"""本周用量 (app/weekly_usage.py, cards/weekly_usage.py): which job records count, how their tokens add up,
and the card the bot menu's 本周用量 sends to the owner's private chat."""
from __future__ import annotations

import datetime
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support.records import write_job
from support.world import UnifiedCase
from covey.app import weekly_usage
from covey.app.bot_menu import PANELS
from covey.app.weekly_usage import HISTORY_DAYS, SPANS, created_at, history, job_tokens, local_days, summarize
from covey.cards.weekly_usage import sections, total_tokens, usage_card, usage_text
from covey.core.jobs import job_path, upsert_job_record
from covey.core.state import write_private_text

NOW = 1793635200.0  # 2026-11-03T00:00:00+08:00
DAY = 86400
ZONE = "Asia/Shanghai"  # The days below are UTC+8's, as the card's days are the machine's local ones.
_zone = None


def setUpModule():
    global _zone
    _zone = os.environ.get("TZ")
    os.environ["TZ"] = ZONE
    time.tzset()


def tearDownModule():
    if _zone is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = _zone
    time.tzset()


def iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def job(harness="claude", status="done", ago=DAY, topic="t1", **fields):
    return {"harness_id": harness, "backend": harness, "status": status, "created_at": iso(NOW - ago),
            "topic_id": topic, **fields}


def ran(**tokens):
    """Fields of a job a backend ran, with these token counts."""
    return {"timings": {"backend_requested": 1.0}, "session_id": "s", **tokens}


TITLES = {"claude": "Claude", "codex": "Codex"}  # The routed Harnesses.


class SummaryTests(unittest.TestCase):
    def test_only_the_last_seven_days_and_jobs_a_backend_ran_count(self):
        records = [job(ago=DAY), job(ago=7 * DAY - 60), job(ago=7 * DAY + 60), job(ago=-60),
                   {**job(), "created_at": "not a time"}, {k: v for k, v in job().items() if k != "created_at"},
                   job(status="waiting_workspace"), job(status="cancelled", never_started=True),
                   job(status="cancelled", **ran())]
        summary = summarize(records, NOW, TITLES)
        # Two in the window, the cancelled one that ran; not the older one, the future one, the ones
        # without a time, the launch card still waiting nor the merged supplement.
        self.assertEqual(summary["tasks"], 3)
        self.assertEqual((summary["since"], summary["until"], summary["days"]), (NOW - 7 * DAY, NOW, 7))

    def test_topics_and_outcomes(self):
        records = [job(topic="a"), job(topic="a", status="continued"), job(topic="b", status="failed"),
                   job(topic="b", status="cancelled", **ran()), job(topic="", status="interrupted"),
                   job(topic="c", status="running"), job(topic="c", status="waiting_user"), job(status="odd")]
        summary = summarize(records, NOW, TITLES)
        self.assertEqual(summary["topics"], 4)
        self.assertEqual(dict(summary["outcomes"]), {"done": 1, "continued": 1, "failed": 1, "cancelled": 1,
                                                     "interrupted": 1, "active": 2, "other": 1})

    def test_tokens_add_subtasks_and_leave_out_jobs_without_counts(self):
        subtasks = {"count": 2, "levels": [{"input_tokens": 1000, "cache_read_tokens": 800, "output_tokens": 30},
                                           {"input_tokens": 500, "cache_read_tokens": None, "output_tokens": 20}]}
        main = job(input_tokens=10000, cache_read_tokens=9000, cache_write_tokens=500, output_tokens=200,
                   subtask_usage=subtasks)
        self.assertEqual(job_tokens(main), {"input_tokens": 11500, "cache_read_tokens": 9800, "output_tokens": 250})
        # A report with no subtasks counted adds nothing; a record without an output count has no tokens.
        self.assertEqual(job_tokens(job(input_tokens=5, output_tokens=1, subtask_usage={"count": 0, "levels": subtasks["levels"]})),
                         {"input_tokens": 5, "cache_read_tokens": 0, "output_tokens": 1})
        self.assertIsNone(job_tokens(job(input_tokens=5)))
        summary = summarize([main, job("codex", input_tokens=3000, cache_read_tokens=1000, output_tokens=100),
                             job("codex"), job("codex")], NOW, TITLES)
        self.assertEqual(summary["tokens"], {"input_tokens": 14500, "cache_read_tokens": 10800, "output_tokens": 350})
        self.assertEqual(summary["untracked"], 2)
        # A Harness's tokens count the cache hits in (the owner, 2026-11-06): Claude 11500 + 250, Codex 3000 + 100;
        # its input and cache hits are kept for the cache column.
        self.assertEqual(summary["harnesses"], [
            {"title": "Codex", "tasks": 3, "tokens": 3100, "input": 3000, "cache": 1000, "untracked": 2,
             "uncached_input": 2000, "cache_read": 1000, "equivalent_input": 2100},
            {"title": "Claude", "tasks": 1, "tokens": 11750, "input": 11500, "cache": 9800, "untracked": 0,
             "uncached_input": 1700, "cache_read": 9800, "equivalent_input": 2680}])
        self.assertEqual(total_tokens(summary["tokens"]), 14500 + 350)
        # The cache hits are in the input already: nothing is taken off or added for them.
        self.assertEqual(total_tokens({"input_tokens": 5, "cache_read_tokens": 9, "output_tokens": 1}), 6)

    def test_claude_accounting_boundary_survives_dispatch_and_mixed_week(self):
        from types import SimpleNamespace as NS
        from support import make_job
        from support.records import saved, state_dir
        from covey.app.interaction import Interaction
        from covey.backends.claude.usage import ClaudeTurnUsage
        app = NS(cards=NS(queue_trace=lambda *a: None))
        state = state_dir(self)
        ctx, task = NS(state_dir=state), make_job(message_id="split", timings={})
        usage = ClaudeTurnUsage(lambda kind, data: Interaction._dispatch_structured_event(
            app, ctx, task, kind, data, None))
        usage.accept({"type": "assistant", "message": {"id": "m", "usage": dict(
            input_tokens=2, cache_read_input_tokens=90, cache_creation_input_tokens=8, output_tokens=4)}}, 1)
        record = saved(state, "split")
        self.assertEqual(record.get("input_accounting"), "claude_split_v2")
        row, = summarize([job(input_tokens=190, output_tokens=4), {**record, **job()}], NOW, TITLES)["harnesses"]
        self.assertEqual((row["tasks"], row["input"]), (2, 290))
        self.assertEqual(row["claude_split_v2"], dict(tasks=1, input=100, cache=90, uncached_input=10,
                                                      cache_read=90, equivalent_input=19))

    def test_input_columns_include_writes_once_and_exclude_missing_children(self):
        data = summarize([job("claude", input_tokens=100, cache_read_tokens=73, cache_write_tokens=20,
                              output_tokens=11, subtask_usage={"count": 0, "unreported": 2}),
                          job("codex", input_tokens=45, cache_read_tokens=10, output_tokens=1)], NOW, TITLES)
        rows = {r["title"]: r for r in data["harnesses"]}
        self.assertEqual(rows["Claude"]["unreported_subtasks"], 2)
        self.assertEqual([(r["uncached_input"], r["cache_read"], r["equivalent_input"])
                          for r in (rows["Claude"], rows["Codex"])], [(27, 73, 34.3), (35, 10, 36)])

    def test_harnesses_by_tasks_then_tokens_and_removed_ones_left_out(self):
        # A removed Harness's tasks, and any other ID the titles lack, are neither counted nor shown: the jobs of
        # 豆包 (a Harness until 2026-11-03, then a provider removed 2026-11-05) too, whose records keep "doubao".
        records = [job("codex", output_tokens=1, input_tokens=1), job("claude", output_tokens=5, input_tokens=5),
                   job("doubao", output_tokens=2, input_tokens=4, cache_read_tokens=3), job("neeko-next"), job("gone"),
                   {**job(), "harness_id": "", "backend": "dsh"}]
        summary = summarize(records, NOW, TITLES)
        self.assertEqual(summary["tasks"], 2)
        self.assertEqual([(row["title"], row["tasks"], row["input"], row["cache"]) for row in summary["harnesses"]],
                         [("Claude", 1, 5, 0), ("Codex", 1, 1, 0)])

    def test_tidy_and_council_metering_has_no_prompt_or_answer_and_stays_out_of_job_totals(self):
        from types import SimpleNamespace
        from covey.app import project_sorter, model_council
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ctx = SimpleNamespace(state_dir=state)
            raw = json.dumps({"result": "private_answer", "usage": {
                "input_tokens": 3, "cache_read_input_tokens": 40, "cache_creation_input_tokens": 7, "output_tokens": 2}})
            with mock.patch.object(project_sorter.track_judge, "ask", return_value=raw):
                self.assertEqual(project_sorter.metered_ask(state, None, "private_system", "private_question", None, ctx, 4), raw)
            path = state / "background-usage.jsonl"
            self.assertTrue(path.is_file())
            with mock.patch.object(model_council.gateways, "for_model", return_value=object()), mock.patch.object(
                    model_council, "_call_gateway", return_value=(False, "", "timeout")), mock.patch.object(
                    model_council.model_health, "observe"):
                self.assertFalse(model_council.ask_council_model(None, state, "codex", "fake", "sys", "usr")[0])
            self.assertNotIn("private_", path.read_text())
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            first, second = map(json.loads, path.read_text().splitlines())
            self.assertEqual((first["caller"], first["input_tokens"], first["cache_read_tokens"]), ("project_tidy", 50, 40))
            self.assertEqual((second["caller"], second["unreported"], second["status"]), ("model_council", True, "failed"))
            summary = summarize([], time.time()+1, TITLES, state_dir=state)
            self.assertEqual(summary["tokens"]["input_tokens"], 0)
            self.assertEqual(summary["background"][1]["equivalent_input"], 14)
            self.assertEqual(summary["background"][0]["unreported"], 1)

    def test_uncached_gateway_usage_and_null_aliases_survive_partial_reports(self):
        from covey.core import background_usage as usage
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with usage.call(state, "project_tidy", "gateway", "fake"):
                usage.observe({"usage": {"input_tokens": 90, "output_tokens": 6}}, "claude")
            with usage.call(state, "project_tidy", "gateway", "fake") as meter:
                meter.report(dict(input_tokens=None, prompt_tokens=80, output_tokens=None, completion_tokens=7,
                                  cache_read_tokens=None, cached_input_tokens=None,
                                  prompt_tokens_details={"cached_tokens": 30}), "codex")
                meter.report({"input_tokens": None, "cache_read_tokens": None, "output_tokens": 9})
            with usage.call(state, "project_tidy", "gateway", "fake") as meter:
                meter.report(dict(input_tokens=0, prompt_tokens=10, cache_read_tokens=None,
                                  cache_read_input_tokens=8, cache_write_tokens=None,
                                  cache_creation_input_tokens=2, output_tokens=0), "claude")
            with usage.call(state, "project_tidy", "gateway", "fake") as meter:
                meter.report({"output_tokens": 4})
            now = time.time() + 1
            rows = list(usage.entries(state, 0, now))
            self.assertEqual([r["unreported"] for r in rows], [False, False, False, True])
            self.assertEqual((rows[1]["input_tokens"], rows[1]["cache_read_tokens"], rows[1]["output_tokens"]),
                             (80, 30, 9))
            row, = weekly_usage.background_rows(state, 0, now)
            self.assertEqual([row[k] for k in ("calls", "unreported", "input", "output", "cache", "uncached_input")],
                             [4, 1, 180, 15, 38, 142])

    def test_background_failures_name_actual_route_without_inheriting_claude_model(self):
        from types import SimpleNamespace
        from covey.app import project_sorter, model_council, track_judge
        from covey.core import background_usage as usage
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ctx = SimpleNamespace(state_dir=state, options={"harness_id": "agy"})
            backend = object()
            with (mock.patch.object(track_judge, "available", return_value=True),
                  mock.patch.object(track_judge, "tools", return_value=(backend, ctx)),
                  mock.patch.object(track_judge, "via_of", side_effect=["codex", "agy"]),
                  mock.patch.object(track_judge, "ask", side_effect=OSError)):
                with self.assertRaises(OSError):
                    project_sorter.metered_ask(state, None, "sys", "data", backend, ctx, 4)
                result = model_council._judge_council_convergence(None, {}, {"a": "yes", "b": "no"}, state)
                self.assertIsNone(result)
            with usage.call(state, "model_council", "claude", "sonnet"):
                usage.observe_rows([], "codex", "")
            rows = list(usage.entries(state, 0, time.time()+1))
            self.assertEqual([(r["backend"], r["model"], r["status"]) for r in rows],
                             [("codex", "", "failed"), ("agy", "", "failed"), ("codex", "", "failed")])

    def test_council_uses_protocol_not_shape_to_count_gateway_cache(self):
        from covey.app import model_council
        from covey.core import background_usage
        body = json.dumps({"output_text": "ok", "usage": dict(input_tokens=30, cache_read_tokens=20, output_tokens=4)})
        for wire, expected in (("claude", 50), ("codex", 30)):
            with background_usage.call(None, "model_council", "gateway", "model") as meter:
                self.assertEqual(model_council._extract_gateway_text(body, wire=wire), "ok")
                self.assertEqual(meter.row["input_tokens"], expected)

    def test_background_calls_isolate_concurrent_wire_buckets(self):
        from concurrent.futures import ThreadPoolExecutor
        from covey.core import background_usage
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            def capture(i):
                with background_usage.call(state, "model_council", "codex", str(i)) as meter:
                    background_usage.observe_rows([{"type": "turn.completed", "usage": {
                        "input_tokens": 100 + i, "cached_input_tokens": i, "output_tokens": 2}}], "codex", str(i))
                    meter.row["status"] = "returned"
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(capture, range(12)))
            rows = list(background_usage.entries(state, 0, time.time()+1))
            self.assertEqual(len(rows), 12)
            self.assertTrue(all(r["input_tokens"] == 100 + int(r["model"]) and
                                r["cache_read_tokens"] == int(r["model"]) for r in rows))

    def test_created_at(self):
        self.assertEqual(created_at({"created_at": iso(NOW)}), NOW)
        self.assertEqual(created_at({"created_at": "2026-11-03T00:00:00+08:00"}), NOW)
        self.assertIsNone(created_at({"created_at": 5}))
        self.assertIsNone(created_at({}))


class CardTests(unittest.TestCase):
    def summary(self):
        records = [*(job("claude", input_tokens=10 ** 8, cache_read_tokens=9 * 10 ** 7, output_tokens=10 ** 6)
                     for _ in range(3)),
                   job("codex", topic="t2", status="failed", input_tokens=3 * 10 ** 7, cache_read_tokens=0, output_tokens=10 ** 5),
                   job("codex", topic="t3", status="running"),
                   *(job("codex", topic="t2", status="continued", input_tokens=1000, output_tokens=10) for _ in range(196))]
        return summarize(records, NOW, TITLES)

    def test_the_card_has_a_band_tiles_a_trend_a_ring_and_a_table(self):
        card = usage_card(self.summary())
        at = time.strftime('%m-%d %H:%M', time.localtime(NOW - 7 * DAY)) + " – " + time.strftime('%m-%d %H:%M', time.localtime(NOW))
        header = card["header"]
        self.assertEqual((header["title"]["content"], header["subtitle"]["content"], header["icon"]["token"]),
                         ("本周用量", f"{at} · 最近 7 天", "insert-chart_outlined"))
        self.assertEqual(card["config"]["summary"]["content"], "本周用量 · 201 次任务 · token 3.33 亿")
        # The band's colours are the card's own (cards/ui.py styled).
        self.assertIn("band-0", card["config"]["style"]["color"])
        band, reached, tiles, trend_head, trend, harness_head, ring, table, small, updated = card["body"]["elements"]
        # 本周找你 (T604 #1), counted only: no question in these records, the failed task's stop.
        self.assertEqual(reached["content"], "本周找你 1 次：问题 0 次、停住 1 次")
        rows = [[e.get("content") for e in row["elements"]] for row in band["elements"]]
        # With the cache hits: Claude 3 × (1 亿 + 100 万), Codex 3000 万 + 10 万 + 196 × 1010.
        self.assertEqual(rows[:3], [["<font color='indigo'>本周 token · 含缓存命中和子任务</font>"],
                                    ["<font color='indigo'>**3.33 亿**</font> **token**"],
                                    ["<font color='grey'>201 个任务 · 3 个话题 · 缓存命中 82%</font>"]])
        # How the tasks ended in the state table's words: the answered turns are 做完 too, the failed one 停住了.
        self.assertIn("199 做完", rows[3][1])
        self.assertIn("1 在做", rows[3][1])
        self.assertIn("1 停住了", rows[3][1])
        self.assertEqual([[e["content"] for e in column["elements"]] for column in tiles["columns"]],
                         [["<font color='grey'>输入 · 含缓存命中</font>", "**3.30 亿**"],
                          ["<font color='grey'>缓存命中 · 占输入 82%</font>", "**2.70 亿**"],
                          ["<font color='grey'>输出</font>", "**310 万**"]])
        self.assertEqual(trend_head["content"], "**每天的 token（亿）**")
        values = trend["chart_spec"]["data"]["values"]
        self.assertEqual(len(values), 8)  # 7 × 24 hours from midnight: eight dates, the last only its first moment.
        self.assertEqual(values[-2], {"day": "11-02", "value": 3.33})
        # Claude 91%, Codex 9%.
        self.assertEqual(ring["chart_spec"]["data"]["values"], [{"name": "Codex  9%", "value": 9.1},
                                                                {"name": "Claude  91%", "value": 90.9}])
        self.assertEqual(ring["chart_spec"]["indicator"]["content"][0]["style"]["text"], "3.33 亿")
        self.assertEqual([column["display_name"] for column in table["columns"]],
                         ["Harness", "次数", "token", "缓存命中"])
        self.assertEqual(table["rows"], [{"harness": "Codex", "tasks": "198 · 99%", "tokens": "3030 万 · 9%",
                                          "cache": "0 · 0%"},
                                         {"harness": "Claude", "tasks": "3 · 1%", "tokens": "3.03 亿 · 91%",
                                          "cache": "2.70 亿 · 90%"}])
        self.assertEqual(small["content"], "<font color='grey'>表里 token 含缓存命中；缓存命中后的百分比是它占这个 Harness 输入的比例。\n"
                                           "问了问题、收到回答后接着做的算两次任务。\n"
                                           "另有 1 次任务没有 token 记录（如还没收到模型回复就停了），不在总量里。</font>")
        self.assertTrue(updated["content"].startswith("<font color='grey'>更新于 "))
        self.assertNotIn("button", str(card))

    def test_how_tasks_ended_tells_who_stopped_them(self):
        # The owner and lead explicitly end tasks; failed and interrupted tasks still need attention.
        records = [job(status="cancelled", cancel_requested_by="card", **ran()),
                   job(status="cancelled", cancel_requested_by="lead", **ran()), job(status="failed"),
                   job(status="interrupted"), job(status="waiting_user"), job(status="queued", **ran())]
        summary = summarize(records, NOW, TITLES)
        self.assertEqual(dict(summary["ended"]), {"cancelled": 2, "stopped": 2, "waiting": 1, "queued": 1})
        from covey.cards.weekly_usage import ended_line
        self.assertEqual(ended_line(summary), "等你 1 · 排队 1 · 停住了 2 · 已停止 2")

    def test_a_day_without_tokens_is_a_bar_of_nothing_and_no_tokens_no_trend(self):
        from covey.cards.weekly_usage import trend
        self.assertIsNone(trend([{"day": "11-01", "tasks": 1, "tokens": 0}]))
        head, chart = trend([{"day": "11-01", "tasks": 1, "tokens": 0}, {"day": "11-02", "tasks": 1, "tokens": 123456}])
        self.assertEqual(head["content"], "**每天的 token（万）**")
        self.assertEqual(chart["chart_spec"]["data"]["values"], [{"day": "11-01", "value": 0.0},
                                                                 {"day": "11-02", "value": 12.3}])

    def test_small_shares_ring_as_one_other(self):
        rows = [{"title": "A", "tokens": 970, "tasks": 1, "untracked": 0}, {"title": "B", "tokens": 15, "tasks": 1, "untracked": 0},
                {"title": "C", "tokens": 15, "tasks": 1, "untracked": 0}]
        from covey.cards.weekly_usage import ring
        self.assertEqual(ring(rows, 1000)["chart_spec"]["data"]["values"],
                         [{"name": "A  97%", "value": 97.0}, {"name": "其他  3%", "value": 3.0}])

    def test_the_text_is_the_same_blocks_under_the_title(self):
        summary = self.summary()
        self.assertEqual(usage_text(summary), "\n\n".join(["**本周用量**", *sections(summary)]))

    def test_a_week_without_tasks(self):
        summary = summarize([job(ago=8 * DAY)], NOW, TITLES)
        card = usage_card(summary)
        band, updated = card["body"]["elements"]
        self.assertEqual([row["elements"][0]["content"] for row in band["elements"]],
                         ["<font color='indigo'>最近 7 天</font>", "**没有任务**", "<font color='grey'>这 7 天没有任务。</font>"])
        self.assertEqual(card["config"]["summary"]["content"], "本周用量 · 没有任务")


class HistoryTests(unittest.TestCase):
    """The web page's 用量 (``history``): the card's count by local day and by the page's ranges (SPANS)."""
    NOON = NOW + 12 * 3600  # 2026-11-03 12:00 in UTC+8.

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state, self.n = Path(tmp.name), 0

    def put(self, at, **fields):
        self.n += 1
        write_job(self.state, f"k{self.n}", job_id=self.n, **{**job(**fields), "created_at": iso(at)})

    def test_ninety_local_days_end_today(self):
        days = local_days(self.NOON, HISTORY_DAYS)
        today = datetime.date(2026, 11, 3)
        self.assertEqual([date for date, _ in days], [(today - datetime.timedelta(days=HISTORY_DAYS - 1 - i)).isoformat()
                                                       for i in range(HISTORY_DAYS)])
        self.assertEqual(days[-1][1], NOW)  # Today's midnight.
        self.assertEqual(days[-2][1], NOW - DAY)
        self.assertEqual(SPANS, (7, 30, 90))

    def test_history_keeps_only_tagged_claude_and_missing_children_per_backend_and_span(self):
        self.put(self.NOON - 10, **ran(input_tokens=999, output_tokens=4))
        for age in (0, 2, 15, 60):
            self.put(self.NOON - age * DAY - 1, **ran(input_tokens=100, cache_read_tokens=70,
                     input_accounting="claude_split_v2", output_tokens=3, subtask_usage={"unreported": 2}))
        self.put(self.NOON - 5, harness="codex", **ran(input_tokens=7, output_tokens=2, subtask_usage={"unreported": 1}))
        found = history(self.state, self.NOON, TITLES)
        for n, span in enumerate([found["today"], *found["spans"]], 1):
            rows = {r["title"]: r for r in span["harnesses"]}
            self.assertEqual(rows["Claude"]["input"], 999 + 100 * n)
            self.assertEqual(rows["Claude"]["claude_split_v2"], dict(tasks=n, input=100*n, cache=70*n,
                              uncached_input=30*n, cache_read=70*n, equivalent_input=37*n))
            self.assertEqual(rows["Claude"]["unreported_subtasks"], 2*n)
            self.assertNotIn("claude_split_v2", rows["Codex"])
            self.assertEqual(rows["Codex"]["unreported_subtasks"], 1)
        day = found["daily_details"][-1]["by_harness"]["Claude"]
        self.assertEqual(day["claude_split_v2"]["tasks"], 1)
        self.assertEqual(day["unreported_subtasks"], 2)

    def test_each_day_and_range_counts_as_the_card_does(self):
        self.put(self.NOON - 60, topic="a", **ran(input_tokens=100, cache_read_tokens=80, output_tokens=5))
        self.put(NOW - 1, topic="a", input_tokens=10, output_tokens=1)  # 11-02 23:59:59.
        self.put(NOW - 1, harness="codex", topic="b")  # No token counts: untracked.
        self.put(NOW - 6 * DAY, topic="c", input_tokens=1, output_tokens=1)  # 10-28, the first of the 7 days.
        self.put(NOW - 7 * DAY, topic="d", input_tokens=1, output_tokens=1)  # 10-27: in the 30 days only.
        self.put(NOW - 89 * DAY, topic="e", input_tokens=1, output_tokens=1)  # 08-06, the first of the 90.
        # Not counted, as on the card: a removed Harness's, a launch card's, a merged supplement's, one after now.
        self.put(self.NOON - 60, harness="gone", input_tokens=5, output_tokens=5)
        self.put(self.NOON - 60, status="waiting_workspace")
        self.put(self.NOON - 60, status="cancelled", never_started=True)
        self.put(self.NOON + 60, input_tokens=5, output_tokens=5)
        found = history(self.state, self.NOON, TITLES)
        days = {row["date"]: row for row in found["days"]}
        self.assertEqual(len(found["days"]), HISTORY_DAYS)
        self.assertEqual((found["days"][0]["date"], found["days"][-1]["date"]), ("2026-08-06", "2026-11-03"))
        self.assertEqual(days["2026-11-03"], {"date": "2026-11-03", "tasks": 1, "topics": 1, "tokens": 105, "input": 100,
                                              "cache": 80, "output": 5, "untracked": 0})
        self.assertEqual(days["2026-11-02"], {"date": "2026-11-02", "tasks": 2, "topics": 2, "tokens": 11, "input": 10,
                                              "cache": 0, "output": 1, "untracked": 1})
        self.assertEqual(days["2026-11-01"]["tasks"], 0)  # A day without tasks is there, at nothing.
        self.assertEqual([(s["days"], s["since"], s["tasks"], s["topics"], s["tokens"], s["untracked"]) for s in found["spans"]],
                         [(7, "2026-10-28", 4, 3, 118, 1), (30, "2026-10-05", 5, 4, 120, 1), (90, "2026-08-06", 6, 5, 122, 1)])
        self.assertEqual(found["spans"][0]["harnesses"], [
            {"title": "Claude", "tasks": 3, "tokens": 118, "input": 111, "cache": 80, "output": 7, "untracked": 0,
             "uncached_input": 31, "cache_read": 80, "equivalent_input": 39},
            {"title": "Codex", "tasks": 1, "tokens": 0, "input": 0, "cache": 0, "output": 0, "untracked": 1,
             "uncached_input": 0, "cache_read": 0, "equivalent_input": 0}])
        # A range is its days summed: the bars and the total agree.
        for span in found["spans"]:
            self.assertEqual(span["tokens"], sum(row["tokens"] for row in found["days"][-span["days"]:]))
        self.assertEqual(found["first"], "2026-08-06")  # Nothing older: the records start there.
        json.dumps(found)  # Pushed as JSON: no set left.

    def test_first_is_none_once_a_record_is_older_than_the_days(self):
        self.assertEqual(history(self.state, self.NOON, TITLES)["first"], None)  # No record at all.
        self.put(NOW - 10 * DAY, status="waiting_workspace")  # Not counted, but a record: the records start then.
        self.assertEqual(history(self.state, self.NOON, TITLES)["first"], "2026-10-24")
        self.put(NOW - 90 * DAY)  # Before the first day, changed since.
        self.assertIsNone(history(self.state, self.NOON, TITLES)["first"])

    def test_a_record_unchanged_since_before_the_days_is_not_read_but_says_they_go_further(self):
        old = iso(NOW - 120 * DAY)
        write_private_text(job_path(self.state, "old"), json.dumps({**job(), "key": "old", "created_at": old, "updated_at": old}))
        self.put(NOW - DAY)
        with mock.patch.object(weekly_usage, "counted", wraps=weekly_usage.counted) as seen:
            found = history(self.state, self.NOON, TITLES)
        self.assertEqual(seen.call_count, 1)  # The old one was left out by its updated_at alone.
        self.assertIsNone(found["first"])
        self.assertEqual(found["spans"][-1]["tasks"], 1)


class MenuTests(UnifiedCase):
    def test_the_menu_item_sends_the_card_to_the_private_chat_and_no_task(self):
        upsert_job_record(self.ctx.state_dir, 'old', job_id=1, harness_id='codex', status='done', topic_id='t',
                          created_at=iso(time.time() - 8 * DAY), input_tokens=1, output_tokens=1)
        upsert_job_record(self.ctx.state_dir, 'new', job_id=2, harness_id='claude', status='done', topic_id='t',
                          input_tokens=2000, cache_read_tokens=1500, output_tokens=100,
                          timings={'backend_requested': 1.0})
        self.app.runtime.access.remember_owner_chat('dm')
        send = self.app.messenger.create_and_send_card = mock.Mock(return_value=('card', 'om_usage'))
        self.app.handle_menu_event({'event_id': 'ev1', 'event_key': 'weekly_usage', 'operator_open_id': 'owner'},
                                   self.ctx)
        self.assertEqual(send.call_count, 1)
        (_, chat, card, key), kwargs = send.call_args
        self.assertEqual(card['header']['title']['content'], '本周用量')
        self.assertEqual(next(e for e in card['body']['elements'] if e['tag'] == 'table')['rows'],  # 2000 + 100, the cache hits counted in
                         [{'harness': 'Claude Code', 'tasks': '1 · 100%', 'tokens': '2,100 · 100%', 'cache': '1,500 · 75%'}])
        self.assertEqual(chat, 'dm')
        self.assertNotIn('reply_to_message_id', kwargs)  # A new message: a menu click has none to reply to.
        self.assertIn('ev1', key)
        self.assertEqual(self.said(), [])
        self.assertEqual(json.loads((self.ctx.state_dir / PANELS).read_text())['weekly_usage']['message_id'], 'om_usage')
        self.assertEqual(list((self.ctx.state_dir / 'topics').glob('*/topic.json')), [])  # No task.
        self.assertTrue(any('weekly usage tasks=1 untracked=0' in line for line in self.logs))

    def test_the_text_goes_when_the_card_does_not(self):
        self.app.runtime.access.remember_owner_chat('dm')
        self.app.messenger.create_and_send_card = mock.Mock(return_value=('', ''))
        self.app.handle_menu_event({'event_id': 'ev1', 'event_key': 'weekly_usage', 'operator_open_id': 'owner'},
                                   self.ctx)
        self.assertEqual(self.said(), ['**本周用量**\n\n' + f"最近 7 天：{time.strftime('%m-%d %H:%M', time.localtime(time.time() - 7 * DAY))} 起开始的任务"
                                       + '\n\n这 7 天没有任务。\n\n' + f"更新于 {time.strftime('%H:%M')}"])
        self.assertNotIn('card', self.app.messenger.send_message.call_args.kwargs)

    def test_the_old_text_is_a_task_in_the_private_chat_and_in_a_group(self):
        access = self.app.runtime.access
        access.identify(app_id='cli_app', bot_open_id='ou_bot')
        access.lookup = lambda profile, chat_id: {'external': False}
        access.switch(self.ctx, 'group', True)  # An open group: the owner's @ asks nothing (app/group_manager.py ask).
        self.app.handle_event({'chat_id': 'dm', 'chat_type': 'p2p', 'sender_type': 'user', 'sender_id': 'owner',
                               'message_id': 'u1', 'content': '本周用量'}, self.ctx)
        self.app.handle_event({'chat_id': 'group', 'chat_type': 'group', 'sender_type': 'user',
                               'sender_id': 'owner', 'message_id': 'g1', 'content': '@_user_1 本周用量',
                               'mentions': [{'id': 'ou_bot', 'key': '@_user_1', 'name': 'Covey'}]}, self.ctx)
        self.assertEqual(self.said(), [])
        self.assertEqual(sum(app.submission.selection_card.call_count for app in self.app.apps.values()), 2)


if __name__ == "__main__":
    unittest.main()
