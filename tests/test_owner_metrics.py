"""scripts/owner_metrics.py: 一次收下率, 改主意比例 and 主动问进度, the numbers to compare before and after 话题优先
(COVEY_TOPIC_FIRST)."""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("owner_metrics_script", REPO / "scripts" / "owner_metrics.py")
metrics = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(metrics)

OWNER = "ou_owner_fake"
WINDOW = "2026-11-10:2026-11-12"


def at(day, hour=12, minute=0):
    return dt.datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}:00").timestamp()


def iso(epoch):
    return dt.datetime.fromtimestamp(epoch).astimezone().isoformat()


def said(when, message, text, **fields):
    return {"time": iso(when), "role": "user", "message_id": message, "content": text, **fields}


def single(qid, header, *labels, kind=None):
    return {"id": qid, "header": header, "question": f"{header}？", "options": [{"label": label} for label in labels],
            **({"kind": kind} if kind else {})}


class RecommendedMarkTest(unittest.TestCase):
    def test_the_mark_is_the_cores(self):
        # G9: the script's copy of covey/core/look.py RECOMMENDED_MARK (covey/app/answers.py reads the core's), the same.
        from covey.core import look
        self.assertEqual((metrics.RECOMMENDED.pattern, metrics.RECOMMENDED.flags),
                         (look.RECOMMENDED_MARK.pattern, look.RECOMMENDED_MARK.flags))


class OwnerMetricsTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)
        for name in ("jobs", "questions", "projects", "topics", "checkpoints"):
            (self.state / name).mkdir()
        (self.state / "owner-chat.json").write_text(json.dumps({"owner": OWNER, "chat_id": "oc_fake"}))

    def topic(self, topic_id, number, rows=(), **fields):
        folder = self.state / "topics" / topic_id
        folder.mkdir()
        (folder / "topic.json").write_text(json.dumps({"topic_id": topic_id, "topic_number": number, "chat_id": "oc_fake",
                                                       **fields}, ensure_ascii=False))
        rows = [*rows, {"time": iso(at("2026-11-10", 9)), "role": "assistant", "content": "好的", "job_id": "1"}]
        (folder / "history.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))

    def job(self, key, topic_id, ended, cp=None, status="done", **fields):
        path = self.state / "checkpoints" / f"{key}.json"
        if cp is not None:
            path.write_text(json.dumps(cp, ensure_ascii=False))
        record = {"key": key, "message_id": key, "topic_id": topic_id, "status": status, "created_at": iso(ended - 600),
                  "timings": {"execution_finished": ended}, "checkpoint_path": str(path), **fields}
        (self.state / "jobs" / f"{key}.json").write_text(json.dumps(record, ensure_ascii=False))

    def project(self, pid, name, lead, threads, notes=()):
        record = {"id": pid, "name": name, "lead_topic_id": lead, "threads": list(threads), "created_at": at("2026-11-09", 0),
                  "joined": {topic: at("2026-11-09", 0) for topic in threads}, "joins": [], "notes": list(notes), "state": "done"}
        (self.state / "projects" / f"{pid}.json").write_text(json.dumps(record, ensure_ascii=False))

    def card(self, token, topic_id, questions, answers, status="answered", **fields):
        record = {"token": token, "topic_id": topic_id, "created_at": at("2026-11-11", 10), "status": status,
                  "questions": questions, "answers": answers, **fields}
        (self.state / "questions" / f"{token}.json").write_text(json.dumps(record, ensure_ascii=False))

    def run_json(self, *windows):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = metrics.main(["--state", str(self.state), *(f"--window={w}" for w in windows), "--json"])
        self.assertEqual(code, 0)
        return json.loads(out.getvalue())

    def test_what_says_done_and_what_was_not_taken(self):
        met = {"criteria": [{"item": "测试通过", "state": "满足", "evidence": "跑了"}]}
        shipped = {"delivery": {"commit": "abc123"}, "requires_user": False}
        self.topic("ta", 1, [
            said(at("2026-11-10", 11), "om_1", "不对，重做一遍"),  # After a1, before a2: a1's.
            said(at("2026-11-10", 13), "om_2", "对不对？我看看"),  # Not a 不对.
            said(at("2026-11-14", 13), "om_3", "不对"),  # Past a2's 3 days.
        ], criteria=["测试通过"])
        self.job("a1", "ta", at("2026-11-10", 10), met)
        self.job("a2", "ta", at("2026-11-10", 12), met)
        self.topic("tb", 2)
        self.job("b1", "tb", at("2026-11-10", 10), {**shipped, "requires_user": True, "question": "部署吗？"})  # Asks.
        self.job("b2", "tb", at("2026-11-10", 11), shipped, memory_notes=[{"kind": "undone", "entry_id": "m1"}])
        self.job("b3", "tb", at("2026-11-10", 12), {"next_step": "等"})  # Nothing delivered, no criteria.
        self.job("b4", "tb", at("2026-11-10", 13), shipped, status="failed")
        self.topic("tm", 3, [said(at("2026-11-11", 12), "om_4", "我自己来看一下")])  # The member topic, after the finish.
        self.topic("tl", 4, [said(at("2026-11-11", 11), "om_5", "这个要返工")])  # To the lead: the project's, not tm's.
        self.job("m1", "tm", at("2026-11-10", 15), shipped)
        self.project("p1", "示例专项", "tl", ["tm"], notes=[{"kind": "finish", "at": at("2026-11-11", 10), "job": "lead-p1-1",
                                                              "text": "做完了", "report": True}])
        self.topic("top", 5, main_thread=True)
        self.job("t1", "top", at("2026-11-10", 15), shipped)  # The butler's turn: no 说做完.
        self.topic("tx", 6, proxy=True)
        self.job("x1", "tx", at("2026-11-10", 15), shipped)  # A 代答 topic's: none either.
        found = self.run_json(WINDOW)["windows"][0]["accepted"]
        self.assertEqual((found["claims"], found["rejected"], found["accepted_pct"], found["pending"]), (5, 3, 40.0, 0))
        self.assertEqual(found["by_place"]["普通话题"], {"claims": 3, "rejected": 2, "accepted_pct": 33.3, "pending": 0})
        self.assertEqual(found["by_place"]["成员话题"]["rejected"], 0)
        self.assertEqual(found["by_place"]["专项收尾"]["rejected"], 1)
        self.assertEqual(found["why"], {"完成标准全满足": 2, "没有待答问题且有交付": 2, "专项收尾": 1})
        self.assertEqual(found["reasons"], {"说了不对": 2, "点了不对": 1, "去成员话题接手": 1})
        labels = {(row["label"], tuple(row["reasons"])) for row in found["examples"]}
        self.assertEqual(labels, {("T1", ("说了不对",)), ("T2", ("点了不对",)), ("T4", ("说了不对", "去成员话题接手"))})

    def test_a_claim_whose_three_days_are_not_over_is_pending(self):
        self.topic("ta", 1)
        now = dt.datetime.now()
        self.job("a1", "ta", now.timestamp() - 3600, {"delivery": {"verified": "跑过"}})
        found = self.run_json(f"{(now.date() - dt.timedelta(days=1)).isoformat()}:{now.date().isoformat()}")["windows"][0]["accepted"]
        self.assertEqual((found["claims"], found["rejected"], found["pending"]), (1, 0, 1))

    def test_the_owners_change_of_mind_on_recommended_options(self):
        self.topic("ta", 1)
        self.topic("tm", 2)
        self.project("p1", "示例专项", "tl", ["tm"])
        self.card("q1", "ta", [single("d", "部署", "部署（推荐）", "先不", kind="deploy"),
                               {**single("many", "哪几个", "A（推荐）", "B"), "multiple": True}],
                  {"d": {"answers": ["先不"]}, "many": {"answers": ["A（推荐）", "B"]}},
                  answer_by={"party": "owner", "channel": "card"})
        self.card("q2", "tm", [single("n", "命名", "tidy（推荐）", "sorter")], {"n": {"answers": ["tidy（推荐）"]}})
        self.card("q3", "tm", [single("o", "顺序", "先 A（推荐）", "先 B")], {"o": {"answers": ["先 B"]}},
                  triage={"state": "answered_by_lead"})
        self.card("q4", "ta", [single("o", "顺序", "先 A（推荐）", "先 B")], {"o": {"answers": ["先 B"]}},
                  answer_by={"party": "lead", "channel": "tool"})
        self.card("q5", "ta", [single("o", "顺序", "先 A（推荐）", "先 B")], {"o": {"answers": ["我自己写的"]}})
        self.card("q6", "ta", [single("s", "顺序", "先 A（推荐）", "先 B")], {"s": {"answers": ["先 B"]}},
                  chose_recommended={"s": False})  # As the Bridge keeps it (covey/app/questions/questions.py, 话题优先 on).
        self.card("q7", "ta", [single("w", "方式", "这样（不推荐）", "那样")], {"w": {"answers": ["那样"]}})
        self.card("q8", "ta", [single("u", "顺序", "先 A（推荐）", "先 B")], {}, status="pending")
        found = self.run_json(WINDOW)["windows"][0]["mind"]
        self.assertEqual((found["questions"], found["picked"], found["changed"], found["changed_pct"]), (3, 1, 2, 66.7))
        self.assertEqual((found["from_record"], found["worked_out"]), (1, 2))
        self.assertEqual(found["by_project"], {"不在专项": {"questions": 2, "picked": 0, "changed_pct": 100.0},
                                               "示例专项": {"questions": 1, "picked": 1, "changed_pct": 0.0}})
        self.assertEqual(found["by_kind"], {"部署": {"questions": 1, "picked": 0, "changed_pct": 100.0},
                                            "其他": {"questions": 2, "picked": 1, "changed_pct": 50.0}})

    def test_the_owner_asking_how_far_a_thing_got_and_where(self):
        self.topic("top", 1, [said(at("2026-11-11", 9), "om_1", "T3 现在咋样"),
                              said(at("2026-11-11", 9, 5), "om_2", "开个话题做一件事")], main_thread=True)
        self.topic("tl", 2, [said(at("2026-11-11", 10), "web-1", "整体进展说说")])
        self.topic("tm", 3, [said(at("2026-11-11", 11), "om_3", "跑完了吗"),
                             said(at("2026-11-11", 11, 5), "om_4", "多久", sender_id=OWNER)])  # An answer: not counted.
        self.topic("ta", 4, [
            said(at("2026-11-11", 12), "om_5", "好了吗\n\n回复上下文：\n- parent_id: `om_0`\n被回复消息：现在进度 50%"),
            said(at("2026-11-11", 12, 5), "om_6", "看看这个\n\n回复上下文：\n- parent_id: `om_0`\n被回复消息：进度 50%"),
            said(at("2026-11-11", 12, 10), "om_7", "原文很长", display_content="出结果了吗"),
            said(at("2026-11-11", 12, 15), "om_8", "咋样", sender_id={"open_id": "ou_someone_else"}),  # In a group, not his.
            said(at("2026-11-11", 12, 20), "lead-p1-1", "进度"),  # The Bridge's wake-up, not his.
            said(at("2026-11-09", 12), "om_9", "咋样"),  # Before the window.
        ])
        self.project("p1", "示例专项", "tl", ["tm"])
        self.card("q1", "tm", [single("n", "命名", "tidy（推荐）", "sorter")], {"n": {"answers": ["tidy（推荐）"]}},
                  answer_event="om_4")
        found = self.run_json(WINDOW)["windows"][0]["progress"]
        self.assertEqual((found["messages"], found["asked"]), (7, 5))
        self.assertEqual({place: (row["messages"], row["asked"]) for place, row in found["by_place"].items()},
                         {"私聊顶层": (2, 1), "负责人话题": (1, 1), "成员话题": (1, 1), "普通话题": (3, 2)})
        self.assertEqual(found["by_project"], {"示例专项": 2})
        self.assertEqual([row["hit"] for row in found["examples"]], ["咋样", "进展", "跑完", "好了吗", "出结果"])

    def test_the_text_reads_and_a_window_is_two_dates_in_order(self):
        self.topic("ta", 1, [said(at("2026-11-11", 9), "om_1", "现在咋样")])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            metrics.main(["--state", str(self.state), "--window", WINDOW])
        text = out.getvalue()
        for line in ("## 2026-11-10 ~ 2026-11-12（3 天）", "说做完 0，没收下 0，一次收下率 —", "| 普通话题 | 1 | 1 | 100.0% |",
                     "〔咋样〕「现在咋样」"):
            self.assertIn(line, text)
        self.assertEqual(metrics.window("2026-11-10:2026-11-12"), ("2026-11-10", "2026-11-12"))
        for bad in ("2026-11-12:2026-11-10", "11-10:11-12", "2026-11-10"):
            with self.assertRaises(ValueError, msg=bad):
                metrics.window(bad)

    def test_the_words_and_the_criteria_as_the_bridge_reads_them(self):
        self.assertIsNone(metrics.REJECT.search("这样对不对？是不是这个？没有问题"))
        for words in ("不对", "这个不太对", "返工", "不是这个", "又坏了", "还没修", "有问题"):
            self.assertIsNotNone(metrics.REJECT.search(words), words)
        items = ["测试通过", "部署前先问"]
        in_order = {"criteria": [{"item": "a", "state": "满足"}, {"item": "b", "state": "满足"}]}
        self.assertTrue(metrics.all_met(items, in_order))  # Marks that name no item go in order.
        self.assertFalse(metrics.all_met(items, {"criteria": [{"item": "测试通过", "state": "满足"}]}))  # One not checked.
        self.assertFalse(metrics.all_met([], {}))
        self.assertEqual(metrics.criteria_of({"criteria": "1. 测试通过\n- 部署前先问\n测试通过"}), items)


if __name__ == "__main__":
    unittest.main()
