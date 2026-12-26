"""Tests for W52 Wave 7-A: FEAT-054 (web question provenance/background) + FEAT-055 (slim read optimizations)."""
from __future__ import annotations

import ast
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import checkpoint_questions, native_questions, project_lead, project_tools, web_collect, web_pairing, web_sync
from covey.core import board_read, butler, butler_tool_specs, checkpoint, projects
from covey.core.butler_requests import Request
from covey.core.jobs import checkpoint_file, upsert_job_record
from covey.core.topics import clear_topic_number_index
from support.records import write_topic


def _make_topic(state: Path, topic_id: str, chat_id: str, number: int, title: str, **extra) -> None:
    write_topic(state, topic_id=topic_id, chat_id=chat_id, topic_number=number, origin={"title": title}, **extra)


class CheckpointAndToolBudgetTest(unittest.TestCase):
    def test_card_summary_and_source_topics_helpers(self):
        self.assertEqual(checkpoint.card_summary({"summary": "  背景第一行\n\n\n背景第二行  "}, []), "背景第一行\n\n背景第二行")
        long_summary = "A" * (checkpoint.CARD_SUMMARY_CHARS + 50)
        trimmed = checkpoint.card_summary({"summary": long_summary}, [])
        self.assertEqual(len(trimmed), checkpoint.CARD_SUMMARY_CHARS)
        self.assertTrue(trimmed.endswith("…"))

        # Fallback to cp["question"] only when distinct from structured question text.
        qs = [{"id": "q1", "question": "要选 A 还是 B？"}]
        self.assertEqual(checkpoint.card_summary({"question": "要选 A 还是 B？", "questions": qs}, qs), "")
        self.assertEqual(checkpoint.card_summary({"question": "背景：T12 跑完发现冲突", "questions": qs}, qs), "背景：T12 跑完发现冲突")
        self.assertEqual(checkpoint.question_summary({"summary": "总背景", "questions": qs}), "总背景")
        self.assertEqual(checkpoint.card_source_topics({"source_topics": [" T12 ", "T12", "", 123, "T18"]}), ["T12", "T18"])

    def test_w52_lead_tool_budget_and_schema(self):
        default_tools = butler_tool_specs.lead_tools({})
        collab_tools = butler_tool_specs.lead_tools({"COVEY_COLLAB": "1", "COVEY_PROJECT_TRIAGE": "1"})
        self.assertLessEqual(len(json.dumps(default_tools, ensure_ascii=False)), 12087)
        self.assertLessEqual(len(json.dumps(collab_tools, ensure_ascii=False)), 15611)

        ask_spec = next(t for t in default_tools if t["name"] == "project_ask")
        props = ask_spec["input_schema"]["properties"]
        self.assertIn("summary", props)
        self.assertIn("source_topics", props)
        q_props = props["questions"]["items"]["properties"]
        for field in ("context", "background", "evidence", "cost"):
            self.assertIn(field, q_props)


class ProjectAskProvenanceAndStewardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.chat = "oc_test_chat"
        self.env_patch = mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"})
        self.env_patch.start()
        self.prev_state = butler.configure_state(self.state)
        clear_topic_number_index(self.state)

    def tearDown(self):
        clear_topic_number_index(self.state)
        butler.configure_state(self.prev_state)
        self.env_patch.stop()
        self.tmp.cleanup()

    def _make_project(self, pid: str, name: str, threads: list[str], *, coordinating=None) -> dict:
        rec = projects.new_record(chat_id=self.chat, name=name, project_id=pid)
        rec["threads"] = list(threads)
        if coordinating is not None:
            rec["coordinating"] = list(coordinating)
        projects.create(self.state, rec)
        lead_tid = projects.lead_topic_id(self.chat, pid)
        write_topic(self.state, topic_id=lead_tid, chat_id=self.chat, title=name, project={"id": pid, "role": projects.LEAD})
        return projects.read_record(self.state, pid)

    def _fake_env(self):
        return SimpleNamespace(state_dir=self.state, chat=lambda: self.chat, topics=None, runtime=None, tidy=None)

    def test_project_ask_persists_summary_sources_and_auto_link(self):
        pid = "projalpha1"
        _make_topic(self.state, "topic_m1", self.chat, 101, "成员一", project={"id": pid, "role": projects.MEMBER})
        _make_topic(self.state, "topic_m2", self.chat, 102, "成员二", project={"id": pid, "role": projects.MEMBER})
        rec = self._make_project(pid, "测试专项", ["topic_m1", "topic_m2"])
        lead_tid = rec["lead_topic_id"]

        job_key = "wake-projalpha1-1"
        upsert_job_record(self.state, job_key, job_id=1, topic_id=lead_tid, chat_id=self.chat, status="running")
        project_lead.add_receipt(self.state, pid, "thread_end", "成员一完成", thread="topic_m1", taken_by=job_key)

        req = Request(
            id="req-1",
            tool="project_ask",
            job_key=job_key,
            args={
                "summary": "成员一已完成压测，需要确认发布范围",
                "questions": [{
                    "id": "deploy_scope",
                    "question": "是否全量发布？",
                    "background": "压测 P99 降低 40%",
                    "evidence": "基准脚本 1000 req 零报错",
                    "cost": "暂缓将延迟本周收益",
                    "options": [{"label": "全量发布（推荐）"}, {"label": "仅灰度"}],
                }],
            },
            created_at=1000.0,
        )
        ans = project_tools.project_ask(self._fake_env(), req)
        self.assertTrue(ans["ok"])
        self.assertIn("自动关联", ans["text"])

        cp = checkpoint.read_checkpoint(checkpoint_file(self.state, job_key))
        self.assertEqual(cp["summary"], "成员一已完成压测，需要确认发布范围")
        self.assertEqual(cp["source_topics"], ["topic_m1"])
        self.assertTrue(cp.get("source_topics_auto"))
        self.assertEqual(cp["questions"][0]["background"], "压测 P99 降低 40%")
        self.assertEqual(cp["questions"][0]["evidence"], "基准脚本 1000 req 零报错")
        self.assertEqual(cp["questions"][0]["cost"], "暂缓将延迟本周收益")

        # Explicit source_topics overrides auto-link flag and rejects self lead topic.
        req2 = Request(
            id="req-2",
            tool="project_ask",
            job_key=job_key,
            args={
                "source_topics": ["T102"],
                "questions": [{"id": "q2", "question": "第二题？"}],
            },
            created_at=1001.0,
        )
        ans2 = project_tools.project_ask(self._fake_env(), req2)
        self.assertTrue(ans2["ok"])
        cp2 = checkpoint.read_checkpoint(checkpoint_file(self.state, job_key))
        self.assertEqual(cp2["source_topics"], ["topic_m1", "topic_m2"])
        self.assertNotIn("source_topics_auto", cp2)

        with self.assertRaises(ValueError):
            project_tools.project_ask(
                self._fake_env(),
                Request(id="req-bad", tool="project_ask", job_key=job_key, args={
                    "source_topics": [lead_tid],
                    "questions": [{"id": "q3", "question": "自引？"}],
                }, created_at=1002.0),
            )

    def test_steward_project_ask_allows_cross_subproject_source_topics(self):
        sub_pid = "projsub01"
        sw_pid = "projsteward1"
        _make_topic(self.state, "topic_sub_m1", self.chat, 205, "子专项话题", project={"id": sub_pid, "role": projects.MEMBER})
        sub_rec = self._make_project(sub_pid, "子专项", ["topic_sub_m1"])
        sw_rec = self._make_project(sw_pid, "幕僚长", [], coordinating=[sub_pid])
        sw_lead = sw_rec["lead_topic_id"]

        job_key = "wake-sw-1"
        upsert_job_record(self.state, job_key, job_id=2, topic_id=sw_lead, chat_id=self.chat, status="running")
        req = Request(
            id="req-sw",
            tool="project_ask",
            job_key=job_key,
            args={
                "summary": "子专项 T205 需要跨专项决策",
                "source_topics": ["T205", sub_rec["lead_topic_id"]],
                "questions": [{"id": "sw_q1", "question": "是否合并推进？"}],
            },
            created_at=1003.0,
        )
        ans = project_tools.project_ask(self._fake_env(), req)
        self.assertTrue(ans["ok"])
        cp = checkpoint.read_checkpoint(checkpoint_file(self.state, job_key))
        self.assertEqual(cp["source_topics"], ["topic_sub_m1", sub_rec["lead_topic_id"]])

    def test_checkpoint_defer_to_native_register_persists_provenance_fields(self):
        pid = "projdefer1"
        _make_topic(self.state, "topic_d1", self.chat, 250, "来源话题", project={"id": pid, "role": projects.MEMBER})
        rec = self._make_project(pid, "延迟落盘专项", ["topic_d1"])
        lead_tid = rec["lead_topic_id"]

        questions_facade = SimpleNamespace()
        native = native_questions.NativeQuestions(
            SimpleNamespace(spec=SimpleNamespace(name="codex", refuses_questions=False)),
            runtime=SimpleNamespace(log=lambda *_a, **_k: None),
            cards=None,
            questions=questions_facade,
        )
        questions_facade.native = native
        cpq = checkpoint_questions.CheckpointQuestions(runtime=None, cards=None, questions=questions_facade)

        ctx = SimpleNamespace(state_dir=self.state, topic_id=lead_tid, options={"harness_id": "h1", "binding_revision": 1})
        job = SimpleNamespace(
            topic_id=lead_tid,
            chat_id=self.chat,
            job_id=7,
            message_id="wake-defer-7",
            progress=None,
            checkpoint_path=str(checkpoint_file(self.state, "wake-defer-7")),
            bridge_run_id="",
            trace_lock=threading.Lock(),
        )
        cpq.defer(
            ctx,
            job,
            [{"id": "q1", "question": "要推进吗？", "background": "背景一", "evidence": "依据一", "cost": "代价一"}],
            origin="project_ask",
            summary="总背景：来源话题 T250 已就绪",
            source_topics=["topic_d1"],
            source_topics_auto=True,
        )
        saved_files = list((self.state / "questions").glob("*.json"))
        self.assertEqual(len(saved_files), 1)
        saved = json.loads(saved_files[0].read_text(encoding="utf-8"))
        self.assertEqual(saved["origin"], "project_ask")
        self.assertEqual(saved["summary"], "总背景：来源话题 T250 已就绪")
        self.assertEqual(saved["source_topics"], ["topic_d1"])
        self.assertTrue(saved.get("auto_linked"))
        self.assertEqual(saved["questions"][0]["background"], "背景一")
        self.assertEqual(saved["questions"][0]["evidence"], "依据一")
        self.assertEqual(saved["questions"][0]["cost"], "代价一")

    def test_lead_rules_and_state_pack_memory_waterline_intact(self):
        pid = "projpack1"
        rec = self._make_project(pid, "静态前缀专项", [])
        rules = project_lead.lead_rules(state_dir=self.state)
        self.assertIsInstance(rules, str)
        self.assertTrue(len(rules) > 20)
        pack = project_lead.state_pack(self.state, rec, "k-pack-1", full=True)
        self.assertIsInstance(pack, str)
        self.assertIn("静态前缀专项", pack)
        self.assertTrue(project_lead.gives_back({"status": "failed"}))
        self.assertFalse(project_lead.gives_back({"status": "done"}))
        self.assertEqual(project_lead.taken_by_turn(self.state, pid, []), {})


class WebPairingAndCollectPerfTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.chat = "oc_perf_chat"
        self.env_patch = mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"})
        self.env_patch.start()
        self.prev_state = butler.configure_state(self.state)
        clear_topic_number_index(self.state)

    def tearDown(self):
        clear_topic_number_index(self.state)
        butler.configure_state(self.prev_state)
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_web_pairing_uses_topic_number_index_without_private_scandir(self):
        self.assertEqual(web_pairing.MAX_SOURCE_TOPICS, 6)
        self.assertTrue(callable(web_pairing.source_refs))
        src = Path(web_pairing.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "scandir":
                self.fail("web_pairing.py must reuse TopicNumberIndex instead of os.scandir")

    def test_five_level_sources_cap_and_closed_question_retention(self):
        pid = "projsrc01"
        rec = projects.new_record(chat_id=self.chat, name="多来源专项", project_id=pid)
        tids = [f"topic_src_{i}" for i in range(1, 9)]
        for i, tid in enumerate(tids, 1):
            _make_topic(self.state, tid, self.chat, 300 + i, f"话题 {i}", project={"id": pid, "role": projects.MEMBER})
        rec["threads"] = tids
        projects.create(self.state, rec)
        lead_tid = projects.lead_topic_id(self.chat, pid)
        write_topic(self.state, topic_id=lead_tid, chat_id=self.chat, title="多来源专项", project={"id": pid, "role": projects.LEAD})

        # 8 explicit sources -> capped at 6 with source_topics_omitted = 2, even when answered (closed).
        row = {
            "token": "tok_closed",
            "topic_id": lead_tid,
            "chat_id": self.chat,
            "status": "answered",
            "summary": "整卡总背景说明",
            "source_topics": tids,
            "questions": [{"id": "q1", "question": "怎么定？", "background": "题级背景", "evidence": "题级依据", "cost": "题级代价"}],
            "answers": {"q1": {"answers": ["选 A"]}},
            "created_at": 1000.0,
            "answered_at": 1020.0,
        }
        made = web_pairing.question(row, lead_tid, 1, pid, 0, (), (row,), state=self.state)
        self.assertIsNotNone(made)
        self.assertEqual(made["summary"], "整卡总背景说明")
        self.assertEqual(len(made["source_topics"]), web_pairing.MAX_SOURCE_TOPICS)
        self.assertEqual(made["source_topics_omitted"], 2)
        self.assertEqual(made["source_topic_key"], "topic_src_1")
        self.assertEqual(made["questions"][0]["background"], "题级背景")
        self.assertEqual(made["questions"][0]["evidence"], "题级依据")
        self.assertEqual(made["questions"][0]["cost"], "题级代价")

        # Level 5 inference from text (existing topics only, marked inferred=True).
        row_inf = {
            "token": "tok_inf",
            "topic_id": lead_tid,
            "chat_id": self.chat,
            "status": "pending",
            "summary": "请核对 T301 和不存在的 T99999",
            "questions": [{"id": "q1", "question": "继续吗？"}],
            "created_at": 1001.0,
        }
        made_inf = web_pairing.question(row_inf, lead_tid, 2, pid, 0, (), (row_inf,), state=self.state)
        self.assertEqual(len(made_inf["source_topics"]), 1)
        self.assertEqual(made_inf["source_topics"][0]["topic_key"], "topic_src_1")
        self.assertTrue(made_inf["source_topics"][0].get("inferred"))

    def test_taken_by_turn_batches_and_shared_question_refs_caches_settled(self):
        pid = "projbatch1"
        _make_topic(self.state, "topic_b1", self.chat, 401, "初始标题1", project={"id": pid, "role": projects.MEMBER})
        _make_topic(self.state, "topic_b2", self.chat, 402, "初始标题2", project={"id": pid, "role": projects.MEMBER})
        rec = projects.new_record(chat_id=self.chat, name="批量专项", project_id=pid)
        rec["threads"] = ["topic_b1", "topic_b2"]
        projects.create(self.state, rec)
        lead_tid = projects.lead_topic_id(self.chat, pid)
        write_topic(self.state, topic_id=lead_tid, chat_id=self.chat, title="批量专项", project={"id": pid, "role": projects.LEAD})

        project_lead.add_receipt(self.state, pid, "thread_end", "b1 完", thread="topic_b1", taken_by="k1")
        project_lead.add_receipt(self.state, pid, "thread_end", "b2 完", thread="topic_b2", taken_by="k2")

        # Empty keys reads nothing.
        with mock.patch.object(project_lead, "_inbox_rows", wraps=project_lead._inbox_rows) as spy_empty:
            self.assertEqual(project_lead.taken_by_turn(self.state, pid, []), {})
            self.assertEqual(spy_empty.call_count, 0)

        records = [
            {"key": "k1", "message_id": "k1", "job_id": 1, "status": "done", "topic_id": lead_tid},
            {"key": "k2", "message_id": "k2", "job_id": 2, "status": "done", "topic_id": lead_tid},
        ]
        questions = [
            {"token": "tok1", "topic_id": lead_tid, "chat_id": self.chat, "job_key": "k1", "job_id": 1,
             "origin": "project_ask", "status": "answered", "revision": 1, "questions": [{"id": "q1", "question": "一？"}]},
            {"token": "tok2", "topic_id": lead_tid, "chat_id": self.chat, "job_key": "k2", "job_id": 2,
             "origin": "project_ask", "status": "answered", "revision": 1, "questions": [{"id": "q2", "question": "二？"}]},
        ]
        shared = web_collect.Shared()
        collector = web_collect.Collector(SimpleNamespace(state_dir=self.state), shared=shared)

        with mock.patch.object(project_lead, "_inbox_rows", wraps=project_lead._inbox_rows) as spy:
            sources_fn = collector.question_sources(self.state, lead_tid, pid, questions, records)
            r1 = sources_fn(questions[0])
            r2 = sources_fn(questions[1])
            self.assertEqual(spy.call_count, 1)  # Single inbox scan for all cards!
            self.assertEqual([x[0] for x in r1], ["topic_b1"])
            self.assertEqual([x[0] for x in r2], ["topic_b2"])
            self.assertIn("tok1", shared.question_refs)
            self.assertIn("tok2", shared.question_refs)

        # Second build reuses Shared.question_refs with ZERO inbox scans, while reading fresh updated title.
        _make_topic(self.state, "topic_b1", self.chat, 401, "改名后的标题1",
                    project={"id": pid, "role": projects.MEMBER})
        with mock.patch.object(project_lead, "_inbox_rows", wraps=project_lead._inbox_rows) as spy2:
            sources_fn2 = collector.question_sources(self.state, lead_tid, pid, questions, records)
            fields = web_pairing.source_fields(questions[0], sources_fn2(questions[0]), self.state)
            self.assertEqual(spy2.call_count, 0)
            self.assertEqual(fields["source_topics"][0]["title"], "改名后的标题1")

    def test_collector_phases_and_pace_logging(self):
        collector = web_collect.Collector(SimpleNamespace(state_dir=self.state))
        t = [100.0]

        def fake_mono():
            return t[0]

        with mock.patch("covey.app.web_collect.time.monotonic", side_effect=fake_mono):
            collector.spent_at = 100.0
            collector.mark("board")
            t[0] = 100.25
            collector.mark("topic abcdef123456")
            t[0] = 100.75
            collector.mark("projects")
            t[0] = 101.0
            got = collector.phases()
        self.assertAlmostEqual(got["board"], 0.25, places=3)
        self.assertAlmostEqual(got["topics"], 0.50, places=3)
        self.assertAlmostEqual(got["projects"], 0.25, places=3)
        # Drained once: next call with no advance adds 0.
        self.assertEqual(collector.spent, {})

        lines = []
        clock = [0.0]
        pace = web_sync.Pace(lines.append, every=10.0, clock=lambda: clock[0])
        pace.note("push", 0.5, {"topics": 0.3, "projects": 0.2})
        clock[0] = 11.0
        pace.note("push", 0.4, {"topics": 0.2, "board": 0.1})
        self.assertTrue(any("web sync push steps=" in line for line in lines))
        self.assertTrue(any("web sync push phases " in line and "topics=" in line for line in lines))

    def test_top_level_topics_and_top_read_avoid_scanning_all_seen(self):
        pid = "projtop01"
        rec = projects.new_record(chat_id=self.chat, name="顶层专项", project_id=pid)
        projects.create(self.state, rec)
        lead_tid = projects.lead_topic_id(self.chat, pid)
        write_topic(self.state, topic_id=lead_tid, chat_id=self.chat, title="顶层专项", project={"id": pid, "role": projects.LEAD})
        butler_tid = butler.butler_topic_id(self.chat)

        seen = {f"ordinary_{i}": 9999.0 for i in range(500)}
        seen[butler_tid] = 120.0
        seen[lead_tid] = 250.0
        self.assertEqual(set(butler.top_level_topics(self.chat)), {butler_tid, lead_tid})
        with mock.patch.object(butler, "traits", side_effect=AssertionError("top_read must not call traits per seen topic")):
            self.assertEqual(board_read.top_read(seen, self.chat), 250.0)

    def test_project_items_preserves_steward_fields(self):
        sub_pid = "projsub99"
        sw_pid = "projstw99"
        sub_rec = projects.new_record(chat_id=self.chat, name="子专项99", project_id=sub_pid)
        projects.create(self.state, sub_rec)
        sw_rec = projects.new_record(chat_id=self.chat, name="幕僚长99", project_id=sw_pid)
        sw_rec["coordinating"] = [sub_pid]
        projects.create(self.state, sw_rec)

        collector = web_collect.Collector(SimpleNamespace(state_dir=self.state))
        items = collector.project_items(self.state, self.chat)
        phases = collector.phases()
        self.assertIn("projects", phases)
        sw_item = next(item for item in items if item["key"] == sw_pid)
        sw_data = sw_item["data"]
        self.assertTrue(sw_data.get("is_steward"))
        self.assertEqual(sw_data.get("coordinating_count"), 1)
        self.assertEqual(sw_data.get("coordinating"), [sub_pid])
        self.assertIn("answered_reviews", sw_data)


if __name__ == "__main__":
    unittest.main()
