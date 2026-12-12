"""A project's lead runs (docs/architecture.md 专项, app/project/project_lead.py, app/project/project_tools.py): its rules in layers and the
state pack, the inbox, when its session is built again, its turn (tools, the built-in ones narrowed, the message), its
tools as the MCP server lists them and the Bridge runs them, the line its card says, and that with COVEY_PROJECTS off
none of it changes anything."""
from __future__ import annotations

import dataclasses
import json
import re
import os
import shutil
import sys
import time
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import UNSET_OFF
from support import enter_context
from support.fake_backends import codex_context
from support.records import state_dir, write_job, write_topic
from support.butler import switch_on

from covey.app.butler import butler_handoff, butler_reply, butler as session, butler_tools
from covey.app.project import dispatch_cards, project_lead, project_tools
from covey.app.project import project_loop
from covey.app.project import projects as projects_app
from covey.app.butler.butler_tools import ButlerTools
from covey.backends.claude.argv import stream_argv
from covey.backends.claude.bridge import ClaudeBackend
from covey.core import butler_mcp, butler, butler_tool_specs, checkpoint, project_memory, project_proposals, projects, quota_hold
from covey.core import job_archive, memory_review, memstore
from covey.core.text import zi_count
from covey.core.jobs import find_job_record, job_key, job_path, read_job_record
from covey.core.topics import topic_file
from covey.core.harness import CONSULT, LEAD as HELD, READ, TOOL_LIMIT  # LEAD here is the lead topic's id.
from covey.core.butler_requests import Request
from covey.core.state import write_json

from test_butler_topics import ButlerTopicsCase

CHAT = "oc_owner_dm"
PID = "a1b2c3d4e5f6"
LEAD = projects.lead_topic_id(CHAT, PID)
ON = {projects.ENV: "1"}
NOW = 1_800_000_000.0
LEAD_NAMES = ["topics_list", "topics_search", "topic_read", "repos_list", "memory_search", "topics_switch",
              "project_topic_start", "project_topic_send", "project_topic_fork", "project_topic_stop", "project_note", "project_ask", "project_ask_close", "project_ask_butler",
              "project_goal", "project_remember", "project_memory_revise",
              "project_style", "project_finish"]


class Case(unittest.TestCase):
    """A state directory with the butler on and a project with its lead topic."""

    def setUp(self):
        self.state = state_dir(self)
        self.addCleanup(butler.configure_state, butler.configure_state(self.state))
        env = {name: value for name, value in os.environ.items() if not name.startswith(("COVEY_", "LARK_BRIDGE_"))}
        enter_context(self, mock.patch.dict(os.environ, {**env, **UNSET_OFF, **ON}, clear=True))
        switch_on(self)
        self.record = projects.create(self.state, projects.new_record(chat_id=CHAT, name="迁移账单", goal="把账单迁到新库，对账一致",
                                                                      project_id=PID, now=NOW))[0]
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(PID, projects.LEAD))
        self.logs = []

    def thread(self, topic_id, title, number, **job):
        write_topic(self.state, {"topic_id": topic_id}, topic_id=topic_id, chat_id=CHAT, harness_id="claude",
                    topic_number=number, origin={"title": title}, project=projects.project_field(PID, projects.MEMBER))
        projects.add_member(self.state, PID, topic_id)
        if job:
            write_job(self.state, f"k-{topic_id[:4]}", topic_id=topic_id, chat_id=CHAT, job_id=number, **job)

    def lead_job(self, key="lead-1", job_id=1, **fields):
        return write_job(self.state, key, topic_id=LEAD, chat_id=CHAT, job_id=job_id, **fields)

    def reload(self):
        return projects.read_record(self.state, PID)


class RulesTest(Case):
    def test_the_rules_are_layered_and_end_with_the_practice_layer(self):
        base = project_lead.lead_rules()
        self.assertTrue(base.startswith("[负责人规则]"))
        self.assertIn("这一轮只读", base)  # On whichever Harness the lead runs (core/harness.py LEAD).
        self.assertNotIn("Claude Code", base)
        self.assertIn("project_topic_start", base)
        self.assertNotIn("管家规则", base)
        self.assertTrue(project_lead.PRACTICE.startswith("[派活与提问]"))
        self.assertTrue(base.endswith(project_lead.PRACTICE))
        self.assertLess(base.index("汇报风格："), base.index("[派活与提问]"))
        self.assertLessEqual(len(project_lead.PRACTICE), 600)
        for words in ("派活前先核对", "不选的代价"):
            self.assertIn(words, project_lead.PRACTICE)
        self.assertNotIn("协作", project_lead.PRACTICE, "协作 is COVEY_COLLAB's name (docs/glossary.md)")
        other = project_lead.lead_rules(practice="专员做法层")
        self.assertIn("专员做法层", other)
        self.assertNotIn("[派活与提问]", other)
        self.assertNotIn("专员做法层", base)
        self.assertNotIn("[派活与提问]", project_lead.lead_rules(practice=""))

    def test_the_owners_turns_lead_with_a_conclusion_and_hand_work_out_in_one_line_a_topic(self):
        base = project_lead.lead_rules()
        # How a reply to the owner reads is in the message of a turn he is in (OWNER_NOTE), not in the rules that three of
        # four of a lead's turns (wake-ups, the owner absent) read too.
        self.assertNotIn("用户在场，这一轮回复直发给他", base)
        self.assertIn("用户在场，这一轮回复直发给他", project_lead.OWNER_NOTE)
        self.assertIn("第一行直接写结论或去向", project_lead.OWNER_NOTE)
        self.assertIn(project_lead.RECEIPT_LINE, project_lead.OWNER_NOTE)
        self.assertIn(project_lead.RECEIPT_LINE, project_lead.ANSWER_NOTE)
        self.assertIn("先一句话说顺不顺", project_lead.OWNER_NOTE)
        self.assertNotIn("对用户说“T12 出结果会直接发到这里”", base)
        self.assertIn("只写几行调度记录", base)  # What a wake-up turn writes stays in the rules.
        from covey.app.butler import butler_handoff, butler_projects

        handed = butler_projects.lead_prompt("迁移账单", "把预算改成两倍", butler_handoff.Asked(said=(("加预算", 0),)))
        self.assertIn("第一行写结论或去向", handed)
        self.assertIn("一个话题一行", handed)

    def test_without_autowake_the_rules_and_the_tool_say_no_turn_comes_when_a_topic_ends(self):
        # T647 P0-6: they promised "会有下一轮叫醒你" with COVEY_PROJECT_AUTOWAKE off, and the lead promised the owner to follow up.
        with mock.patch.dict(os.environ, {projects.ENV: "1", projects.AUTOWAKE_ENV: "1"}):
            self.assertIn(project_lead.WOKEN, project_lead.lead_rules())
        with mock.patch.dict(os.environ, {projects.ENV: "1", projects.AUTOWAKE_ENV: "0"}):
            rules = project_lead.lead_rules()
        self.assertNotIn(project_lead.WOKEN, rules)
        self.assertIn("话题有了结果不会叫醒你（没开叫醒负责人）：它的回执留在收件箱，用户下次找你时一起读", rules)

        def start(environ):
            return next(tool for tool in butler_tool_specs.lead_tools(environ) if tool["name"] == "project_topic_start")
        self.assertIn(butler_tool_specs.WOKEN, start({butler_tool_specs.AUTOWAKE_ENV: "1"})["description"])
        self.assertIn(butler_tool_specs.WOKEN, start({})["description"])  # Unset is on.
        off = start({butler_tool_specs.AUTOWAKE_ENV: "0"})["description"]
        self.assertNotIn(butler_tool_specs.WOKEN, off)
        self.assertIn(butler_tool_specs.NOT_WOKEN, off)
        self.assertIn(butler_tool_specs.WOKEN, start(None)["description"])  # No environment to tell from: as before.
        self.assertIn(butler_tool_specs.WOKEN, butler_tool_specs.PROJECT_TOOLS[0]["description"])  # Not changed in place.
        # The Bridge hands the switch to the lead's MCP server.
        with mock.patch.dict(os.environ, {projects.ENV: "1", projects.AUTOWAKE_ENV: "1"}):
            config = butler.mcp_config(self.state, self.state, "k", "python3", lead=PID)
        self.assertEqual(config["mcpServers"][butler.MCP_SERVER]["env"].get(projects.AUTOWAKE_ENV), "1")

    def test_a_comparison_the_owner_asks_for_is_two_topics_that_only_propose_and_a_summary(self):
        # By default a comparison stays one topic; only when the owner explicitly asks for different models to compare
        # independently (with a basis to switch models) does the lead open two proposal topics and summarize trade-offs.
        rules = project_lead.lead_rules()
        self.assertNotIn("readonly", rules)
        for words in ("评估或比较几种做法默认只开一个话题", "明确要求换不同模型独立对比", "开两个不同模型的只出方案话题",
                      "取舍依据", "未决问题"):
            self.assertIn(words, rules)

    def test_a_topic_saying_it_is_done_is_checked_before_the_project_is_finished(self):
        rules = project_lead.lead_rules()
        finish = next(line for line in rules.split("\n") if "project_finish" in line)
        for words in ("抽查关键产物", "检查点自检", "只提 PR 或合了没部署不算做完"):
            self.assertIn(words, finish)
        self.assertLess(finish.index("抽查关键产物"), finish.index("整理专项收进来的专项"))

    def test_the_rules_say_the_style_the_record_has(self):
        rules = project_lead.lead_rules({"report": "ask_only", "spawn": "保守"})  # An older record's spawn is read past.
        self.assertIn("只在需要用户定的时候说", rules)
        self.assertIn("可以并行开", rules)
        for words in ("同时最多", "派活“", "保守", "多开几个话题"):
            self.assertNotIn(words, rules)
        self.assertIn("只报里程碑和完成", project_lead.lead_rules())

    def test_a_bad_style_reads_as_the_default_and_the_filter_follows_it(self):
        self.assertEqual(project_lead.style_of({"style": {"report": "everything", "detail": "全"}}),
                         {"report": "milestones", "detail": "全"})
        self.assertEqual(project_lead.style_of({"style": {"spawn": "积极", "report": "verbose"}}),
                         {"report": "verbose", "detail": "简"})  # An older record's spawn is no error and not read.
        self.assertEqual(project_lead.style_of({}), project_lead.STYLE_DEFAULT)
        # What the owner is to decide is a project_ask card under every style (WAVE12 C4): no note kind ``ask`` goes out.
        table = {"ask_only": (), "milestones": ("milestone", "finish"), "each_thread": ("milestone", "finish", "thread"),
                 "verbose": ("milestone", "finish", "thread", "note")}
        for report, kinds in table.items():
            for kind in ("ask", "milestone", "finish", "thread", "note"):
                self.assertIs(project_lead.reportable({"report": report}, kind), kind in kinds, (report, kind))


class PackTest(Case):
    def test_a_new_session_gets_the_whole_pack_in_order(self):
        self.thread("ab" * 16, "导出旧账单", 41, status="running", phase="导出第 3 批")
        self.thread("cd" * 16, "写对账脚本", 42, status="done", final_text="脚本写好了\n放在 reconcile.py")
        projects.update(self.state, PID, lambda r: r.update(
            memory=[{"id": "m1", "kind": "pitfall", "text": "旧库时区是 UTC+0", "at": NOW}],
            decisions=[{"at": NOW, "text": "先迁 2024 年的账"}]))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True)
        order = [pack.index(part) for part in ("[专项状态：迁移账单]", "目标和完成标准", "话题（2 个，1 个没结束）",
                                               "专项记忆", "风格：", "近 1 条决定", "自上次唤醒以来的收件箱")]
        self.assertEqual(order, sorted(order))
        self.assertIn("把账单迁到新库，对账一致", pack)
        self.assertIn("T41 · 导出旧账单 · 在做 · 导出第 3 批", pack)
        self.assertIn("T42 · 写对账脚本 · 做完 · 脚本写好了 放在 reconcile.py", pack)  # Its reply's opening paragraph.
        code = project_lead.memory_codes(self.state, PID)["m1"]  # Its short code (core/memstore.py), given when first read.
        self.assertIn(f"[constraint] 旧库时区是 UTC+0 [{code}]", pack)  # An older release's entry in the record, under the kind's new name.
        self.assertIn("风格：report=milestones；detail=简\n", pack)
        self.assertIn("没有新的。", pack)

    def test_a_resumed_session_gets_what_changes_and_the_memory_every_turn(self):
        self.thread("ab" * 16, "导出旧账单", 41, status="running")
        projects.update(self.state, PID, lambda r: r.update(memory=[{"id": "m1", "kind": "fact", "text": "记忆里的话", "at": NOW}]))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=False)
        self.assertNotIn("目标和完成标准", pack)
        code = project_lead.memory_codes(self.state, PID)["m1"]
        self.assertIn(f"- [fact] 记忆里的话 [{code}]", pack)  # As a member topic reads it (core/memory.py project_view), every turn.
        self.assertIn("T41", pack)
        self.assertIn("风格：", pack)

    def test_the_decision_log_is_the_last_ten_and_a_thread_row_names_its_deliverables(self):
        checkpoint = self.state / "cp.json"
        write_json(checkpoint, {"artifacts": ["a.csv", "b.csv", "c.csv", "d.csv"]})
        self.thread("ab" * 16, "导出", 41, status="done", final_text="完成", checkpoint_path=str(checkpoint))
        projects.update(self.state, PID, lambda r: r.update(decisions=[{"at": NOW, "text": f"决定{n}"} for n in range(15)]))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True)
        self.assertIn("近 10 条决定", pack)
        self.assertIn("决定14", pack)
        self.assertIn("决定5", pack)
        self.assertNotIn("决定4\n", pack + "\n")
        self.assertIn("交付：a.csv；b.csv；c.csv", pack)
        self.assertNotIn("d.csv", pack)

    def test_a_resumed_session_is_told_what_the_library_has_new_since_its_previous_turn(self):
        # W2-C: the index came whole in the new session's pack only; a resumed one heard nothing of what came later.
        from covey.core import project_library

        self.thread("ab" * 16, "导出旧账单", 41)
        with mock.patch.dict(os.environ, {projects.MEMORY_ENV: "1"}):
            project_library.add_ref(self.state, PID, "path", "/absolute/old.csv", name="旧导出", topic_id="ab" * 16, now=NOW - 100)
            for n in range(6):
                project_library.add_ref(self.state, PID, "path", f"/absolute/out-{n}.csv", name=f"导出 {n}", topic_id="ab" * 16,
                                        now=NOW + n)
            pack = project_lead.state_pack(self.state, self.reload(), "lead-2", full=False, since=NOW - 1)
            self.assertIn("资料库新增 6 条（上一轮开始以来）：\n- 导出 5（话题的产物", pack)
            self.assertIn("T41）：/absolute/out-5.csv", pack)
            self.assertIn("- 另有 2 条（新会话的专项状态里列全）", pack)
            self.assertNotIn("旧导出", pack)
            added = pack[pack.index("资料库新增"):].split("\n\n")[0].splitlines()
            self.assertEqual(len(added) - 1, project_lead.LIBRARY_ADDED)  # Its lines, the head aside: at most five.
            self.assertNotIn("资料库新增", project_lead.state_pack(self.state, self.reload(), "lead-2", full=False, since=NOW + 10))
            self.assertNotIn("资料库新增", project_lead.state_pack(self.state, self.reload(), "lead-2", full=True))
        self.assertNotIn("资料库新增", project_lead.state_pack(self.state, self.reload(), "lead-2", full=False, since=NOW - 1))

    def test_a_project_without_threads_or_a_goal_says_so(self):
        projects.update(self.state, PID, lambda r: r.update(goal=""))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True)
        self.assertIn("话题（还没有）", pack)
        self.assertIn("用户没有写目标", pack)
        self.assertEqual(project_lead.library_index(self.state, PID), [])  # Nothing without COVEY_PROJECT_MEMORY=1.


class InboxTest(Case):
    def test_a_turn_takes_the_receipts_once_and_gets_them_again_when_it_is_the_same_turn(self):
        one = project_lead.add_receipt(self.state, PID, "thread_done", "T41 做完了", thread="ab" * 16, at=NOW)
        two = project_lead.add_receipt(self.state, PID, "owner_said", "用户说先停一下", at=NOW + 5)
        taken = project_lead.take_receipts(self.state, PID, "lead-1")
        self.assertEqual([item["id"] for item in taken], [one["id"], two["id"]])
        self.assertEqual([item["taken_by"] for item in taken], ["lead-1", "lead-1"])
        self.assertEqual(len(project_lead.take_receipts(self.state, PID, "lead-1")), 2)  # A retry of the same turn.
        self.lead_job("lead-1", status="done")
        self.assertEqual(project_lead.take_receipts(self.state, PID, "lead-2"), [])
        pack = project_lead.state_pack(self.state, self.reload(), "lead-3", full=False)
        self.assertIn("没有新的。", pack)

    def test_receipts_a_turn_that_failed_took_are_given_to_the_next(self):
        project_lead.add_receipt(self.state, PID, "thread_done", "T41 做完了", at=NOW)
        project_lead.take_receipts(self.state, PID, "lead-1")
        self.lead_job("lead-1", status="failed")
        taken = project_lead.take_receipts(self.state, PID, "lead-2")
        self.assertEqual([item["text"] for item in taken], ["T41 做完了"])
        pack = project_lead.state_pack(self.state, self.reload(), "lead-2", full=False)
        self.assertIn("T41 做完了", pack)
        self.assertIn("thread_done", pack)

    def test_a_turn_still_running_keeps_what_it_took(self):
        project_lead.add_receipt(self.state, PID, "thread_done", "x", at=NOW)
        project_lead.take_receipts(self.state, PID, "lead-1")
        self.lead_job("lead-1", status="running")
        self.assertEqual(project_lead.take_receipts(self.state, PID, "lead-2"), [])

    def test_receipts_a_turn_the_owner_stopped_took_stay_with_it_and_the_next_pack_says_how_many(self):
        # W2-C: his stop is not undone by a wake-up for the same receipts.
        from covey.app.project import project_loop

        self.thread("ab" * 16, "导出旧账单", 41)
        project_lead.add_receipt(self.state, PID, "thread_end", "T41 的任务 #3 做完", thread="ab" * 16, at=NOW)
        project_lead.add_receipt(self.state, PID, "owner_said", "用户说先停一下", at=NOW + 5)
        project_lead.take_receipts(self.state, PID, "lead-1")
        self.lead_job("lead-1", status="cancelled", cancel_requested_by="card")
        self.assertEqual(project_lead.take_receipts(self.state, PID, "lead-2"), [])
        self.assertEqual(project_loop.unread(self.state, PID), [])  # Nothing wakes the lead for them again.
        pack = project_lead.state_pack(self.state, self.reload(), "lead-2", full=False)
        self.assertIn("上一轮被用户停了，它拿到的 2 条回执没读完（不会再为它们叫醒你）：", pack)
        self.assertIn("thread_end（T41）：T41 的任务 #3 做完", pack)
        new = project_lead.add_receipt(self.state, PID, "thread_end", "T41 的任务 #4 做完", thread="ab" * 16, at=NOW + 9)
        self.assertEqual([item["id"] for item in project_loop.unread(self.state, PID)], [new["id"]])  # A new one wakes as ever.
        self.lead_job("lead-2", job_id=2, status="done")
        self.assertNotIn("上一轮被用户停了", project_lead.state_pack(self.state, self.reload(), "lead-3", full=False))

    def test_a_stop_not_the_owners_gives_the_receipts_back(self):
        for by in ("guard", "lead", ""):
            with self.subTest(by=by):
                item = project_lead.add_receipt(self.state, PID, "thread_end", f"x{by}", at=NOW)
                project_lead.take_receipts(self.state, PID, f"lead-{by}-1")
                self.lead_job(f"lead-{by}-1", status="cancelled", cancel_requested_by=by)
                self.assertIn(item["id"], [row["id"] for row in project_lead.take_receipts(self.state, PID, f"lead-{by}-2")])
                self.lead_job(f"lead-{by}-2", status="done")

    def test_a_full_inbox_gives_what_to_look_at_first_then_the_newest_and_counts_the_rest(self):
        question = project_lead.add_receipt(self.state, PID, "question", "T41 在问", at=NOW - 100)
        ends = [project_lead.add_receipt(self.state, PID, "thread_end", f"第 {n} 个", at=NOW + n) for n in range(25)]
        taken = project_lead.take_receipts(self.state, PID, "lead-1")
        self.assertEqual([item["id"] for item in taken], [question["id"], *(item["id"] for item in ends[6:])])  # Oldest first.
        self.assertEqual(taken.left, 6)
        peeked = project_lead.peek_receipts(self.state, PID)  # A consult reads what a turn would be given.
        self.assertEqual(([item["id"] for item in peeked], peeked.left), ([question["id"], *(item["id"] for item in ends[6:])], 6))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=False)
        self.assertIn("另有 6 条较早的回执这一轮没给，下一轮接着给。", pack)
        self.assertIn("第 24 个", pack)
        self.assertNotIn("第 5 个", pack)
        self.lead_job("lead-1", status="done")
        later = project_lead.take_receipts(self.state, PID, "lead-2")  # The next turn gets the rest.
        self.assertEqual(([item["id"] for item in later], later.left), ([item["id"] for item in ends[:6]], 0))

    def test_a_receipt_the_bridge_settled_takes_no_place_and_is_not_counted_as_left(self):
        # W2-C, two parts together: a question handed to the owner settles its receipt (app/project/triage.py settle_receipt) and a
        # full inbox gives the first and the newest with the rest counted (``chosen``): the settled one is neither.
        settled = project_lead.add_receipt(self.state, PID, "question", "T41 在问", at=NOW - 100)
        ends = [project_lead.add_receipt(self.state, PID, "thread_end", f"第 {n} 个", at=NOW + n) for n in range(22)]
        self.assertTrue(project_lead.settle_receipt(self.state, PID, settled["id"], "转给用户"))
        peeked = project_lead.peek_receipts(self.state, PID)
        self.assertEqual(([item["id"] for item in peeked], peeked.left), ([item["id"] for item in ends[2:]], 2))
        taken = project_lead.take_receipts(self.state, PID, "lead-1")
        self.assertEqual(([item["id"] for item in taken], taken.left), ([item["id"] for item in ends[2:]], 2))

    def test_a_receipt_names_its_topic_by_number(self):
        self.thread("ab" * 16, "导出旧账单", 41)
        item = project_lead.add_receipt(self.state, PID, "thread_end", "做完了", thread="ab" * 16, at=NOW)
        self.assertEqual(item["label"], "T41")
        self.assertNotIn("label", project_lead.add_receipt(self.state, PID, "stalled", "没动静", at=NOW))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=False)  # 协作 off: a line each.
        self.assertIn("thread_end（T41）：做完了", pack)
        self.assertNotIn("abababab", pack)

    def test_stopped_block_lists_every_receipt_from_an_owner_stopped_batch(self):
        for i in range(10):
            project_lead.add_receipt(self.state, PID, "thread_end", f"子话题结果 {i}", at=NOW + i)
        project_lead.take_receipts(self.state, PID, "lead-1")
        self.lead_job("lead-1", status="cancelled", cancel_requested_by="card")
        pack = project_lead.state_pack(self.state, self.reload(), "lead-2", full=False)
        self.assertIn("它拿到的 10 条回执没读完", pack)
        for i in range(10):
            self.assertIn(f"子话题结果 {i}", pack)
        self.assertNotIn("另有", pack)


class OwnerWordsTest(Case):
    def test_the_owners_words_to_a_lead_quiet_a_month_are_read_from_the_archive(self):
        self.lead_job("om_said", job_id=3, message_id="om_said", status="done", user_text="先把订单库迁了", created_at=NOW - 40 * 86400)
        lines = project_lead.owner_word_lines(self.state, self.reload())
        record = read_job_record(job_path(self.state, "om_said"))
        self.assertTrue(job_archive.archive_one(self.state, job_path(self.state, "om_said").name, job_archive.month_of(record),
                                                lambda current: True))
        self.assertEqual(project_lead.owner_word_lines(self.state, self.reload()), lines)
        self.assertIn("先把订单库迁了", lines[0])


class RebuildTest(Case):
    def last(self, **fields):
        self.lead_job("lead-1", status="done", model="claude-opus-5", timings={"execution_finished": NOW - 60}, **fields)

    def reason(self, model="claude-opus-5", now=NOW):
        return project_lead.rebuild(self.state, LEAD, "lead-2", model, now)[1]

    def test_a_first_turn_and_large_conversations_on_the_same_model_go_on(self):
        self.assertEqual(self.reason(), "")
        self.last(context_tokens=299_999)
        self.assertEqual(self.reason(), "")
        self.last(context_tokens=600_000)
        self.assertEqual(self.reason(), "")
        self.last(input_tokens=917_605, context_tokens=950_000)
        self.assertEqual(self.reason(), "")

    def test_idle_and_model(self):
        self.last(input_tokens=1000)
        self.assertEqual(self.reason(now=NOW - 60 + 24 * 3600), "")
        self.assertEqual(self.reason(now=NOW - 60 + 24 * 3600 + 1), "空闲超过 24 小时")
        self.assertIn("换了模型", self.reason(model="claude-sonnet-5"))
        self.assertEqual(self.reason(model=""), "")

    def test_a_lead_quiet_a_month_whose_last_turn_went_to_the_archive_is_rebuilt_for_its_idle_and_model(self):
        self.last(input_tokens=1000)
        record = read_job_record(job_path(self.state, "lead-1"))
        self.assertTrue(job_archive.archive_one(self.state, job_path(self.state, "lead-1").name, job_archive.month_of(record),
                                                lambda current: True))
        self.assertEqual(self.reason(now=NOW - 60 + 24 * 3600 + 1), "空闲超过 24 小时")
        self.assertIn("换了模型", self.reason(model="claude-sonnet-5"))
        self.assertEqual(job_archive.archived_count(self.state), 1)

    def test_many_turns_without_context_tokens_do_not_rebuild(self):
        self.last(input_tokens=400_000, session_id="sid-1")
        for number in range(2, 16):
            self.lead_job(f"lead-0{number}", job_id=100 + number, status="done", model="claude-opus-5",
                          session_id="sid-1", timings={"execution_finished": NOW - 60})
        self.assertEqual(project_lead.rebuild(self.state, LEAD, "lead-2", "claude-opus-5", NOW, "sid-1"), ("", ""))

    def test_every_lead_turn_records_why_its_session_is_new(self):
        runtime = SimpleNamespace(session_lock=__import__("threading").RLock(), log=self.logs.append)
        sessions = SimpleNamespace(clear_session=lambda ctx, revision, sid: True, capture_session=lambda ctx: (8, None))
        ctx = SimpleNamespace(state_dir=self.state, model="claude-opus-5")

        def turn(key, number, sid, model="claude-opus-5", now=NOW):
            job = SimpleNamespace(topic_id=LEAD, chat_id=CHAT, message_id=key, job_id=number, model=model)
            self.lead_job(key, job_id=number, status="running", model=model)
            project_lead.settle_session(ctx, job, sessions, runtime, 7, sid, now=now)
            return read_job_record(job_path(self.state, key)).get("session_rebuild_reason")

        self.assertEqual(turn("lead-1", 1, None), "")  # The first turn.
        self.lead_job("lead-1", job_id=1, status="done", model="claude-opus-5", context_tokens=600_000,
                      timings={"execution_finished": NOW - 60}, session_id="sid-1")
        self.assertEqual(turn("lead-2", 2, "sid-1"), "")  # High context stays on the session for native CLI compaction.
        self.lead_job("lead-2", job_id=2, status="done", model="claude-opus-5", context_tokens=600_000,
                      timings={"execution_finished": NOW - 60}, session_id="sid-1")
        self.assertEqual(turn("lead-3", 3, "sid-1", now=NOW + 25 * 3600), "idle")
        self.lead_job("lead-3", job_id=3, status="done", model="claude-opus-5", context_tokens=50_000,
                      timings={"execution_finished": NOW - 60}, session_id="sid-2")
        self.assertEqual(turn("lead-4", 4, "sid-2", model="claude-sonnet-5"), "model")
        self.lead_job("lead-4", job_id=4, status="failed", model="claude-sonnet-5", timings={"execution_finished": NOW - 60})
        self.assertEqual(turn("lead-5", 5, None, model="claude-sonnet-5"), "prev_failed")
        self.lead_job("lead-5", job_id=5, status="done", model="claude-sonnet-5", harness_id="agy", binding_revision=1,
                      context_tokens=10, timings={"execution_finished": NOW - 60})
        topic = json.loads(topic_file(self.state, LEAD).read_text()) if topic_file(self.state, LEAD).is_file() else {}
        write_json(topic_file(self.state, LEAD), {**topic, "harness_id": "claude", "binding_revision": 2})
        self.assertEqual(turn("lead-6", 6, None, model="claude-sonnet-5"), "binding")
        self.assertEqual(set(project_lead.REBUILD_CODES), {"", "tokens", "idle", "model", "binding", "prev_failed"})

    def test_settle_session_clears_the_pointer_and_logs_why(self):
        self.lead_job("lead-1", status="done", model="claude-opus-5", context_tokens=100_000,
                      timings={"execution_finished": NOW - 25 * 3600})
        job = SimpleNamespace(topic_id=LEAD, chat_id=CHAT, message_id="lead-2", job_id=2, model="claude-opus-5")
        calls = []
        sessions = SimpleNamespace(clear_session=lambda ctx, revision, sid: calls.append((revision, sid)) or True,
                                   capture_session=lambda ctx: (8, None))
        runtime = SimpleNamespace(session_lock=__import__("threading").RLock(), log=self.logs.append)
        ctx = SimpleNamespace(state_dir=self.state, model="claude-opus-5")
        self.assertEqual(project_lead.settle_session(ctx, job, sessions, runtime, 7, "sid-1", now=NOW), (8, None))
        self.assertEqual(calls, [(7, "sid-1")])
        self.assertTrue(any("lead session rebuilt" in line and "空闲超过 24 小时" in line for line in self.logs))

    def test_a_session_that_may_go_on_and_other_topics_are_not_touched(self):
        self.last(input_tokens=10)
        job = SimpleNamespace(topic_id=LEAD, chat_id=CHAT, message_id="lead-2", job_id=2, model="claude-opus-5")
        sessions = SimpleNamespace(clear_session=mock.Mock(), capture_session=mock.Mock())
        runtime = SimpleNamespace(session_lock=__import__("threading").RLock(), log=self.logs.append)
        ctx = SimpleNamespace(state_dir=self.state, model="claude-opus-5")
        self.assertEqual(project_lead.settle_session(ctx, job, sessions, runtime, 7, "sid-1"), (7, "sid-1"))
        self.assertEqual(project_lead.settle_session(ctx, job, sessions, runtime, 7, None), (7, None))
        other = SimpleNamespace(topic_id="ee" * 16, chat_id=CHAT, message_id="x", job_id=3, model="m")
        self.lead_job("lead-9", job_id=9, status="done", input_tokens=900_000)
        self.assertEqual(project_lead.settle_session(ctx, other, sessions, runtime, 7, "sid-1"), (7, "sid-1"))
        sessions.clear_session.assert_not_called()

    def test_with_the_switch_off_a_lead_topic_is_an_ordinary_one(self):
        self.last(input_tokens=900_000)
        job = SimpleNamespace(topic_id=LEAD, chat_id=CHAT, message_id="lead-2", job_id=2, model="m")
        sessions = SimpleNamespace(clear_session=mock.Mock(), capture_session=mock.Mock())
        ctx = SimpleNamespace(state_dir=self.state, model="m")
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            self.assertEqual(project_lead.settle_session(ctx, job, sessions, SimpleNamespace(), 7, "sid"), (7, "sid"))


class SessionPointerTest(unittest.TestCase):
    def test_clear_session_is_a_compare_and_set_of_the_pointer(self):
        import re
        import threading

        from covey.app.turns.sessions import Sessions
        from covey.core.session_state import capture_session_state

        root = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
        self.addCleanup(shutil.rmtree, root, True)
        sid = "11111111-1111-4111-8111-111111111111"
        ctx = SimpleNamespace(session_path=root / "session")
        pattern = re.compile(r"[0-9a-f-]{36}")
        sessions = Sessions(SimpleNamespace(spec=SimpleNamespace(session_pattern=pattern)),
                            runtime=SimpleNamespace(session_lock=threading.RLock()))
        ctx.session_path.write_text(sid)
        revision, found = capture_session_state(ctx.session_path, pattern)
        self.assertFalse(sessions.clear_session(ctx, revision + 5, sid))  # Another revision: left as it is.
        self.assertFalse(sessions.clear_session(ctx, revision, "22222222-2222-4222-8222-222222222222"))
        self.assertTrue(ctx.session_path.exists())
        self.assertTrue(sessions.clear_session(ctx, revision, found))
        self.assertFalse(ctx.session_path.exists())


class StartTurnTest(Case):
    """app/turns/worker.py ``_start_turn``: the lead's session pointer is dropped before the turn takes it."""

    def start(self, topic_id, sid, message_id="lead-2", job_id=2):
        import re
        import threading

        from covey.app.turns import worker
        from covey.app.turns.sessions import Sessions

        pattern = re.compile(r"[0-9a-f-]{36}")
        ctx = SimpleNamespace(state_dir=self.state, session_path=self.state / "session", model="claude-opus-5", topic_id=topic_id)
        ctx.session_path.write_text(sid)
        runtime = SimpleNamespace(session_lock=threading.RLock(), log=self.logs.append)
        sessions = Sessions(SimpleNamespace(spec=SimpleNamespace(session_pattern=pattern, name="claude")), runtime=runtime)
        job = SimpleNamespace(topic_id=topic_id, chat_id=CHAT, message_id=message_id, job_id=job_id, model="claude-opus-5")
        with mock.patch.object(worker, "timing"):
            return worker._start_turn(ctx, job, sessions=sessions, runtime=runtime, record_job_state=lambda *a, **k: None), job

    def test_large_previous_turn_resumes_and_idle_starts_a_new_lead_session(self):
        sid = "11111111-1111-4111-8111-111111111111"
        self.lead_job("lead-1", job_id=1, status="done", model="claude-opus-5", context_tokens=600_000,
                      timings={"execution_finished": time.time() - 60})
        write_job(self.state, "top-1", topic_id="ee" * 16, chat_id=CHAT, job_id=8, status="done", context_tokens=900_000,
                  timings={"execution_finished": time.time() - 25 * 3600})
        (_, session_id), job = self.start(LEAD, sid, "lead-2", 2)
        self.assertEqual((session_id, job.session_id), (sid, sid))
        # Idle over 24h still starts a new session for the lead while ordinary topics keep theirs.
        self.lead_job("lead-idle", job_id=3, status="done", model="claude-opus-5", context_tokens=100_000,
                      timings={"execution_finished": time.time() - 25 * 3600})
        (_, session_id), job = self.start(LEAD, sid, "lead-4", 4)
        self.assertIsNone(session_id)
        self.assertIsNone(job.session_id)
        self.assertFalse((self.state / "session").exists())
        (_, session_id), job = self.start("ee" * 16, sid, "top-2", 9)
        self.assertEqual((session_id, job.session_id), (sid, sid))

    def test_a_small_recent_one_resumes(self):
        sid = "11111111-1111-4111-8111-111111111111"
        self.lead_job("lead-1", status="done", model="claude-opus-5", input_tokens=1000,
                      timings={"execution_finished": time.time() - 60})
        (_, session_id), _ = self.start(LEAD, sid)
        self.assertEqual(session_id, sid)


class TurnTest(Case):
    def context(self, **options):
        return dataclasses.replace(codex_context(self.state, "stream-json"), state_dir=self.state, options=options)

    def job(self, **fields):
        return SimpleNamespace(topic_id=LEAD, chat_id=CHAT, message_id="lead-1", job_id=1, kind="chat", **fields)

    def run_turn(self, session_id=None, **fields):
        return session.butler_turn(self.context(), self.job(**fields), "叫醒", session_id, mock.Mock(), self.logs.append)

    def test_a_lead_turn_has_its_tools_narrowed_and_its_message_headed_by_rules_and_pack(self):
        ctx, message = self.run_turn()
        self.assertEqual(ctx.options[TOOL_LIMIT], HELD)  # Held to reading on any Harness (core/harness.py LEAD).
        self.assertNotIn("tools", ctx.options)
        server = ctx.options["mcp_config"]["mcpServers"][butler.MCP_SERVER]
        self.assertEqual(server["env"][butler.LEAD_ENV], PID)
        self.assertEqual(server["env"][butler.JOB_ENV], job_key("lead-1", 1))
        self.assertTrue(message.startswith("[负责人规则]"))
        self.assertLess(message.index("[专项状态：迁移账单]"), message.rindex("叫醒"))
        self.assertTrue(message.endswith("叫醒"))
        self.assertNotIn("[管家规则]", message)
        self.assertNotIn("compact_instructions", ctx.options)  # No compaction: the session is rebuilt from the disk.
        self.assertIn("把账单迁到新库", message)

    def test_a_turn_after_the_owners_answer_says_its_reply_goes_to_him_and_how_it_reads(self):
        """T1086: after his answer to the lead's question the lead heard only 用户补充回答 and wrote him 300 to 1500 characters
        of “收到，已派 T× 开工”. That turn's message now says its reply goes to him, conclusion or where the work went first,
        one line a topic; a turn of any other source does not."""
        from covey.core import turn_source

        _, message = self.run_turn(turn_source=turn_source.stamp(turn_source.ANSWER))
        self.assertIn(project_lead.ANSWER_NOTE, message)
        self.assertLess(message.index(project_lead.ANSWER_NOTE), message.rindex("叫醒"))
        self.assertTrue(message.endswith("叫醒"))
        self.assertIn("回复会发给他", project_lead.ANSWER_NOTE)
        self.assertIn("→ T12：", project_lead.ANSWER_NOTE)
        for source in ({}, turn_source.stamp(turn_source.WAKE), turn_source.stamp(turn_source.RELAY, via="butler")):
            _, message = self.run_turn(turn_source=source)
            self.assertNotIn(project_lead.ANSWER_NOTE, message)

    def test_only_a_turn_the_owner_is_in_says_how_a_reply_to_him_reads(self):
        """Three of four of a lead's turns are wake-ups the owner is not in, whose reply goes to no one: how a reply to him
        reads (OWNER_NOTE) is in his turns' message, never in the rules every turn reads."""
        from covey.core import turn_source

        _, message = self.run_turn(turn_source=turn_source.stamp(turn_source.WAKE))
        self.assertNotIn(project_lead.OWNER_NOTE, message)
        self.assertNotIn("用户在场，这一轮回复直发给他", message)
        for source in ({}, turn_source.stamp(turn_source.RELAY, via="butler")):  # His own message, or the butler's relay of it.
            _, message = self.run_turn(turn_source=source)
            self.assertIn(project_lead.OWNER_NOTE, message)
            self.assertTrue(message.endswith("叫醒"))
        _, message = self.run_turn(turn_source=turn_source.stamp(turn_source.ANSWER))
        self.assertNotIn(project_lead.OWNER_NOTE, message)  # ANSWER_NOTE says it for an answered card.
        self.assertNotIn(project_lead.OWNER_NOTE, project_lead.lead_rules())

    def test_a_stricter_limit_the_turn_has_stays_and_a_turn_without_one_takes_the_leads(self):
        from covey.core.harness import PROXY
        for limit in (CONSULT, PROXY, READ):
            with self.subTest(limit=limit):
                self.assertEqual(project_lead.held(self.context(**{TOOL_LIMIT: limit})).options[TOOL_LIMIT], limit)
        self.assertEqual(project_lead.held(self.context()).options[TOOL_LIMIT], HELD)

    def test_a_resumed_lead_gets_the_changing_parts_only(self):
        _, message = self.run_turn(session_id="sid")
        self.assertNotIn("把账单迁到新库", message)
        self.assertIn("话题（还没有）", message)

    def test_a_leads_rules_at_the_system_level_leave_its_message_and_the_pack_goes_whole_when_the_session_lost_it(self):
        # WAVE12 C9 (11-28): with the rules at the system level (a plan, app/memory/rules_sent.py) the lead's own go there too.
        from covey.app.memory import rules_sent

        held_on = self.job(rules_plan=rules_sent.Plan(rules_sent.SYSTEM, "", "v1", "compaction"))
        _, message = session.butler_turn(self.context(), held_on, "叫醒", "sid", mock.Mock(), self.logs.append)
        self.assertNotIn("[负责人规则]", message)
        self.assertTrue(message.startswith("[专项状态：迁移账单]"))
        self.assertNotIn("把账单迁到新库", message)
        self.assertEqual(held_on.pack_pending["project"], PID)
        lost = self.job(rules_plan=rules_sent.Plan(rules_sent.SYSTEM, "", "v1", "compaction", intact=False))
        _, message = session.butler_turn(self.context(), lost, "叫醒", "sid", mock.Mock(), self.logs.append)
        self.assertNotIn("[负责人规则]", message)
        self.assertIn("把账单迁到新库", message)  # The goal: the whole pack after a compaction.

    def test_native_compaction_or_context_drop_resends_full_pack_and_keeps_pinned_rules(self):
        from covey.app.memory import rules_sent
        from covey.core import project_library

        ctx = dataclasses.replace(self.context(), topic_id=LEAD, model="gemini-4-neon")
        job_rec = self.job(result_backend="agy")
        old_rules, new_rules = "old rules", "new rules"
        old_ver, new_ver = rules_sent.version(old_rules), rules_sent.version(new_rules)
        rules_sent.record(ctx, job_rec, "sid", rules_sent.Plan(rules_sent.SYSTEM, "new_session", old_ver,
                                                               rules_sent.REREAD, True, text=old_rules))
        project_library.add_ref(self.state, PID, "link", "https://example.com/old-doc", name="old-doc.md", now=NOW - 3600)
        self.lead_job("lead-prev", job_id=1, status="done", model="gemini-4-neon", session_id="sid",
                      timings={"backend_started": NOW - 120, "execution_finished": NOW - 60})

        # Both an explicit native compaction count and an unannounced >30% context drop mark intact=False,
        # resending the full state pack and delivering new rules via OVERRIDE while keeping the pinned prefix hot.
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_MEMORY": "1"}):
            for prev, before in (({"status": "done", "compactions": 1, "context_tokens": 220_000}, {"context_tokens": 200_000}),
                                 ({"status": "done", "context_tokens": 220_000}, {"context_tokens": 490_000})):
                plan = rules_sent.make(ctx, job_rec, "sid", current=new_ver, refresh=rules_sent.REREAD,
                                       previous=prev, before=before, text=new_rules)
                self.assertFalse(plan.intact)
                self.assertEqual(plan.mode, rules_sent.OVERRIDE)
                self.assertEqual(plan.pinned, old_rules)
                next_job = SimpleNamespace(topic_id=LEAD, chat_id=CHAT, message_id="lead-2", job_id=2, kind="chat",
                                           rules_plan=plan)
                _, message = session.butler_turn(ctx, next_job, "继续", "sid", mock.Mock(), self.logs.append)
                self.assertIn("把账单迁到新库", message)
                self.assertIn("old-doc.md", message)

    def test_a_lead_whose_record_is_gone_goes_on_unchanged_and_says_so(self):
        projects.record_path(self.state, PID).unlink()
        ctx, message = self.run_turn()
        self.assertEqual(message, "叫醒")
        self.assertNotIn("mcp_config", ctx.options)
        self.assertEqual(ctx.options[TOOL_LIMIT], HELD)  # Still a lead: it reads, it changes nothing.
        self.assertTrue(any("without a project record" in line for line in self.logs))

    def test_the_butler_turn_has_no_project_tools(self):
        main = SimpleNamespace(topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT, message_id="om_1", job_id=3, kind="chat")
        with mock.patch.object(session, "take_snapshot", return_value="SNAP"):
            ctx, message = session.butler_turn(self.context(), main, "你好", None, mock.Mock(), self.logs.append)
        server = ctx.options["mcp_config"]["mcpServers"][butler.MCP_SERVER]
        self.assertNotIn(butler.LEAD_ENV, server["env"])
        self.assertNotIn("tools", ctx.options)
        self.assertIn("compact_instructions", ctx.options)
        self.assertTrue(message.startswith("[管家规则]"))

    def test_a_lead_turn_of_a_stopped_butler_is_not_one(self):
        switch_on(self, "0")
        ctx, message = self.run_turn()
        self.assertEqual(message, "叫醒")
        self.assertNotIn("tools", ctx.options)

    def test_the_lead_has_no_compaction_request(self):
        compaction = mock.Mock()
        job = self.job(tool_trace=SimpleNamespace(context_tokens=10 ** 7))
        session.compact_butler(compaction, self.context(), job)
        compaction.set_requested.assert_not_called()


class ConfigTest(Case):
    def test_the_lead_environment_is_handed_on_only_with_the_switch_on_and_a_lead(self):
        plain = butler.mcp_config(Path("/r"), self.state, "k", sys.executable)
        self.assertNotIn(butler.LEAD_ENV, plain["mcpServers"]["bridge"]["env"])
        lead = butler.mcp_config(Path("/r"), self.state, "k", sys.executable, lead=PID)
        self.assertEqual(lead["mcpServers"]["bridge"]["env"][butler.LEAD_ENV], PID)
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            off = butler.mcp_config(Path("/r"), self.state, "k", sys.executable, lead=PID)
            plain_off = butler.mcp_config(Path("/r"), self.state, "k", sys.executable)
        # With the switch off the lead's variable is not handed on, and the server is told it is off (unset would mean on).
        self.assertNotIn(butler.LEAD_ENV, off["mcpServers"]["bridge"]["env"])
        self.assertEqual(off["mcpServers"]["bridge"]["env"][projects.ENV], "0")
        self.assertEqual(plain["mcpServers"]["bridge"]["env"][projects.ENV], "1")
        self.assertEqual(plain_off["mcpServers"]["bridge"]["env"][projects.ENV], "0")

    def test_the_server_lists_the_leads_tools_when_told_and_the_butlers_otherwise(self):
        names = lambda env: [tool["name"] for tool in butler_mcp.tool_list(env)]  # noqa: E731
        off = {"COVEY_PROJECT_TRIAGE": "0", "COVEY_TOPIC_FIRST": "0", "COVEY_PROJECTS": "0", "COVEY_PROJECT_TIDY": "off", "COVEY_KNOWLEDGE": "0", "COVEY_BUTLER_RULES": "0", "COVEY_COLLAB": "0"}
        self.assertEqual(names({butler.LEAD_ENV: PID, **off, "COVEY_PROJECTS": "1"}), LEAD_NAMES)
        self.assertEqual(names(off), list(butler_tool_specs.NAMES))
        self.assertFalse(set(butler_tool_specs.PROJECT_NAMES) & set(names({**off, "COVEY_KNOWLEDGE": "1", "COVEY_BUTLER_RULES": "1"})))
        self.assertNotIn("project_answer", names({butler.LEAD_ENV: PID, **off}))  # Triage off: defined, not listed.
        self.assertNotIn("project_escalate", names({butler.LEAD_ENV: PID, **off}))
        self.assertNotIn("project_answer", names({butler.LEAD_ENV: PID, "COVEY_TOPIC_FIRST": "0"}))  # Unset triage is off.
        self.assertIn("project_answer", names({butler.LEAD_ENV: PID, "COVEY_PROJECT_TRIAGE": "1"}))
        self.assertEqual(butler_tool_specs.listed(off), butler_tool_specs.TOOLS)

    def test_the_lead_has_none_of_the_tools_that_start_topics_for_the_owner_or_change_settings(self):
        listed = set(names["name"] for names in butler_tool_specs.lead_tools())
        self.assertFalse(listed & {"topic_start", "topic_send", "topic_fork", "question_answer", "principle_save",
                                   "topic_priority"})

    def test_a_call_to_a_project_tool_outside_a_lead_session_is_refused_by_the_server(self):
        server = butler_mcp.Server({butler.STATE_ENV: str(self.state), butler.JOB_ENV: "k"}, submit=mock.Mock())
        answer = server.call({"name": "project_note", "arguments": {"text": "x"}})
        self.assertTrue(answer["isError"])
        self.assertIn("没有开 project_note", answer["content"][0]["text"])
        server.submit.assert_not_called()
        lead = butler_mcp.Server({butler.STATE_ENV: str(self.state), butler.JOB_ENV: "k", butler.LEAD_ENV: PID, "COVEY_PROJECT_TRIAGE": "0"},
                               submit=mock.Mock(return_value={"ok": True, "text": "好"}))
        self.assertFalse(lead.call({"name": "project_note", "arguments": {"text": "x"}})["isError"])
        self.assertTrue(lead.call({"name": "project_answer", "arguments": {}})["isError"])  # Not listed: not callable.


class ArgvTest(Case):
    def argv(self, **options):
        ctx = dataclasses.replace(codex_context(self.state, "stream-json"), options=options)
        return stream_argv(ClaudeBackend(), ctx)

    def test_a_lead_turn_gets_a_tools_whitelist_beside_the_mcp_tools(self):
        config = {"mcpServers": {"bridge": {}}}
        argv = self.argv(mcp_config=config, **{TOOL_LIMIT: HELD})
        self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob")
        self.assertEqual(argv[argv.index("--allowedTools") + 1], "mcp__bridge")
        self.assertIn("--mcp-config", argv)

    def test_without_the_option_there_is_no_tools_flag_and_the_butlers_argv_is_as_it_was(self):
        self.assertNotIn("--tools", self.argv())
        self.assertNotIn("--tools", self.argv(mcp_config={"mcpServers": {"bridge": {}}}))


class ToolsCase(ButlerTopicsCase):
    """The handlers against a live Bridge world: a lead's job, its project, the topics it opens."""

    def setUp(self):
        super().setUp()
        self.state = self.ctx.state_dir
        enter_context(self, mock.patch.dict(os.environ, ON))
        switch_on(self)
        self.record = projects.create(self.state, projects.new_record(chat_id=CHAT, name="迁移账单", goal="目标",
                                                                      project_id=PID, now=NOW))[0]
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(PID, projects.LEAD))
        write_job(self.state, "lead-job", topic_id=LEAD, chat_id=CHAT, job_id=1, status="running",
                  message_id="lead-pid-1", user_text="收件箱：T41 做完了")

    def tool(self, name, job="lead-job", request_id=None, **args):
        request = Request(request_id or f"r{next(self.ids)}", name, args, job, 0.0)
        return butler_tools.TOOLS[name](self.env, request)

    def refused(self, name, **args):
        answer = ButlerTools(self.env, butler_tools.TOOLS).execute(Request("rx", name, args, "lead-job", 0.0))
        self.assertFalse(answer["ok"], answer)
        return answer["text"]

    def reload(self):
        return projects.read_record(self.state, PID)


class ToolNamesTest(ToolsCase):
    """project_thread_start and project_thread_send became project_topic_start and project_topic_send (2026-11-16): the list
    names only the new ones, a call under an old name still runs (a session that began earlier, an older server)."""

    def test_the_list_has_only_the_new_names_and_a_call_under_an_old_one_runs_as_the_new(self):
        listed = [tool["name"] for tool in butler_mcp.tool_list({butler.LEAD_ENV: PID})]
        self.assertIn("project_topic_start", listed)
        self.assertIn("project_topic_send", listed)
        self.assertFalse({"project_thread_start", "project_thread_send"} & set(listed))
        sent = []
        server = butler_mcp.Server({butler.STATE_ENV: "/s", butler.JOB_ENV: "k", butler.LEAD_ENV: PID},
                                   submit=lambda state, name, args, job_key: sent.append(name) or {"ok": True, "text": "好"})
        for old, new in (("project_thread_start", "project_topic_start"), ("project_thread_send", "project_topic_send")):
            answer = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": old, "arguments": {}}})
            self.assertFalse(answer["result"]["isError"], answer)
            self.assertEqual(sent[-1], new)
        self.assertEqual(butler_tool_specs.current_name("topic_start"), "topic_start")

    def test_a_request_file_an_older_server_wrote_under_an_old_name_is_read_under_the_new(self):
        from covey.core import butler_requests
        for old, new in (("project_thread_start", "project_topic_start"), ("project_thread_send", "project_topic_send")):
            path = butler_requests.folder(self.state) / f"{old}.json"
            butler_requests._write(path, {"id": old, "tool": old, "args": {}, "job_key": "lead-job", "created_at": time.time()})
            self.assertEqual(butler_requests._request(path).tool, new)
            self.assertIn(new, butler_tools.TOOLS)
            self.assertNotIn(old, butler_tools.TOOLS)


class MemberToolsTest(ToolsCase):
    def start(self, request_id=None, **args):
        fields = dict(title="导出旧账单", prompt="把旧库 2024 年账单导成 csv", workspace="project", readonly=True, why="脚本在这个仓库")
        fields.update(args)
        return self.tool("project_topic_start", request_id=request_id, **fields)

    def test_a_thread_is_opened_marked_as_the_projects_and_recorded_before_its_first_turn(self):
        answer = self.start("r1")
        self.assertTrue(answer["ok"], answer)
        topic = answer["data"]["topic_id"]
        data = json.loads((self.state / "topics" / topic / "topic.json").read_text())
        self.assertEqual(data["project"], {"id": PID, "role": "thread"})
        self.assertEqual(self.reload()["threads"], [topic])
        self.assertTrue(projects.is_member_topic(self.state, topic))
        # The first turn waits in the queue: the thread's marker was written with its binding, not after.
        job = self.job("r1")
        self.assertEqual(job.topic_id, topic)
        self.assertEqual(projects.cells(self.state, CHAT), {topic: LEAD})

    def test_the_wake_up_message_is_not_quoted_to_the_thread_as_the_owners_words(self):
        self.assertTrue(self.start("r1")["ok"])
        job = self.job("r1")
        self.assertEqual(job.user_text, "把旧库 2024 年账单导成 csv")  # The card shows the task, not 收件箱：T41 做完了.
        self.assertIn("属于专项「迁移账单」", job.prompt_text)
        self.assertNotIn("用户原话", job.prompt_text)
        self.assertNotIn("收件箱", job.prompt_text)
        self.assertNotIn("管家", job.prompt_text)

    def test_the_same_request_again_opens_nothing_new(self):
        first = self.start("r1")
        second = self.start("r1")
        self.assertEqual(first["data"]["topic_id"], second["data"]["topic_id"])
        self.assertEqual(len(self.reload()["threads"]), 1)

    def test_numbered_duplicate_on_same_model_in_one_turn_reuses_first_topic(self):
        task = "评估选表与选镜像的职责边界，整理当前链路的重复查询和缓存失效风险，给出推荐分工方案。"
        with mock.patch.object(project_tools.lead_thread, "handed") as handed:
            first = self.start("dup1", title="评估选表与选镜像的分工（一）", prompt=task, why="方案对比一")
            second = self.start("dup2", title="评估选表与选镜像的分工（二）", prompt=task, why="方案对比二")
        self.assertTrue(first["ok"], first)
        self.assertTrue(second["ok"], second)
        self.assertTrue(second["data"].get("repeated"), second)
        self.assertEqual(second["data"]["topic_id"], first["data"]["topic_id"])
        self.assertEqual(len(self.reload()["threads"]), 1)
        self.assertEqual(self.app.messenger.create_and_send_card.call_count, 1)
        self.assertEqual(handed.call_count, 1)
        self.assertIn("没有再开重复话题", second["text"])

    def test_numbered_suffix_with_distinct_prompts_opens_both_topics(self):
        first = self.start("split1", title="数据迁移改造（一）", prompt="把历史用户表 schema 迁移到新库并补齐唯一索引，验证写入兼容。")
        second = self.start("split2", title="数据迁移改造（二）", prompt="重写订单结算查询接口并跑全量对账脚本，确认响应延迟达标。")
        self.assertTrue(first["ok"] and second["ok"])
        self.assertNotEqual(first["data"]["topic_id"], second["data"]["topic_id"])
        self.assertFalse(second["data"].get("repeated"))
        self.assertEqual(len(self.reload()["threads"]), 2)

    def test_numbered_duplicate_on_different_models_opens_both_topics(self):
        task = "评估选表与选镜像的职责边界，整理当前链路的重复查询和缓存失效风险，给出推荐分工方案。"
        first = self.start("mm1", title="评估选表与选镜像的分工（一）", prompt=task)
        second = self.start("mm2", title="评估选表与选镜像的分工（二）", prompt=task, harness="claude")
        self.assertTrue(first["ok"] and second["ok"], (first, second))
        self.assertNotEqual(first["data"]["topic_id"], second["data"]["topic_id"])
        self.assertFalse(second["data"].get("repeated"))
        self.assertEqual(len(self.reload()["threads"]), 2)

    def test_same_task_across_retry_chain_and_active_project_turn_is_deduplicated(self):
        task = "评估选表与选镜像的职责边界，整理当前链路的重复查询和缓存失效风险，给出推荐分工方案。"
        first = self.start("live1", title="评估选表与选镜像的分工（一）", prompt=task)
        self.assertTrue(first["ok"], first)
        write_job(self.state, "main-" + butler_topics_token("live1"), topic_id=first["data"]["topic_id"],
                  chat_id=CHAT, status="running", phase="分析分工")
        # A retry of the lead turn with a new job_key still deduplicates.
        write_job(self.state, "lead-job-retry", topic_id=LEAD, chat_id=CHAT, job_id=2, status="running",
                  message_id="lead-pid-2", retry_of="lead-job")
        retried = self.tool("project_topic_start", job="lead-job-retry", request_id="live2",
                            title="评估选表与选镜像的分工（二）", prompt=task, workspace="project", why="重试")
        self.assertTrue(retried["ok"] and retried["data"].get("repeated"), retried)
        self.assertEqual(retried["data"]["topic_id"], first["data"]["topic_id"])
        # An unrelated later wake-up turn also deduplicates while the first topic is still live.
        write_job(self.state, "lead-job-wake2", topic_id=LEAD, chat_id=CHAT, job_id=3, status="running",
                  message_id="lead-pid-3")
        woken = self.tool("project_topic_start", job="lead-job-wake2", request_id="live3",
                          title="评估选表与选镜像的分工（二）",
                          prompt="请从另一视角评估选表与选镜像的职责边界，整理当前链路的重复查询和缓存失效风险，给出推荐分工方案。",
                          workspace="project", why="再派一次")
        self.assertTrue(woken["ok"] and woken["data"].get("repeated"), woken)
        self.assertEqual(woken["data"]["topic_id"], first["data"]["topic_id"])
        self.assertEqual(len(self.reload()["threads"]), 1)
        # Once the first topic has ended (failed/cancelled), a fresh separate wake-up turn may re-open the task.
        write_job(self.state, "main-" + butler_topics_token("live1"), topic_id=first["data"]["topic_id"],
                  chat_id=CHAT, status="failed")
        reopened = self.tool("project_topic_start", job="lead-job-wake2", request_id="live4",
                             title="评估选表与选镜像的分工（二）", prompt=task, workspace="project", why="失败后重开")
        self.assertTrue(reopened["ok"] and not reopened["data"].get("repeated"), reopened)
        self.assertNotEqual(reopened["data"]["topic_id"], first["data"]["topic_id"])
        self.assertEqual(len(self.reload()["threads"]), 2)

    def test_no_dispatch_card_is_made_for_a_lead(self):
        with mock.patch.dict(os.environ, {dispatch_cards.ENV: "1"}), \
                mock.patch.object(dispatch_cards, "created") as created:
            self.start("r1")
        created.assert_not_called()

    def test_the_butlers_own_topic_start_is_still_no_thread(self):
        answer = self.call("topic_start", "m1", title="查日志", prompt="看看", workspace="project", readonly=True,
                           user_requested=False, why="x")
        self.assertTrue(answer["ok"], answer)
        data = json.loads((self.state / "topics" / answer["data"]["topic_id"] / "topic.json").read_text())
        self.assertNotIn("project", data)

    def test_more_than_four_threads_work_at_once_whatever_an_older_style_said(self):
        projects.update(self.state, PID, lambda r: r.update(style={"spawn": "保守"}))  # An older record's 派活.
        for n in range(1, 7):
            answer = self.start(f"r{n}", title=f"第 {n} 件")
            self.assertTrue(answer["ok"], answer)
            write_job(self.state, "main-" + butler_topics_token(f"r{n}"), status="running", phase="做事")
        record = self.reload()
        self.assertEqual(len(record["threads"]), 6)
        self.assertEqual(len(project_lead.live_members(self.state, record)), 6)

    def test_finishing_counts_a_topic_waiting_for_the_owner_as_live(self):
        self.start("r1")
        write_job(self.state, "main-" + butler_topics_token("r1"), status="waiting_user", status_message="等你回答")
        self.start("r2", title="另一件")
        self.assertEqual(len(project_lead.live_members(self.state, self.reload())), 2)

    def test_a_failed_start_says_so_and_records_nothing(self):
        answer = self.start("r1", workspace="nowhere")
        self.assertFalse(answer["ok"])
        self.assertTrue(answer["text"].startswith("没有开出话题："))
        self.assertEqual(self.reload()["threads"], [])

    def test_a_paused_or_finished_project_opens_no_thread_and_says_what_comes_next(self):
        projects.set_state(self.state, PID, projects.PAUSED)
        self.assertIn("专项现在是停住，不能开新话题", self.refused("project_topic_start", title="x", prompt="y", workspace="project",
                                                       readonly=True, why="z"))
        projects.set_state(self.state, PID, projects.DONE)
        words = self.refused("project_topic_start", title="x", prompt="y", workspace="project", readonly=True, why="z")
        self.assertIn("做完（已收尾）", words)
        self.assertIn("自动重开", words)


def butler_topics_token(request_id):
    from covey.core import butler_opened

    return butler_opened.request_token(SimpleNamespace(id=request_id))


class SendToolsTest(ToolsCase):
    def opened(self):
        data = self.tool("project_topic_start", request_id="open", title="导出", prompt="导出账单", workspace="project",
                         readonly=True, why="x")["data"]
        return data, self.job("open")

    def test_a_stopped_thread_gets_its_next_turn_from_the_lead(self):
        data, job = self.opened()
        self.app.runtime.unregister_reply_job(job)
        write_job(self.state, job.message_id, status="done")
        answer = self.tool("project_topic_send", request_id="s1", thread=data["label"], text="再核对一遍金额", note="对账时发现的")
        self.assertTrue(answer["ok"], answer)
        nxt = self.job("s1")
        self.assertEqual((nxt.user_text, nxt.topic_id), ("再核对一遍金额", data["topic_id"]))
        self.assertIn("负责人把下一件事交给你", nxt.prompt_text)
        self.assertNotIn("管家转来你的", nxt.prompt_text)

    def test_a_running_thread_takes_it_as_a_supplement(self):
        data, job = self.opened()
        job.execution_started = True
        job.backend_control = SimpleNamespace(steer=mock.Mock(return_value=None), remote=False)
        # Default delivery queues behind the running turn without interrupting it.
        queued = self.tool("project_topic_send", request_id="q1", thread=data["topic_id"], text="顺便导出 2023 年的")
        self.assertTrue(queued["ok"], queued)
        self.assertFalse(queued["data"].get("steered"), queued)
        self.assertTrue(queued["data"].get("queued"), queued)
        self.assertEqual(queued["data"].get("after_job_id"), job.job_id)
        job.backend_control.steer.assert_not_called()
        self.assertIn("负责人把下一件事交给你", self.job("q1").prompt_text)
        # Explicit delivery=steer with reuse=fix supplements the running turn directly.
        answer = self.tool("project_topic_send", request_id="s1", thread=data["topic_id"],
                           text="先改一下过滤条件", delivery="steer", reuse="fix")
        self.assertTrue(answer["ok"], answer)
        self.assertTrue(answer["data"].get("steered"), answer)
        sent = job.backend_control.steer.call_args.args[0]
        self.assertIn("专项「迁移账单」的负责人给", sent)
        self.assertNotIn("管家转来", sent)

    def ordinary(self, root, number, **fields):
        """An ordinary topic of the owner's private chat whose root message is ``root``: its id as the Bridge derives it."""
        from covey.app.topics import topic_target

        topic = topic_target(self.app.topics.apps["claude"], CHAT, {"root_id": root}).topic_id  # Writes its topic.json.
        path = self.state / "topics" / topic / "topic.json"
        write_topic(self.state, json.loads(path.read_text()), topic_id=topic, harness_id="claude", topic_number=number,
                    origin={"title": "别的"}, **fields)
        return topic

    def test_an_ordinary_topic_the_lead_writes_to_joins_the_project_first(self):
        """The owner, 2026-11-19: the lead opened new topics for two bugs T519 already covered, since it could not write to a
        topic outside the project. Now project_topic_send takes it in (join_topic, by the lead), then sends."""
        self.opened()
        other = self.ordinary("om_other", 77)
        answer = self.tool("project_topic_send", request_id="s77", thread="T77", text="顺便看下这个")
        found = projects.topic_project(self.state, other)
        self.assertIsNotNone(found, answer)
        self.assertEqual((found.id, found.role), (PID, projects.MEMBER))
        record = projects.read_record(self.state, PID)
        self.assertIn(other, record["threads"])
        self.assertEqual([(row["topic"], row["by"]) for row in record["joins"]][-1], (other, "lead"))

    def test_work_for_a_topic_on_a_spent_gateway_quota_waits_for_a_switch_until_the_reset(self):
        """2026-11-25: a turn was handed to a topic on a gateway 15 minutes after its daily quota was spent. Now the lead
        hears when it is back and to switch first; nothing is sent until then (core/quota_hold.py)."""
        from test_quota_hold import configure, spent_text

        gateway = configure(self)
        data = self.tool("project_topic_start", request_id="open", title="导出", prompt="导出账单", workspace="project",
                         readonly=True, why="x", harness="codex")["data"]
        job = self.job("open")
        self.app.runtime.unregister_reply_job(job)
        write_job(self.state, job.message_id, status="done")
        path = self.state / "topics" / data["topic_id"] / "topic.json"
        write_json(path, {**json.loads(path.read_text()), "model": "mygw-personal/gpt-x"})  # A route sharing its key.
        reset = time.time() + 3600
        quota_hold.note(self.state, gateway, spent_text(reset))
        answer = self.tool("project_topic_send", request_id="q1", thread=data["label"], text="接着做")
        self.assertFalse(answer["ok"], answer)
        self.assertTrue(answer["text"].startswith(
            f"没有发给 {data['label']}：它用的 mygw-personal/gpt-x 走 MyGW，MyGW 额度在{quota_hold.clock(reset)} 恢复"
            "（所有模型共用这一份），先换配置：请用户在"), answer["text"])
        self.assertIsNone(self.job("q1"))
        with mock.patch.object(quota_hold, "time", SimpleNamespace(time=lambda: reset + 1)):
            answer = self.tool("project_topic_send", request_id="q2", thread=data["label"], text="接着做")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self.job("q2").user_text, "接着做")

    def stopped(self, by="card", **fields):
        """A topic the lead opened whose latest task (one the lead handed it) ended stopped ``by``: its label and topic id."""
        self.opens = getattr(self, "opens", 0) + 1
        request = f"open{self.opens}"
        data = self.tool("project_topic_start", request_id=request, title=f"导出 {self.opens}", prompt="导出账单",
                         workspace="project", readonly=True, why="x")["data"]
        job = self.job(request)
        self.app.runtime.unregister_reply_job(job)
        write_job(self.state, job.message_id, status="cancelled", cancel_requested_by=by, execution_status="cancelled",
                  timings={"backend_requested": time.time() - 30}, **fields)
        return data

    def lead_turn(self, key, message_id, **fields):
        """Another turn of the lead's: ``key`` its job key, ``message_id`` its message."""
        write_job(self.state, key, topic_id=LEAD, chat_id=CHAT, job_id=2, status="running", message_id=message_id,
                  user_text="接着做", **fields)

    def test_a_topic_the_owner_stopped_himself_gets_no_work_from_the_lead_on_its_own(self):
        """T990 (from AgentDock: a stop of the user's stays one): the owner stopped a member's task on its card, and the lead's
        next wake-up handed the topic its next turn all the same. Now the lead is refused and told to ask him first."""
        data = self.stopped()
        answer = self.tool("project_topic_send", request_id="s1", thread=data["label"], text="接着做")
        self.assertFalse(answer["ok"], answer)
        self.assertEqual(answer["data"]["refused"], "owner_stopped")
        self.assertIn("是用户亲手停的，负责人不能自己叫醒它", answer["text"])
        self.assertIn("先用 project_ask 问用户", answer["text"])
        self.assertIsNone(self.job("s1"))
        self.assertNotIn("send", [what for row in self.reload().get("acted") or () for what in row.get("whats") or ()])
        for by in ("word", "web", "recall"):  # His stop word to the butler, his stop on the page, his recall.
            data = self.stopped(by)
            self.assertFalse(self.tool("project_topic_send", thread=data["label"], text="接着做")["ok"], by)

    def test_a_stop_of_the_leads_own_or_the_guards_does_not_hold_it(self):
        for by in ("lead", "guard"):
            data = self.stopped(by)
            answer = self.tool("project_topic_send", request_id=f"s-{by}", thread=data["label"], text="接着做")
            self.assertTrue(answer["ok"], answer)
            self.assertNotIn("用户亲手停的", answer["text"])

    def test_the_lead_hands_it_on_in_a_turn_the_owner_is_in(self):
        """His message in the lead's topic, the butler's project_send of his words, his answer to the lead's question: the
        lead goes on with the topic he stopped, and hears it was his stop."""
        from covey.core import turn_source

        turns = {"lead-own": ("om_owner_says", {}),
                 "lead-relay": ("relay-1", {"turn_source": turn_source.stamp(
                     turn_source.RELAY, asserted_by=turn_source.PARTY_OWNER, origin={"message_id": "om_top"}, via="butler")}),
                 "lead-answer": ("answer-1", {"turn_source": turn_source.stamp(turn_source.ANSWER, origin={"question": "tok"})})}
        for key, (message_id, fields) in turns.items():
            data = self.stopped()
            self.lead_turn(key, message_id, **fields)
            answer = self.tool("project_topic_send", job=key, request_id=f"s-{key}", thread=data["label"], text="接着做")
            self.assertTrue(answer["ok"], (key, answer))
            self.assertIn(project_tools.OWNER_LET_GO.strip(), answer["text"])
        # A relay that does not carry his message, a lead's wake-up: the lead's own.
        data = self.stopped()
        self.lead_turn("lead-wake", "relay-2", turn_source=turn_source.stamp(turn_source.RELAY, via="butler"))
        self.assertFalse(self.tool("project_topic_send", job="lead-wake", thread=data["label"], text="接着做")["ok"])

    def test_after_the_owner_stopped_the_whole_project_his_continue_lets_the_lead_go_on(self):
        """停止专项 (its card, its page: ``by`` project) stops every member; his 继续 (or any word of his to the project after it,
        ``owner_lead_at``) is his say for them. Before it, and for a stop of one topic, it is not."""
        data = self.stopped("project")
        projects.update(self.state, PID, lambda record: record.update(owner_lead_at=time.time() - 3600))
        self.assertFalse(self.tool("project_topic_send", thread=data["label"], text="接着做")["ok"])
        projects.update(self.state, PID, lambda record: record.update(owner_lead_at=time.time() + 5))
        self.assertTrue(self.tool("project_topic_send", thread=data["label"], text="接着做")["ok"])
        data = self.stopped("card")
        self.assertFalse(self.tool("project_topic_send", thread=data["label"], text="接着做")["ok"])

    def test_an_ordinary_topic_the_owner_stopped_is_not_taken_in(self):
        self.opened()
        other = self.ordinary("om_other", 77)
        write_job(self.state, "om_other-k", topic_id=other, chat_id=CHAT, job_id=50, status="cancelled", message_id="om_other",
                  cancel_requested_by="card", execution_status="cancelled", timings={"backend_requested": time.time() - 30})
        answer = self.tool("project_topic_send", request_id="s77", thread="T77", text="顺便看下这个")
        self.assertFalse(answer["ok"], answer)
        self.assertIn("用户亲手停的", answer["text"])
        self.assertIsNone(projects.topic_project(self.state, other))

    def test_another_projects_topic_a_topic_taken_out_and_the_lead_are_refused(self):
        self.opened()
        other = self.ordinary("om_other", 77, project={"id": "0" * 12, "role": "thread"})
        answer = self.tool("project_topic_send", thread="T77", text="顺便看下这个")
        self.assertFalse(answer["ok"])
        self.assertNotIn(other, projects.read_record(self.state, PID)["threads"])
        kept = self.ordinary("om_kept", 78)
        project_proposals.change_topic(self.state, kept, lambda flags: flags.update(never_auto=True))
        answer = self.tool("project_topic_send", thread="T78", text="x")
        self.assertFalse(answer["ok"])
        self.assertIn("移出过", answer["text"])
        self.assertIsNone(projects.topic_project(self.state, kept))
        self.assertFalse(self.tool("project_topic_send", thread="T9999", text="x")["ok"])
        self.assertFalse(self.tool("project_topic_send", thread=LEAD, text="x")["ok"])  # The lead itself is no thread.


OWNER_REPLY = "om_owner_to_lead"  # The owner's reply to the lead's card: the lead's turn answers it.
OWNER_WORDS = "都按你的推荐来；两篇文档也看看，工作区我也没怎么用了"
OWNER_MORE = "对了同样的，你也让 Neon 一起把关看哈"


class OwnerThereTest(ToolsCase):
    """T856, 2026-11-27: the owner replied to the lead's card (a Feishu message, ``om_``) and in that turn the lead reminded
    T831 of a conflict (project_topic_send) and opened T852 and T853 (project_topic_start). Every one of them got the
    owner's whole reply quoted, and his files, in place of the lead's task: T831 said it got words that were not its
    business, the history, the cards, the threads and the page showed them as what it was asked, and T852 hung its thread
    under his reply and took the message's alias from the lead. A turn the lead woke up in, or one the butler handed it
    (``main-``), had none of this: the lead's words alone. Now the lead's words are its own whatever its turn answers."""

    def setUp(self):
        super().setUp()
        from covey.core.attachments import ATTACHMENTS_HEADER
        from covey.core.deliveries import delivery_path, save_delivery
        from covey.core.topics import remember_topic_message

        media = self.state / "topics" / LEAD / "incoming_media"
        media.mkdir(parents=True)
        self.image = media / f"{OWNER_REPLY}-1.png"
        self.image.write_bytes(b"\x89PNG fake")
        prompt = "\n\n".join((OWNER_WORDS, ATTACHMENTS_HEADER, f"- 图片 1: `{self.image}`"))
        at = time.time() - 60
        write_job(self.state, "lead-job", message_id=OWNER_REPLY, reply_to_message_id=OWNER_REPLY,
                  user_text=OWNER_WORDS + "\n附件：图片 1 张", prompt_text=prompt, created_at=at)
        remember_topic_message(self.state, LEAD, CHAT, OWNER_REPLY)  # A reply to the lead's card is the lead's.
        save_delivery(delivery_path(self.state, LEAD, "om_owner_more"),
                      {"status": "sent", "text": OWNER_MORE, "topic_id": LEAD, "chat_id": CHAT, "job_id": 1,
                       "job_key": "lead-job", "mid": "om_owner_more", "saved_at": at + 30})
        # The owner's words are there to be handed on, as they were (the butler's way to read them).
        owner = butler_handoff.asked(self.state, "lead-job")
        self.assertIn(OWNER_MORE, owner.words)
        self.assertEqual(len(owner.attachments), 1)

    def start(self, request_id, **args):
        fields = dict(title="记忆 P0 止血", prompt="修记忆 P0 的两个 Bug，清线上脏记忆", workspace="project", readonly=False,
                      why="记忆代码在这个仓库")
        fields.update(args)
        answer = self.tool("project_topic_start", request_id=request_id, **fields)
        self.assertTrue(answer["ok"], answer)
        self.answer = answer
        return answer["data"], self.job(request_id)

    def assert_the_leads_alone(self, job, task):
        """``job`` (a turn the lead handed on) was handed ``task`` and the lead's note alone: no word or file of the owner's."""
        for words in (OWNER_WORDS, OWNER_MORE, "用户原话", "用户随后补充", "收到的附件", "附件：", self.image.name):
            self.assertNotIn(words, job.prompt_text)
            self.assertNotIn(words, job.user_text)
        self.assertIn("任务说明（负责人整理）：\n" + task, job.prompt_text)
        self.assertIn("专项「迁移账单」", job.prompt_text)
        self.assertEqual(job.user_text, task)  # The task card and the history: the lead's task.
        history = [json.loads(line) for line in job.history_path.read_text().splitlines()]
        self.assertEqual(history[-1]["content"], task)
        media = job.history_path.parent / "incoming_media"
        self.assertFalse(media.exists() and any(media.iterdir()), "the owner's files were carried into the topic")

    def test_a_topic_the_lead_opens_gets_its_task_alone_and_hangs_under_none_of_the_owners_messages(self):
        from covey.core.topics import message_topic

        # Omitting attachments defaults to forwarding the turn's attachments while keeping owner words out;
        # explicit attachments=["none"] skips attachments altogether.
        first, job = self.start("r1")
        for words in (OWNER_WORDS, OWNER_MORE, "用户原话", "用户随后补充"):
            self.assertNotIn(words, job.prompt_text)
            self.assertNotIn(words, job.user_text)
        self.assertIn("任务说明（负责人整理）：\n修记忆 P0 的两个 Bug，清线上脏记忆", job.prompt_text)
        self.assertIn("负责人转给你的附件：图片 1 张", job.prompt_text)
        second, other = self.start("r2", title="研读两篇文档", prompt="读两篇文档，评估取消工作区的方案", readonly=True,
                                   attachments=["none"])
        self.assert_the_leads_alone(other, "读两篇文档，评估取消工作区的方案")
        for data, request in ((first, "r1"), (second, "r2")):
            # Its own topic card at the top level, as one a wake-up turn opens; not the owner's reply as its root.
            self.assertTrue(data["root_message_id"].startswith("om_root"), data)
            record = json.loads((self.state / "main-thread" / "opened" / f"{butler_topics_token(request)}.json").read_text())
            self.assertEqual((record["area_root"], record["area_taken"], record["by"]), ("", False, "lead"))
        self.assertEqual(message_topic(self.state, CHAT, OWNER_REPLY), LEAD)  # His reply is still the lead's.
        self.assertNotIn("用户这条提问下面", self.tool("project_topic_start", request_id="r1", title="记忆 P0 止血",
                                                     prompt="x", workspace="project", readonly=False, why="x")["text"])

    def test_the_files_the_lead_names_go_to_the_topic_with_its_task_and_none_of_his_words(self):
        """The owner, 2026-11-27: 负责人转不了附件感觉不对……转不转给话题由负责人决定. The lead names them (attachments), they are
        handed to the topic by their paths as the butler's are, nothing copied; its card, history and thread say so in words;
        his words stay out."""
        from covey.core.attachments import native_image_attachments

        data, job = self.start("r1", attachments=["图片 1"])
        media = job.history_path.parent / "incoming_media"
        carried = self.image.resolve()
        self.assertIn(f"- 图片 1: `{carried}`", job.prompt_text)
        self.assertIn("负责人转给你的附件：图片 1 张（见下方“收到的附件”）", job.prompt_text)
        self.assertEqual([item["path"] for item in native_image_attachments(job.prompt_text, media, state_dir=self.state)],
                         [str(carried)])
        self.assertFalse((media / self.image.name).exists())  # Nothing copied into the topic.
        for words in (OWNER_WORDS, OWNER_MORE, "用户原话"):
            self.assertNotIn(words, job.prompt_text)
        task = "修记忆 P0 的两个 Bug，清线上脏记忆"
        self.assertEqual(job.user_text, task + "\n附件：图片 1 张")
        self.assertEqual(json.loads(job.history_path.read_text().splitlines()[-1])["content"], job.user_text)
        self.assertNotIn("没有转给它", self.answer["text"])
        # A supplement with all of them ("all" in the lead's list of strings), into its running turn.
        job.execution_started = True
        job.backend_control = SimpleNamespace(steer=mock.Mock(return_value=None), remote=False)
        before = len(self.said())
        answer = self.tool("project_topic_send", request_id="s1", thread=data["label"], text="图里那条报错也看下",
                           attachments=["all"], delivery="steer", reuse="fix")
        self.assertTrue(answer["ok"] and answer["data"]["steered"], answer)
        sent = job.backend_control.steer.call_args.args[0]
        self.assertIn(f"- 图片 1: `{carried}`", sent)
        self.assertNotIn(OWNER_WORDS, sent)
        self.assertEqual(self.said()[before:], ["负责人转来补充：\n图里那条报错也看下\n附件：图片 1 张"])
        # One it cannot name is refused, nothing sent.
        refused = self.tool("project_topic_send", request_id="s2", thread=data["label"], text="x", attachments=["某张图"])
        self.assertFalse(refused["ok"], refused)
        self.assertIn("attachments", refused["text"])

    def test_an_empty_list_names_none_and_says_nothing_of_them(self):
        _, job = self.start("r1", attachments=[])
        self.assert_the_leads_alone(job, "修记忆 P0 的两个 Bug，清线上脏记忆")
        self.assertNotIn("没有转给它", self.answer["text"])

    def test_words_the_lead_adds_to_a_topic_are_its_own_in_the_thread_the_turn_and_the_history(self):
        from covey.core.deliveries import delivery_path, read_delivery, shown_text

        data, job = self.start("open", attachments=[])
        job.execution_started = True
        job.backend_control = SimpleNamespace(steer=mock.Mock(return_value=None), remote=False)
        before = len(self.said())
        reminder = "T845 也在改 web_said.py，合进前先同步"
        answer = self.tool("project_topic_send", request_id="s1", thread=data["label"], text=reminder,
                           attachments=[], delivery="steer", reuse="fix")
        self.assertTrue(answer["ok"] and answer["data"]["steered"], answer)
        sent = job.backend_control.steer.call_args.args[0]
        self.assertIn("专项「迁移账单」的负责人给", sent)
        self.assertIn("任务说明（负责人整理）：\n" + reminder, sent)
        for words in (OWNER_WORDS, OWNER_MORE, "用户原话", "收到的附件"):
            self.assertNotIn(words, sent)
        record = read_delivery(delivery_path(self.state, data["topic_id"], "main-" + butler_topics_token("s1")))
        self.assertEqual(shown_text(record), reminder)  # The task card's 最新补充 and the history.
        self.assertEqual(json.loads(job.history_path.read_text().splitlines()[-1])["content"], reminder)
        # The thread's line: the lead's words as text, never a card opening the owner's reply about something else.
        self.assertEqual(self.said()[before:], ["负责人转来补充：\n" + reminder])
        lines = [c for c in self.app.messenger.send_message.call_args_list if "负责人转来" in str(c.args[2])]
        self.assertEqual([c.kwargs.get("card") for c in lines], [None])
        # Its next turn once it stopped: the same.
        self.app.runtime.unregister_reply_job(job)
        write_job(self.state, job.message_id, status="done")
        self.assertTrue(self.tool("project_topic_send", request_id="s2", thread=data["label"], text="再核对一遍",
                                  attachments=[])["ok"])
        nxt = self.job("s2")
        self.assert_the_leads_alone(nxt, "再核对一遍")
        self.assertIn("负责人转来消息：\n再核对一遍", self.said())

    def test_the_page_shows_the_leads_words_as_the_leads_and_older_lines_as_they_were(self):
        from covey.app.web import web_said

        data, _ = self.start("r1")
        self.tool("project_topic_send", request_id="s1", thread=data["label"], text="顺便看下 T845")
        origins = web_said.Origins(self.state, CHAT)
        for request in ("r1", "s1"):
            self.assertEqual(origins.of("main-" + butler_topics_token(request)), ("lead", ""))
        # A lead's record from before T856 (no ``by``) handed on the owner's words in a turn that answered his message,
        # and its line still has them: his, handed on by the lead, as the page had it.
        write_json(self.state / "main-thread" / "opened" / "old.json", {"job_key": "lead-job", "chat_id": CHAT})
        self.assertEqual(web_said.Origins(self.state, CHAT).of("main-old"), ("owner", "lead"))
        row = {"role": "user", "content": "修记忆 P0 的两个 Bug，清线上脏记忆", "message_id": "main-" + butler_topics_token("r1")}
        self.assertEqual(web_said.said(row, None, origins), {"by": "lead"})

    def test_what_the_owner_waits_for_still_comes_back_to_his_message(self):
        from covey.app.butler import relay_targets

        _, job = self.start("r1")
        target = relay_targets.awaited_target(self.state, job)
        self.assertIsNotNone(target)
        self.assertEqual((target["reply_to"], target["main_key"], target["kind"]), (OWNER_REPLY, "lead-job", "start"))
        with mock.patch.object(relay_targets.answer_cards, "asked", return_value={"tag": "ask"}) as asked:
            relay_targets.ask_for(self.state, job, target)
        self.assertEqual(asked.call_args.args[1]["message_id"], OWNER_REPLY)  # "你问" is what he said to the lead.

    def test_a_wake_up_turns_hand_on_is_as_it_was(self):
        write_job(self.state, "lead-job", message_id="lead-pid-1", reply_to_message_id="", user_text="收件箱：T41 做完了",
                  prompt_text="收件箱：T41 做完了")
        data, job = self.start("w1")
        self.assert_the_leads_alone(job, "修记忆 P0 的两个 Bug，清线上脏记忆")
        from covey.app.butler import relay_targets
        self.assertIsNone(relay_targets.awaited_target(self.state, job))  # The lead's to tell, as before.


class StopToolTest(ToolsCase):
    """project_topic_stop: the lead stops one member topic for the owner (acceptance 2026-11-17: a topic waiting for an answer
    could not be stopped, and the project never wound up)."""

    def opened(self):
        data = self.tool("project_topic_start", request_id="open", title="导出", prompt="导出账单", workspace="project",
                         readonly=True, why="x")["data"]
        return data, self.job("open")

    def ask(self, data, job, token="q1"):
        """The job waits on a question, as a checkpoint or native question leaves it."""
        write_job(self.state, job.message_id, status="waiting_user", topic_id=data["topic_id"], chat_id=CHAT)
        write_json(self.state / "questions" / (token + ".json"), {
            "token": token, "topic_id": data["topic_id"], "chat_id": CHAT, "job_id": job.job_id, "job_key": job.message_id,
            "status": "pending", "created_at": 1.0, "questions": [{"question": "用哪个库？"}]})

    def question(self, token="q1"):
        return json.loads((self.state / "questions" / (token + ".json")).read_text())

    def test_it_is_listed_to_the_lead_and_not_to_the_butler(self):
        self.assertIn("project_topic_stop", [tool["name"] for tool in butler_tool_specs.lead_tools()])
        self.assertNotIn("project_topic_stop", butler_tool_specs.NAMES)

    def test_a_queued_task_is_stopped_and_the_topic_stays_in_the_project(self):
        data, job = self.opened()
        answer = self.tool("project_topic_stop", thread=data["label"], why="用户不要这个了")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["data"]["stopped"], 1)
        self.assertTrue(job.cancel_event.is_set())
        self.assertEqual(self.reload()["threads"], [data["topic_id"]])

    def test_the_why_it_gave_is_kept_on_the_stopped_task(self):
        """The why went into the questions it cancelled only: the stopped task's record, the top level's relay of it and the
        看板 had nothing to say but 这一轮停了. The task keeps it now (``cancel_why``), with who stopped it."""
        data, job = self.opened()
        self.assertTrue(self.tool("project_topic_stop", thread=data["label"], why="和群里的 T88 重了")["ok"])
        self.assertEqual((job.cancel_requested_by, job.cancel_why), ("lead", "和群里的 T88 重了"))
        record = json.loads((self.state / "jobs" / (job.message_id + ".json")).read_text())
        self.assertEqual((record["status"], record["cancel_requested_by"], record["cancel_why"]),
                         ("cancelled", "lead", "和群里的 T88 重了"))

    def test_a_topic_waiting_for_the_owners_answer_is_stopped_its_question_cancelled_for_the_reason(self):
        data, job = self.opened()
        self.app.runtime.unregister_reply_job(job)  # Waiting for the answer: no task runs (or its runner is gone, as after a restart).
        self.ask(data, job)
        answer = self.tool("project_topic_stop", thread=data["topic_id"])
        self.assertTrue(answer["ok"], answer)
        question = self.question()
        self.assertEqual((question["status"], question["cancel_reason"]), ("cancelled", "lead_stop"))
        record = json.loads((self.state / "jobs" / (job.message_id + ".json")).read_text())
        self.assertEqual(record["status"], "cancelled")
        self.assertIn("负责人按用户的意思停了这个话题", record["status_message"])
        # It counts as ended now: the project can wind up.
        self.assertEqual(project_lead.live_members(self.state, self.reload()), [])

    def test_a_launch_card_not_started_is_closed_and_waits_no_more(self):
        """T561, T562 (2026-11-19): opened twice by mistake, never started (their launch cards waited for a workspace), stopped
        twice by the lead with 请 0 个任务停下; the cards could still start them and kept them under 等我 and the web page's 待办."""
        from covey.core import board_read
        data, job = self.opened()
        self.app.runtime.unregister_reply_job(job)
        from covey.core.jobs import read_job_record, job_path
        write_job(self.state, "k-launch", topic_id=data["topic_id"], chat_id=CHAT, job_id=999, status="waiting_workspace")
        form = self.state / "launch-forms" / "f1.json"
        write_json(form, {"topic_id": data["topic_id"], "chat_id": CHAT, "status": "ready", "message_id": "om_launch",
                          "harness_id": "claude", "schema_version": 3})
        self.assertTrue(board_read.launch_card(self.state, data["topic_id"], CHAT))
        answer = self.tool("project_topic_stop", thread=data["label"])
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["data"]["launches"], 1)
        self.assertIn("启动卡", answer["text"])
        self.assertEqual(json.loads(form.read_text())["status"], "closed")
        record = read_job_record(job_path(self.state, "k-launch"))
        self.assertEqual((record["status"], record.get("never_started")), ("cancelled", True))
        self.assertEqual(board_read.launch_card(self.state, data["topic_id"], CHAT), "")
        self.assertNotIn(data["topic_id"], [wait.topic for wait in board_read.waits(self.state, CHAT, time.time()).all])

    def test_only_the_projects_own_topics_can_be_stopped(self):
        data, job = self.opened()
        write_topic(self.state, {"topic_id": "ef" * 16}, topic_id="ef" * 16, chat_id=CHAT, harness_id="claude",
                    topic_number=77, origin={"title": "别的"}, root_id="om_other")
        answer = self.tool("project_topic_stop", thread="T77")
        self.assertFalse(answer["ok"])
        self.assertIn("不是这个专项的话题", answer["text"])
        self.assertFalse(job.cancel_event.is_set())
        self.assertFalse(self.tool("project_topic_stop", thread=LEAD)["ok"])
        self.assertIn("没有执行", self.refused_as_butler())  # Not a lead's job.

    def refused_as_butler(self):
        answer = ButlerTools(self.env, butler_tools.TOOLS).execute(Request("rb", "project_topic_stop", {"thread": "T1"}, "other-job", 0.0))
        self.assertFalse(answer["ok"])
        return answer["text"]

    def test_a_finished_project_refuses(self):
        data, job = self.opened()
        projects.set_state(self.state, PID, projects.DONE)
        self.assertIn("做完（已收尾）", self.refused("project_topic_stop", thread=data["label"]))

    def test_the_lead_rules_and_the_butlers_say_how_to_stop_a_topic(self):
        from covey.app import prompts
        self.assertIn("project_topic_stop", project_lead.lead_rules())
        self.assertIn("project_send", prompts.PROJECT_RULE)
        self.assertIn("停", prompts.PROJECT_RULE)


class RecordToolsTest(ToolsCase):
    def test_a_note_goes_on_the_card_and_a_decision_into_the_log(self):
        one = self.tool("project_note", text="导出完成，开始对账", report=True, kind="milestone")
        self.assertTrue(one["ok"])
        self.assertIn("Bridge 会按风格把这句原文发给用户", one["text"])
        quiet = self.tool("project_note", text="换了批量大小", kind="note", report=True)
        self.assertIn("按风格不会打扰用户", quiet["text"])
        decided = self.tool("project_note", text="先迁 2024 年", decision=True)
        self.assertIn("决定日志", decided["text"])
        record = self.reload()
        self.assertEqual([(n["text"], n["report"], n["kind"], n["job"]) for n in record["notes"]],
                         [("导出完成，开始对账", True, "milestone", "lead-job"), ("换了批量大小", True, "note", "lead-job"),
                          ("先迁 2024 年", False, "note", "lead-job")])
        self.assertEqual([d["text"] for d in record["decisions"]], ["先迁 2024 年"])

    def test_a_note_and_finish_summary_keep_up_to_note_text_and_refuse_overlong(self):
        """T954: the owner got a lead's milestone cut at 200 characters (a dense one with commit ids and figures), mid-sentence.
        A note and a finish summary keep up to NOTE_TEXT whole; one longer is refused, saying how long, not cut; the decision
        log's copy of a note keeps TEXT (every turn's pack carries it)."""
        dense = ("第一批账单迁完：feat/bill-v2 两路都绿，导入(1a2b3c4d)去掉旧字段、空值 224→135、10,559 条对平；"
                 "对账(5e6f7a8b)贯穿全局 BillCase、重复 365→279、463/463 加 125/125 全过，五个角度复核都过。"
                 "已派 T153 做第二批联调，完工就发审计文档。") * 2
        self.assertGreater(len(dense), project_lead.TEXT)
        self.assertLessEqual(len(dense), project_lead.NOTE_TEXT)
        exact = "测" * project_lead.NOTE_TEXT
        self.assertTrue(self.tool("project_note", text=dense, kind="milestone", decision=True)["ok"])  # Not a report: see ReportShapeTest.
        self.assertTrue(self.tool("project_note", text=exact, report=True, kind="milestone")["ok"])
        over = self.refused("project_note", text="超" * (project_lead.NOTE_TEXT + 1), report=True, kind="milestone")
        self.assertIn(f"最多 {project_lead.NOTE_TEXT} 字", over)
        self.assertIn(f"这次 {project_lead.NOTE_TEXT + 1} 字", over)
        record = self.reload()
        self.assertEqual([row["text"] for row in record["notes"]], [dense, exact])
        logged = record["decisions"][-1]["text"]
        self.assertEqual((len(logged), logged[-1], logged[:-1]), (project_lead.TEXT, "…", dense[:project_lead.TEXT - 1]))
        over_finish = self.refused("project_finish", summary="完" * (project_lead.NOTE_TEXT + 1))
        self.assertIn(f"最多 {project_lead.NOTE_TEXT} 字", over_finish)
        # project_finish runs report_fix density checks too: a dense dump is refused, while a long plain summary up to NOTE_TEXT is kept.
        dense_finish = self.tool("project_finish", summary=dense)
        self.assertFalse(dense_finish["ok"])
        self.assertEqual(dense_finish["data"].get("refused"), "tone")
        plain_finish = ("第一批账单已经迁完，新旧两路对账结果完全一致。\n"
                        "- 导入模块去掉了旧字段并补齐缺失值处理，明细留在 T153\n"
                        "- 核对脚本已经按五类场景跑完，结果都在本地报告里\n") + "整体变更影响已经确认无误，可以收尾。" * 12
        self.assertGreater(len(plain_finish), project_lead.TEXT)
        self.assertLessEqual(zi_count(plain_finish), project_lead.NOTE_TEXT)
        self.assertTrue(self.tool("project_finish", summary=plain_finish)["ok"])
        self.assertEqual(self.reload()["notes"][-1]["text"], plain_finish)

    def test_a_note_is_held_to_its_zi_as_the_lead_counts_them_and_an_overlong_one_says_what_to_cut(self):
        """T1129: told only "最多 600 字（这次 739 字）", a lead rewrote the whole note and guessed again, 739 → 662 → 618, each
        try a turn at its thinking budget, while it believed it had cut to 480: ``len`` counted each letter, digit and space
        of its commit ids, paths and figures as a 字, about twice the 汉字 it counted. The limit counts 字 as it does
        (core/text.py zi_count: two half-width characters one 字, a line break none) and keeps such a note whole; one over it
        is refused with how much to cut, how 字 are counted, and the longest lines by number, with theirs and first words."""
        dense = "\n".join(("第一批迁完：feat/bill-v2 两路都绿 (1a2b3c4d, 5e6f7a8b)。",
                           *(f"- 导入 run-{n:03d}: 224 -> 135 rows, 10,559 ok, see /data/bill/run-{n:03d}/report.md" for n in range(12))))
        self.assertGreater(len(dense), project_lead.NOTE_TEXT)
        self.assertLessEqual(zi_count(dense), project_lead.NOTE_TEXT)
        self.assertTrue(self.tool("project_note", text=dense, kind="milestone")["ok"])  # Not a report: see ReportShapeTest.
        self.assertEqual(self.reload()["notes"][-1]["text"], dense)  # Whole, not cut at 600 characters.
        head = "第一批迁完，对账一致。"
        long_line = "- 导入(1a2b3c4d)去掉旧字段，" + "空值对平" * 160
        text = "\n".join((head, "- 已派 T153 做第二批", long_line, "- 收尾"))
        over = self.refused("project_note", text=text, report=True, kind="milestone")
        size = zi_count(text)
        self.assertIn(f"最多 {project_lead.NOTE_TEXT} 字（这次 {size} 字，至少要删 {size - project_lead.NOTE_TEXT} 字", over)
        self.assertIn("2 个算 1 字，换行不算", over)
        self.assertIn(f"第 3 行 {zi_count(long_line)} 字「- 导入(1a2b3c…」", over)
        self.assertLess(over.index("第 3 行"), over.index("第 1 行"))  # The longest first.
        self.assertIn("其余照抄", over)
        self.assertEqual(self.reload()["notes"][-1]["text"], dense)  # Nothing kept of the refused one.
        # Seven lines over the limit: the five longest are named, the longest first, those of one length by number.
        rows = ["空" * 150, "短", "空" * 100, "空" * 150, "空" * 90, "空" * 120, "空" * 100]
        many = self.refused("project_note", text="\n".join(rows))
        named = re.findall(r"第 (\d+) 行 (\d+) 字", many)
        self.assertEqual(named, [("1", "150"), ("4", "150"), ("6", "120"), ("3", "100"), ("7", "100")])
        # The finish summary is held the same way: one longer than NOTE_TEXT characters (due to ASCII) but within it in 字 is kept whole.
        plain_ascii = "第一批账单迁完，对账一致。\n" + "\n".join(
            f"- service check note for bill module batch part {chr(65 + n)} ok ok ok ok ok ok ok"
            for n in range(12)
        )
        self.assertGreater(len(plain_ascii), project_lead.NOTE_TEXT)
        self.assertLessEqual(zi_count(plain_ascii), project_lead.NOTE_TEXT)
        answer = self.tool("project_finish", summary=plain_ascii)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self.reload()["notes"][-1]["text"], plain_ascii)

    def test_a_note_and_finish_summary_keep_their_lines_and_one_line_readers_press_them(self):
        """T1101 (2026-12-01): a lead's report of its findings, figures and next steps reached the owner as one lump: the note
        was pressed on one line when it was written. The note and the finish note keep the lines (blanks at their ends and
        runs of blank lines trimmed, core/text.py kept_lines); the decision log's copy, the 专项卡's newest line and the
        finish's state_reason are one line."""
        from covey.app.project import project_facts

        written = "第一批迁完，对账一致。  \r\n\r\n\r\n1. 导入去掉旧字段\n   - 空值 224→135\n2. 已派 T153 做第二批\n\n"
        kept = "第一批迁完，对账一致。\n\n1. 导入去掉旧字段\n   - 空值 224→135\n2. 已派 T153 做第二批"
        one = "第一批迁完，对账一致。 1. 导入去掉旧字段 - 空值 224→135 2. 已派 T153 做第二批"
        self.assertTrue(self.tool("project_note", text=written, report=True, kind="milestone", decision=True)["ok"])
        record = self.reload()
        self.assertEqual((record["notes"][-1]["text"], record["decisions"][-1]["text"]), (kept, one))
        self.assertEqual(project_facts.newest_note(record), one)
        # The limit counts the note as kept, in 字 (core/text.py zi_count): the blanks trimmed and its line breaks are none.
        exact = "测\n" * (project_lead.NOTE_TEXT - 1) + "测" + " \n\n\n "
        self.assertTrue(self.tool("project_note", text=exact, report=True)["ok"])
        self.assertEqual(self.reload()["notes"][-1]["text"], exact.rstrip())
        self.assertIn(f"这次 {project_lead.NOTE_TEXT + 1} 字", self.refused("project_note", text="测\n" * project_lead.NOTE_TEXT + "测"))
        answer = self.tool("project_finish", summary=written)
        self.assertTrue(answer["ok"], answer)
        self.assertIn(f"专项已记为完成：{one}", answer["text"])
        record = self.reload()
        self.assertEqual((record["notes"][-1]["text"], record["notes"][-1]["kind"], record["state_reason"]), (kept, "finish", one))

    def test_the_goal_the_lead_writes_is_its_own_and_the_opening_goal_stays(self):
        """T550 (2026-11-19): a project's goal was the words it was opened with (the work it took over), shown as its goal on
        the web page. The lead writes one with project_goal; the record's ``goal`` stays, and the state pack asks for one
        until it is written."""
        self.assertIn("还没用 project_goal", project_lead.state_pack(self.state, self.reload(), "lead-job", full=False, receipts=[]))
        answer = self.tool("project_goal", text="账单全部迁到新库， 对账一致后收尾")
        self.assertTrue(answer["ok"], answer)
        record = self.reload()
        self.assertEqual((record["lead_goal"]["text"], record["lead_goal"]["job"], record["goal"]),
                         ("账单全部迁到新库， 对账一致后收尾", "lead-job", "目标"))
        self.assertEqual(project_lead.lead_goal(record), "账单全部迁到新库， 对账一致后收尾")
        pack = project_lead.state_pack(self.state, record, "lead-job", full=True, receipts=[])
        self.assertIn("你写下的（project_goal）：账单全部迁到新库", pack)
        self.assertNotIn("还没用 project_goal", pack)
        self.assertIn("text 不能为空", self.refused("project_goal", text=" "))

    def test_project_goal_ask_evidence_authorizes_owner_answer_and_rejects_unauthorized(self):
        from covey.core.state import write_json

        write_job(self.state, "lead-a1", topic_id=LEAD, chat_id=CHAT, job_id=10, status="running")
        with mock.patch("covey.app.project.project_tools.time.time", return_value=NOW):
            first = project_tools.project_goal(
                self.env,
                Request(id="ra1", tool="project_goal", args={"text": "原目标：完成清洗"}, job_key="lead-a1", created_at=NOW),
            )
        self.assertTrue(first["ok"], first)

        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        write_json(qdir / "q_open.json", {"topic_id": LEAD, "status": "open", "created_at": NOW + 5})
        write_json(qdir / "q_old.json", {"topic_id": LEAD, "status": "answered", "answered_at": NOW - 5,
                                         "answer_by": {"party": "owner"}})
        write_json(qdir / "q_other.json", {"topic_id": "99" * 16, "status": "answered", "answered_at": NOW + 15,
                                           "answer_by": {"party": "owner"}})
        write_json(qdir / "q_lead.json", {"topic_id": LEAD, "status": "answered", "answered_at": NOW + 15,
                                          "answer_by": {"party": "lead"}})
        write_json(qdir / "q_triage.json", {"topic_id": LEAD, "status": "answered", "answered_at": NOW + 15,
                                            "triage": {"state": "answered_by_lead"}})
        write_json(qdir / "q_ok.json", {"topic_id": LEAD, "status": "answered", "answered_at": NOW + 20,
                                        "answer_by": {"party": "owner"}})

        write_job(self.state, "lead-a2", topic_id=LEAD, chat_id=CHAT, job_id=11, status="running")
        for bad in ("ask:q_missing", "ask:q_open", "ask:q_old", "ask:q_other", "ask:q_lead", "ask:q_triage"):
            with self.subTest(evidence=bad):
                res = project_tools.project_goal(
                    self.env,
                    Request(id="ra_bad", tool="project_goal", args={"text": "非法修改目标", "evidence": bad},
                            job_key="lead-a2", created_at=NOW + 25),
                )
                self.assertFalse(res["ok"], res)
                self.assertIn("目标已锁定", res["text"])
                self.assertNotIn("project_branch", res["text"])
        self.assertEqual(self.reload()["lead_goal"]["text"], "原目标：完成清洗")

        ok = project_tools.project_goal(
            self.env,
            Request(id="ra_ok", tool="project_goal", args={"text": "新目标：清洗并回归对账", "evidence": "ask:q_ok"},
                    job_key="lead-a2", created_at=NOW + 30),
        )
        self.assertTrue(ok["ok"], ok)
        rec = self.reload()
        self.assertEqual(rec["lead_goal"]["text"], "新目标：清洗并回归对账")
        self.assertEqual(rec["goal_history"][-1]["text"], "原目标：完成清洗")

    def test_the_lists_are_capped(self):
        for number in range(project_lead.NOTES_KEPT + 5):
            self.tool("project_note", text=f"n{number}")
        notes = self.reload()["notes"]
        self.assertEqual((len(notes), notes[0]["text"], notes[-1]["text"]),
                         (project_lead.NOTES_KEPT, "n5", f"n{project_lead.NOTES_KEPT + 4}"))
        self.assertIn("text 不能为空", self.refused("project_note", text="  "))

    def remembered(self, **args):
        """The line id (in memory.json) of what project_remember wrote."""
        return self.tool("project_remember", **args)["data"]["ref"].rsplit(":", 1)[-1]

    def test_a_memory_entry_is_kept_once_and_a_bad_kind_is_refused(self):
        first = self.tool("project_remember", kind="rule", text="旧库时区是 UTC+0")
        again = self.tool("project_remember", kind="rule", text="旧库时区是 UTC+0")
        self.assertEqual((first["data"]["new"], again["data"]["new"], first["data"]["id"]), (True, False, again["data"]["id"]))
        record = self.reload()
        self.assertEqual([(row["kind"], row["text"], row["source"]) for row in project_memory.live(self.state, record)],
                         [("constraint", "旧库时区是 UTC+0", "lead")])
        self.assertNotIn("memory", record)  # Not in the record any more: the card reads the file.
        self.assertTrue(project_memory.memory_path(self.state, PID).exists())
        for kind in ("style", "constraint", "decision", "fact", "pitfall", "contact"):  # The older kinds' bypass is gone (T908 M3b).
            with self.subTest(kind=kind):
                self.assertIn("kind 要是 rule 或 note", self.refused("project_remember", kind=kind, text="另一条"))
        self.assertEqual(len(project_memory.live(self.state, self.reload())), 1)

    def test_a_memory_the_owner_deleted_is_not_noted_again_and_the_pack_lists_it(self):
        entry = self.remembered(kind="rule", text="先迁 2024 年")
        self.assertTrue(project_memory.delete(self.state, PID, entry))
        self.assertIn("删掉过", self.refused("project_remember", kind="rule", text="先迁 2024 年"))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True)
        self.assertIn("用户删掉的记忆", pack)
        self.assertIn("先迁 2024 年", pack)
        self.assertNotIn("专项记忆：", pack)

    def entries(self):
        return {row["id"]: row for row in project_memory.live(self.state, self.reload())}

    def test_the_lead_updates_replaces_and_retires_its_own_lines(self):
        one = self.remembered(kind="note", text="线上用 11170f")
        self.tool("project_memory_revise", op="update", id=one, text="线上用 11170f，仅 A 区", why="补范围")
        self.assertEqual(self.entries()[one]["text"], "线上用 11170f，仅 A 区")
        data = self.tool("project_memory_revise", op="supersede", id=one, text="线上用 22281a")["data"]
        self.assertEqual((data["old"], data["new"]), (one, True))
        self.assertEqual(self.entries()[one]["valid"], "superseded")
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True)
        self.assertIn("线上用 22281a", pack)
        self.assertNotIn("11170f", pack)
        code = project_lead.memory_codes(self.state, PID)[data["id"]]
        self.assertIn(f" [{code}]", pack)  # The lead sees the short codes it passes to the tool.
        done = self.tool("project_memory_revise", op="retire", id=code, why="不用了")  # The code, or the id, names the line.
        self.assertIn("收进历史", done["text"])
        self.assertIn("已经收进历史", self.refused("project_memory_revise", op="retire", id=data["id"]))
        self.assertIn("op 要是", self.refused("project_memory_revise", op="delete", id=one))
        self.assertIn("要替代就给", self.refused("project_memory_revise", op="supersede", id=one))
        # Each revision is in the memory's 记录 as the lead's (T908 M3b): the edit, the new line and the old one put away, the retire.
        log = [(row["who"], row["action"]) for row in reversed(memstore.log_read(self.state))]
        self.assertEqual(log, [("lead", "add"), ("lead", "edit"), ("lead", "add"), ("lead", "supersede"), ("lead", "archive")])
        rows = list(reversed(memstore.log_read(self.state)))
        self.assertEqual(rows[2]["undo_token"], rows[3]["undo_token"])  # The new line and the old one put away: one step (T1039).

    def test_one_undo_takes_a_leads_supersede_back_whole(self):
        one = self.remembered(kind="note", text="线上用 11170f")
        data = self.tool("project_memory_revise", op="supersede", id=one, text="线上用 22281a")["data"]
        token = memstore.log_read(self.state)[0]["undo_token"]
        memstore.undo(self.state, token)
        self.assertNotIn("valid", self.entries()[one])  # The old line in use again.
        self.assertNotIn(data["id"], self.entries())  # The new one gone.

    def test_the_owners_rules_and_limits_are_not_the_leads_to_change(self):
        rule, _ = project_memory.add(self.state, PID, "部署前先问我", "fact", "owner")
        limit, _ = project_memory.add(self.state, PID, "不许动生产库", "constraint", "owner")
        mine = self.remembered(kind="note", text="新条")
        for entry in (rule, limit):
            for args in ({"op": "update", "text": "改了"}, {"op": "supersede", "text": "改了"}, {"op": "supersede", "by": mine},
                         {"op": "retire"}):
                self.assertIn("用户定的规矩", self.refused("project_memory_revise", id=entry["id"], **args))
        self.assertEqual({row["valid"] if "valid" in row else "active" for row in (self.entries()[rule["id"]], self.entries()[limit["id"]])}, {"active"})

    def test_the_owners_confirmed_line_is_his_too(self):
        mine = self.remembered(kind="note", text="周五不发版")
        project_memory.fix(self.state, PID, mine, "confirm", origin={"message_id": "om_1"})
        self.assertIn("用户定的规矩", self.refused("project_memory_revise", op="retire", id=mine))

    def test_the_owners_answer_keeps_its_words_and_is_replaced_only_by_a_later_one_of_his(self):
        answer, _ = project_memory.add(self.state, PID, "先迁 2024 年", "decision", "owner_answer", now=NOW)
        mine = self.remembered(kind="note", text="先迁 2025 年")
        self.assertIn("不能改正文", self.refused("project_memory_revise", op="update", id=answer["id"], text="先迁 2025 年"))
        self.assertIn("只能被用户更新的答复替代", self.refused("project_memory_revise", op="supersede", id=answer["id"], text="先迁 2025 年"))
        self.assertIn("只能被用户更新的答复替代", self.refused("project_memory_revise", op="supersede", id=answer["id"], by=mine))
        later, _ = project_memory.add(self.state, PID, "改成先迁 2025 年", "decision", "owner_answer", now=NOW + 60)
        self.tool("project_memory_revise", op="supersede", id=answer["id"], by=later["id"])
        self.assertEqual((self.entries()[answer["id"]]["valid"], self.entries()[answer["id"]]["superseded_by"]), ("superseded", later["id"]))
        self.tool("project_memory_revise", op="retire", id=later["id"], why="办完了")  # Done: allowed.
        self.assertEqual(self.entries()[later["id"]]["valid"], "done")

    def test_a_snapshot_is_not_remembered_and_is_pointed_to_project_note(self):
        for text in ("现网第 459 代已上线", "当前是第462代部署", "集群余量 12 卡", "进度 60%", "T12 负责前端联调", "周五前上线新版"):
            self.assertIn("project_note", self.refused("project_remember", kind="note", text=text))
        self.assertEqual(self.entries(), {})
        entry = self.remembered(kind="note", text="发版走灰度再全量")
        self.assertIn("project_note", self.refused("project_memory_revise", op="update", id=entry, text="现网第 460 代"))
        self.tool("project_note", text="现网第 459 代已上线")

    def test_the_gate_refuses_a_state_of_the_moment_and_points_to_the_brief(self):
        """project_remember goes through core/memory_gate.py write (T908 M3b): a time word is refused, nothing written, the
        receipt says where such a state goes (the brief with 协作 on, else the card's notes)."""
        text = self.refused("project_remember", kind="rule", text="目前先只迁 A 区")
        self.assertIn("没有记", text)
        self.assertIn("可以改成：先只迁 A 区", text)
        self.assertIn("project_note", text)
        with mock.patch.dict(os.environ, {"COVEY_COLLAB": "1"}):
            self.assertIn("项目简报", self.refused("project_remember", kind="rule", text="今天先停发版"))
        self.assertEqual(self.entries(), {})

    def test_the_leads_rules_stop_at_the_projects_room_and_it_is_told_to_merge_or_demote(self):
        most, _ = memory_review.RULE_CAPS["project"]
        project_memory.add(self.state, PID, "用户的规矩不占负责人的名额", "constraint", "owner")
        for number in range(most):
            self.tool("project_remember", kind="rule", text=f"负责人规矩第{number}条")
        text = self.refused("project_remember", kind="rule", text="再记一条规矩")
        self.assertIn("占满", text)
        self.assertIn("project_memory_revise", text)
        self.assertIn("资料", text)
        self.assertFalse(self.tool("project_remember", kind="rule", text="负责人规矩第0条")["data"]["new"])  # Said already: no refusal.
        self.assertTrue(self.tool("project_remember", kind="note", text="资料不占规矩的名额")["data"]["new"])
        with mock.patch.dict(memory_review.RULE_CAPS, {"project": (99, 150)}):
            self.assertIn("150 字", self.refused("project_remember", kind="rule", text="长" * 100))
        self.assertEqual(sum(1 for row in project_memory.live(self.state, self.reload()) if row["source"] == "lead"), most + 1)

    def test_a_new_rule_is_a_line_on_the_leads_card_with_wrong(self):
        data = self.tool("project_remember", kind="rule", title="灰度", text="发版先灰度再全量")["data"]
        self.tool("project_remember", kind="rule", title="灰度", text="发版先灰度再全量")  # Said already: no second line.
        self.tool("project_remember", kind="note", text="灰度机在 A 区")  # A note: no line.
        [note] = find_job_record(self.state, "lead-job")["lead_notes"]
        self.assertEqual((note["kind"], note["by"], note["scope"], note["ref"], note["code"], note["text"]),
                         ("remembered", "lead", "管这个专项", data["ref"], data["id"], "发版先灰度再全量"))
        self.assertEqual(memory_review.items(self.state), [])  # The lead's rule waits for no one.

    def test_a_revised_line_the_owner_deleted_is_not_written_back(self):
        one = self.remembered(kind="note", text="甲")
        gone = self.remembered(kind="note", text="乙")
        project_memory.delete(self.state, PID, gone)
        self.assertIn("删掉过", self.refused("project_memory_revise", op="update", id=one, text="乙"))

    def test_the_lead_is_told_to_revise_and_not_to_append_a_voiding_line(self):
        rules = "\n".join(project_lead.TOOL_RULES)
        self.assertIn("project_memory_revise", rules)
        self.assertIn("不再追加“作废”条", rules)
        self.assertIn("瞬时现状", rules)
        self.assertIn("接着改它还没合入的改动", rules)
        self.assertIn("不往正在跑的话题里塞新活", rules)
        self.assertFalse(hasattr(project_lead, "release_receipt"))

    def test_the_style_changes_by_the_items_given_and_leaves_one_line_in_the_memory(self):
        shown = self.tool("project_style")
        self.assertEqual(shown["data"]["style"], project_lead.STYLE_DEFAULT)
        self.tool("project_style", report="ask_only")
        self.tool("project_style", detail="全", spawn="积极")  # spawn is no style item any more: not kept.
        record = self.reload()
        self.assertEqual(record["style"], {"report": "ask_only", "detail": "全"})
        rows = project_memory.live(self.state, record)
        self.assertEqual([m["kind"] for m in rows], ["style"])
        self.assertEqual(rows[0]["text"], "汇报风格：report=ask_only；detail=全")
        self.assertIn("detail", self.refused("project_style", detail="疯狂"))
        spec = next(tool for tool in butler_tool_specs.PROJECT_TOOLS if tool["name"] == "project_style")
        self.assertEqual(set(spec["input_schema"]["properties"]), {"report", "detail"})
        self.assertNotIn("派活", spec["description"])

    def test_the_style_is_kept_for_the_next_project(self):
        # T813: no switch any more (COVEY_PROJECT_STYLE_KEEP retired); a manifest that sets it off changes nothing.
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_STYLE_KEEP": "0"}):
            self.tool("project_style", report="ask_only")
        self.assertEqual(project_lead.last_style(self.state), {"report": "ask_only", "detail": "简"})  # The record's style, default detail with it.
        self.tool("project_style", detail="全")
        self.assertEqual(project_lead.last_style(self.state), {"report": "ask_only", "detail": "全"})
        self.tool("project_style")  # Only reading it changes nothing.
        self.assertEqual(json.loads((self.state / project_lead.STYLE_FILE).read_text())["detail"], "全")
        (self.state / project_lead.STYLE_FILE).write_text('{"report": "bogus", "detail": "简", "spawn": "积极"}')
        self.assertEqual(project_lead.last_style(self.state), {"detail": "简"})  # Each choice is checked.
        (self.state / project_lead.STYLE_FILE).write_text("[1]")
        self.assertEqual(project_lead.last_style(self.state), {})
        self.assertEqual(project_lead.last_style(self.state / "nowhere"), {})

    def test_finishing_needs_the_threads_to_have_ended_and_ends_the_project_once(self):
        thread = self.tool("project_topic_start", request_id="open", title="导出", prompt="导出账单", workspace="project",
                           readonly=True, why="x")["data"]["topic_id"]
        write_job(self.state, "main-" + butler_topics_token("open"), status="running")
        blocked = self.tool("project_finish", summary="都做完了")
        self.assertFalse(blocked["ok"])
        self.assertEqual(self.reload()["state"], projects.ACTIVE)
        write_job(self.state, "main-" + butler_topics_token("open"), status="done", final_text="完成")
        done = self.tool("project_finish", summary="账单迁完，对账一致")
        self.assertTrue(done["ok"], done)
        record = self.reload()
        self.assertEqual((record["state"], record["state_reason"], record["state_job"]), ("done", "账单迁完，对账一致", "lead-job"))
        self.assertEqual(record["notes"][-1]["kind"], "finish")
        self.assertIn("做完（已收尾）", self.refused("project_finish", summary="再来一次"))
        self.assertTrue(thread)

    def test_a_project_tidy_gathered_is_not_finished_before_the_owner_speaks_or_the_lead_hands_out_work(self):
        projects.update(self.state, PID, lambda record: record.update(origin={"kind": "tidy", "proposal": "p"}))
        blocked = self.tool("project_finish", summary="收进来的话题都做完了")
        self.assertFalse(blocked["ok"])
        self.assertIn("收进来的话题做完不等于专项完成", blocked["text"])
        self.assertEqual(self.reload()["state"], projects.ACTIVE)
        self.assertIn("不要收尾", projects_app.Projects.gathered(self.state, self.reload()))
        # W2-C: only the owner speaking to the project (owner_lead_at) or the lead handing out work (start, send) opens it.
        clear = lambda record: [record.pop(name, None) for name in ("owner_at", "owner_lead_at", "acted")]  # noqa: E731
        for opened in ({"owner_lead_at": NOW}, {"acted": [{"job": "lead-job", "what": "start", "at": NOW}]},
                       {"acted": [{"job": "lead-job", "whats": ["ask", "send"], "at": NOW}]}):
            with self.subTest(opened=opened):
                projects.update(self.state, PID, lambda record: (clear(record), record.update(opened)))
                self.assertEqual(project_tools.finish_gate(self.reload()), "")
        for closed in ({"owner_at": NOW}, {"acted": [{"job": "lead-job", "whats": ["stop", "answer", "escalate", "ask"], "at": NOW}]},
                       {"acted": [{"job": "lead-job", "what": "ask", "at": NOW}]}):
            with self.subTest(closed=closed):
                projects.update(self.state, PID, lambda record: (clear(record), record.update(closed)))
                self.assertIn("收进来的话题做完不等于专项完成", project_tools.finish_gate(self.reload()))
        projects.update(self.state, PID, clear)
        member = "b" * 32
        write_topic(self.state, topic_id=member, chat_id=CHAT, harness_id="claude", project=projects.project_field(PID, projects.MEMBER))
        projects.add_member(self.state, PID, member)
        project_loop.heard(self.state, member, "这个话题再改一下")  # His word in a member topic: that topic's.
        self.assertTrue(self.reload()["owner_at"])
        self.assertIn("收进来的话题做完不等于专项完成", project_tools.finish_gate(self.reload()))
        project_loop.owner_turn(self.state, LEAD, CHAT, "om_1")  # His turn in the lead's topic.
        self.assertTrue(self.reload()["owner_lead_at"])
        self.assertEqual(project_tools.finish_gate(self.reload()), "")
        for kind in ("direct", "upgrade"):  # The owner's own words began these.
            projects.update(self.state, PID, lambda record: (clear(record), record.update(origin={"kind": kind})))
            self.assertEqual(project_tools.finish_gate(self.reload()), "")

    def test_state_updating_lead_tools_record_acted_without_opening_finish_gate(self):
        from covey.core import turn_source

        projects.update(self.state, PID, lambda record: record.update(origin={"kind": "tidy", "proposal": "p"}))
        # Read-only calls leave acted empty.
        self.tool("project_style")
        self.assertEqual(self.reload().get("acted") or [], [])
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}):
            self.tool("project_checklist")
            self.assertEqual(self.reload().get("acted") or [], [])
            self.tool("project_checklist", items=[{"criterion": "完成验收", "title": "完成验收"}])
            self.assertTrue(project_loop.busy_turn(self.reload(), "lead-job"))
            self.assertIn("checklist", self.reload()["acted"][-1]["whats"])
        self.tool("project_goal", text="迁完账单库")
        self.tool("project_style", detail="全")
        projects.update(self.state, PID, lambda record: record.pop("acted", None))
        remembered = self.tool("project_remember", kind="note", text="新库在二号机房")
        self.assertEqual(self.reload()["acted"][-1]["whats"], ["memory"])
        # Duplicate remember leaves acted untouched.
        projects.update(self.state, PID, lambda record: record.pop("acted", None))
        self.tool("project_remember", kind="note", text="新库在二号机房")
        self.assertEqual(self.reload().get("acted") or [], [])
        self.tool("project_memory_revise", op="update", id=remembered["data"]["id"], text="新库迁到三号机房")
        self.assertEqual(self.reload()["acted"][-1]["whats"], ["memory"])
        # Re-run checklist/goal/style in one turn to check all four kinds stay outside finish_gate.
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}):
            self.tool("project_checklist", items=[{"criterion": "补齐验收", "title": "补齐验收"}])
        self.tool("project_goal", text="迁完账单库并验完")
        self.tool("project_style", detail="简")
        whats = set(self.reload()["acted"][-1]["whats"])
        self.assertTrue({"checklist", "goal", "style", "memory"} <= whats)
        # None of these count as handing out work for tidy projects' finish_gate.
        self.assertIn("收进来的话题做完不等于专项完成", project_tools.finish_gate(self.reload()))

    def test_the_triage_tools_say_it_is_off_without_the_switch(self):
        for name, args in (("project_answer", {"thread": "T1", "answers": {}}), ("project_escalate", {"thread": "T1", "why": "x"})):
            answer = self.tool(name, **args)
            self.assertFalse(answer["ok"])
            self.assertIn("问题分流没有开", answer["text"])


class RefusalTest(ToolsCase):
    def test_only_a_leads_job_may_call_them(self):
        butler_job = write_job(self.state, "main-job-2", topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT, job_id=5, status="running")
        self.assertTrue(butler_job)
        request = Request("q1", "project_note", {"text": "x"}, "main-job-2", 0.0)
        answer = ButlerTools(self.env, butler_tools.TOOLS).execute(request)
        self.assertFalse(answer["ok"])
        self.assertIn("只有专项的负责人", answer["text"])
        write_job(self.state, "thread-job", topic_id="ab" * 16, chat_id=CHAT, job_id=6, status="running")
        gone = ButlerTools(self.env, butler_tools.TOOLS).execute(Request("q2", "project_note", {"text": "x"}, "thread-job", 0.0))
        self.assertFalse(gone["ok"])

    def test_with_the_switch_off_they_are_refused(self):
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            answer = ButlerTools(self.env, butler_tools.TOOLS).execute(Request("q3", "project_note", {"text": "x"}, "lead-job", 0.0))
        self.assertFalse(answer["ok"])
        self.assertEqual(self.reload().get("notes"), None)

    def test_the_loop_runs_a_lead_job_and_not_a_finished_one(self):
        ok = ButlerTools(self.env, butler_tools.TOOLS).execute(Request("q4", "project_note", {"text": "一句"}, "lead-job", 0.0))
        self.assertTrue(ok["ok"], ok)
        write_job(self.state, "lead-job", status="done")
        late = ButlerTools(self.env, butler_tools.TOOLS).execute(Request("q5", "project_note", {"text": "二句"}, "lead-job", 0.0))
        self.assertFalse(late["ok"])


class OutcomeTest(ToolsCase):
    def line(self, text="", job="lead-job"):
        return butler_reply.outcome_words(self.state, job, text, lead=True)

    def test_a_turn_that_opened_a_thread_says_so_as_the_butler_would(self):
        self.tool("project_topic_start", request_id="r1", title="导出旧账单", prompt="导出", workspace="project",
                  readonly=True, why="x")
        self.assertRegex(self.line(), r"^↪ 开了 T\d+「导出旧账单」")

    def test_else_the_note_it_recorded_the_finish_or_the_reply(self):
        self.assertEqual(self.line("好的，我先看一下情况再决定"), "已答：好的，我先看一下情况再决定")
        self.tool("project_note", text="导出完成，开始对账")
        self.assertEqual(self.line("好的"), "记进展：导出完成，开始对账")
        self.tool("project_finish", summary="账单迁完")
        self.assertEqual(self.line("好的"), "专项完成：账单迁完")

    def test_a_note_of_several_lines_is_one_line_here(self):
        # T1101: the note keeps its lines for the owner's report; the line on the lead's turn presses them.
        self.tool("project_note", text="导出完成\n1. 开始对账\n2. 明早迁第二批")
        self.assertEqual(self.line("好的"), "记进展：导出完成 1. 开始对账 2. 明早迁第二批")

    def test_the_butlers_line_never_looks_for_a_project(self):
        self.tool("project_note", text="一句")
        self.assertEqual(butler_reply.outcome_words(self.state, "lead-job", "好的"), "已答：好的")

    def test_say_outcome_takes_the_lead_role_and_not_a_topic(self):
        said = []
        cards = SimpleNamespace(say_outcome=lambda ctx, job, line: said.append(line) or True)
        turn = SimpleNamespace(status="done", verified_delivery=None, verified_outcome=None)
        job = SimpleNamespace(progress=object(), topic_id=LEAD, chat_id=CHAT, message_id="lead-pid-1", job_id=1)
        self.tool("project_note", text="一句")
        delivery = SimpleNamespace(job=job, ctx=self.ctx, turn=turn, cards=cards, runtime=self.app.runtime)
        with mock.patch.object(butler_reply.placement, "layout", return_value=butler_reply.placement.AREA), \
                mock.patch.object(butler_reply, "job_key", return_value="lead-job"):
            self.assertTrue(butler_reply.say_outcome(delivery))
        self.assertEqual(said, ["记进展：一句"])
        job.topic_id = "ab" * 16
        with mock.patch.object(butler_reply.placement, "layout", return_value=butler_reply.placement.AREA):
            self.assertFalse(butler_reply.say_outcome(delivery))


class HandoffTest(unittest.TestCase):
    def test_a_lead_hands_work_on_in_its_own_words_not_as_the_butler_for_the_owner(self):
        lead = butler_handoff.Asked(lead="迁移账单")
        for kind in (butler_handoff.START, butler_handoff.NEXT, butler_handoff.STEER):
            text = butler_handoff.note(kind, label="T41", title="导出", owner=lead)
            self.assertIn("迁移账单", text)
            self.assertNotIn("管家", text)
            self.assertNotIn("用户在私聊", text)
        self.assertEqual(butler_handoff.thread_head(butler_handoff.NEXT, lead), "负责人转来消息")
        self.assertEqual(butler_handoff.thread_head(butler_handoff.STEER, lead), "负责人转来补充")
        self.assertEqual(butler_handoff.shown(lead, "做这个", ()), "做这个")
        prompt = butler_handoff.handoff_prompt(butler_handoff.START, label="T41", title="导出", task="做这个", owner=lead)
        self.assertNotIn("用户原话", prompt)

    def test_a_leads_topic_is_told_only_what_must_be_asked_not_to_ask_about_every_choice(self):
        # P0-B: the note said "需要主人定的事（选择、部署……）照常提问" and its topics asked about every choice.
        lead = butler_handoff.Asked(lead="迁移账单")
        for kind in (butler_handoff.START, butler_handoff.NEXT):
            text = butler_handoff.note(kind, label="T41", title="导出", owner=lead)
            self.assertNotIn("选择、部署", text)
            # When to ask is the contract's (core/checkpoint.py ASK_TIERS), said there once; the note says what the
            # hand-on is allowed: here, nothing the owner approved.
            self.assertNotIn(checkpoint.ASK_SHORT, text)
            self.assertIn(checkpoint.MEMBER_APPROVAL_RULE, text)
            self.assertIn("要用户点头的事照常问", text)

    def test_a_handoff_need_not_say_never_to_ask(self):
        # P0-B: handoffs had to say "never ask" themselves. The butler's and the lead's tools that open a topic say the
        # topic knows when to ask, and so does the lead's rule on writing a handoff.
        self.assertIn("不用写“别问用户”", butler_tool_specs.ASK_NOTE)
        tools = {tool["name"]: tool for tool in (*butler_tool_specs.TOOLS, *butler_tool_specs.PROJECT_TOOLS)}
        for name in ("topic_start", "topic_fork", "project_topic_start"):
            self.assertIn(butler_tool_specs.ASK_NOTE, tools[name]["input_schema"]["properties"]["prompt"]["description"], name)
        self.assertIn("什么时候问用户话题自己知道，不用写“别问用户”", project_lead.lead_rules())

    def test_project_memory_revise_offers_the_two_kinds_its_refusals_name(self):
        """Its schema offered decision/constraint/contact/fact while project_remember and the refusals ("改成资料 note") named
        rule and note: a model held to the schema (Gemini, Codex) could not turn a rule of the lead's into a note."""
        spec = next(tool for tool in butler_tool_specs.PROJECT_TOOLS if tool["name"] == "project_memory_revise")
        self.assertEqual(spec["input_schema"]["properties"]["kind"]["enum"], ["rule", "note"])
        remember = next(tool for tool in butler_tool_specs.PROJECT_TOOLS if tool["name"] == "project_remember")
        self.assertEqual(remember["input_schema"]["properties"]["kind"]["enum"], ["rule", "note"])
        self.assertIn("每行末尾 [] 里的短码", spec["description"])  # Where the pack puts it (store_line).
        from covey.app.project import project_tools
        for kind in ("rule", "note", "constraint", "fact"):  # The older kinds of lines already there are still taken.
            self.assertIn(kind, project_tools.MEMORY_KINDS)

    def test_the_butlers_notes_are_as_they_were(self):
        owner = butler_handoff.Asked()
        self.assertIn("管家", butler_handoff.note(butler_handoff.START, label="T41", title="导出", owner=owner))
        self.assertEqual(butler_handoff.thread_head(butler_handoff.NEXT, owner), "管家转来你的消息")


class OffTest(Case):
    def test_with_the_switch_off_the_turn_and_the_tool_list_are_the_butlers_as_before(self):
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            job = SimpleNamespace(topic_id=LEAD, chat_id=CHAT, message_id="lead-1", job_id=1, kind="chat")
            ctx = dataclasses.replace(codex_context(self.state, "stream-json"), state_dir=self.state)
            out, message = session.butler_turn(ctx, job, "叫醒", None, mock.Mock(), self.logs.append)
            self.assertIs(out, ctx)
            self.assertEqual(message, "叫醒")
            self.assertEqual([tool["name"] for tool in butler_mcp.tool_list(
                {"COVEY_KNOWLEDGE": "0", "COVEY_BUTLER_RULES": "0", "COVEY_PROJECTS": "0", "COVEY_PROJECT_TIDY": "off"})], list(butler_tool_specs.NAMES))
            self.assertEqual(project_lead.settle_session(ctx, job, SimpleNamespace(), SimpleNamespace(), 1, "s"), (1, "s"))
            self.assertFalse(butler.is_lead(LEAD, CHAT))



class StorePackTest(Case):
    """T908 M5: with COVEY_MEMORY on the lead's pack reads the one store's three kinds, named as a member topic's turn names
    them, in the lead's own room (1000 / 1000 / 800 characters: not the member's 600 of decisions and 5 notes), the 资料 by
    what the turn hands it (a held question, the owner's words; the project's goal else), outside the memory's version."""

    def setUp(self):
        super().setUp()
        enter_context(self, mock.patch.dict(os.environ, {"COVEY_MEMORY": "1"}))
        self.member = "bb" * 32
        self.thread(self.member, "导出账单", 41)

    def pack(self, **kw):
        return project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=[], **kw)

    def add(self, text, kind="rule", said="owner", **kw):
        return memstore.add(self.state, kind=kind, scope="project", owner_key=PID, text=text, said=said,
                            by="owner" if said == "owner" else "lead", **kw)

    def test_the_three_kinds_by_their_names_with_codes_and_who_said_them(self):
        mine = self.add("发布只在周六", origin={"message_id": "om_r1"})
        theirs = self.add("合入前先同步主干", said="summary")
        old = self.add("以后都用旧版")  # No origin: never a ground alone, said so.
        decision = memstore.add_decision(self.state, scope="project", owner_key=PID, question="第一批迁哪些表？", answer="账单和流水",
                                         topic_key=self.member, question_ref="d" * 16 + "-1", now=NOW)
        pack = self.pack()
        self.assertIn(project_lead.STORE_HEAD, pack)
        # The short code at the end, as every memory block puts it (app/prompts.py memory_entry_line).
        self.assertIn(f"- 发布只在周六 [{mine.code}]\n", pack)
        self.assertIn(f"- 合入前先同步主干（负责人记的） [{theirs.code}]", pack)
        self.assertIn(f"- 以后都用旧版（无出处） [{old.code}]", pack)
        self.assertIn("- 第一批迁哪些表？→账单和流水（T41 · ", pack)
        self.assertIn(f" [{decision.code}]", pack)
        self.assertNotIn("〔", pack)
        self.assertLess(pack.index(project_lead.STORE_RULES), pack.index(project_lead.STORE_DECISIONS))
        for word in ("长期约定", "当前决定", "待核对参考", "专项记忆版本"):
            self.assertNotIn(word, pack)

    def test_the_leads_own_room_not_the_members(self):
        for n in range(8):  # 8 decisions of about 120 characters: 600 would hold 5, the lead's 1000 holds 8.
            memstore.add_decision(self.state, scope="project", owner_key=PID, question=f"第{n}批迁哪些表，迁完要不要对账" + "并核对" * 30,
                                  answer="迁", topic_key=self.member, question_ref=f"{n:016d}-1", now=NOW + n)
        for n in range(7):  # 7 notes of the goal's words, about 100 characters each: 5 for a member, 7 fit in 800.
            self.add(f"账单迁到新库第{n}步的做法：先导出、对账一致再切" + "的细节" * 25, kind="note", said="summary", now=NOW + n)
        pack = self.pack()
        decisions = pack.split(project_lead.STORE_DECISIONS, 1)[1].split("\n\n", 1)[0]
        self.assertEqual(len(re.findall(r" \[D\w+\]$", decisions, re.M)), 8)
        notes = pack.split(project_lead.STORE_NOTES, 1)[1].split("\n\n", 1)[0]
        self.assertEqual(len(re.findall(r" \[N\w+\]$", notes, re.M)), 7)  # By the goal: the turn hands no question nor words.

    def test_the_room_a_part_leaves_unused_is_lent_to_the_others_as_before(self):
        for n in range(20):  # No rules and no notes: the decisions take their room (1000 + 1000 + 800 = 2800 characters).
            memstore.add_decision(self.state, scope="project", owner_key=PID, text=f"决定{n:02d}：" + "迁" * 195,
                                  title=f"第{n}批", topic_key=self.member, question_ref=f"{n:016d}-1", now=NOW + n)
        pack = self.pack()
        decisions = pack.split(project_lead.STORE_DECISIONS, 1)[1].split("\n\n", 1)[0]
        self.assertEqual(len(re.findall(r" \[D\w+\]$", decisions, re.M)), 14)  # 2800 / 200.
        self.assertIn("另有 6 条较早的决定没列出", decisions)

    def test_the_notes_are_the_ones_the_held_question_and_the_owners_words_find(self):
        port = self.add("演示环境的网页服务监听在 8080 端口", kind="note", said="summary")
        mirror = self.add("镜像仓库在内网，拉取要走代理", kind="note", said="summary")
        by_words = self.pack(words="镜像仓库拉取要走代理吗？")
        self.assertIn(mirror.code, by_words)
        self.assertNotIn(port.code, by_words)
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_TRIAGE": "1"}):
            write_json(self.state / "questions" / ("c" * 16 + ".json"), {
                "token": "c" * 16, "topic_id": self.member, "chat_id": CHAT, "job_id": 41, "status": "pending", "blocking": True,
                "display_pending": True, "created_at": NOW, "triage": {"state": "held", "deadline": NOW + 180},
                "questions": [{"id": "0", "question": "演示环境的网页服务端口是多少？", "options": [{"label": "8080"}, {"label": "9090"}]}]})
            held = self.pack()
        self.assertIn(port.code, held.split(project_lead.STORE_NOTES, 1)[1])

    def test_the_notes_are_not_in_the_version_a_resumed_session_reads(self):
        self.add("发布只在周六", origin={"message_id": "om_r1"})
        self.add("镜像仓库在内网，拉取要走代理", kind="note", said="summary")
        keep = {}
        project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=[], keep=keep, words="镜像仓库怎么拉")
        again = project_lead.state_pack(self.state, self.reload(), "lead-2", full=False, receipts=[], sent=keep,
                                        words="镜像仓库怎么拉")
        self.assertIn(project_lead.MEMORY_SAME.format(version=keep["memory"]), again)
        self.assertIn("镜像仓库在内网", again)  # Said each turn, never folded into the version.

    def test_with_the_memory_off_the_pack_reads_the_three_parts_as_before(self):
        project_memory.add(self.state, PID, "发布只在周六", "constraint", "owner", origin={"message_id": "om_r1"})
        with mock.patch.dict(os.environ, {"COVEY_MEMORY": "0"}):
            pack = self.pack()
        self.assertIn(project_lead.LEAD_MEMORY_HEAD, pack)
        self.assertIn("规矩（用户明说以后都照做的）", pack)

    def test_the_leads_rules_say_to_hand_on_the_decisions_just_made(self):
        self.assertIn("别的话题刚定的决定写进去", project_lead.lead_rules())
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_TRIAGE": "1", "COVEY_COLLAB": "1"}):
            rules = project_lead.lead_rules(noted=True)
            tools = json.dumps(butler_tool_specs.lead_tools({"COVEY_PROJECT_TRIAGE": "1"}), ensure_ascii=False)
        self.assertIn("evidence 写专项记忆短码或 msg:<消息 id>", rules)
        for word in ("长期约定", "当前决定", "待核对参考"):
            self.assertNotIn(word, project_lead.lead_rules())
            self.assertNotIn(word, rules)
            self.assertNotIn(word, tools)


if __name__ == "__main__":
    unittest.main()


class MemoryPickToolsTest(ToolsCase):
    """派活时挑带 for a lead (T923 DESIGN §3): project_topic_start and project_topic_send take ``memory`` of 全局 and of the
    lead's own project, never another project's; the topic's turns then carry them under 负责人带给本话题的."""

    def note(self, text, scope="global", owner_key=""):
        return memstore.add(self.state, kind="note", scope=scope, owner_key=owner_key, text=text, said="owner", by="owner")

    def test_the_lead_picks_global_and_its_project_and_the_topics_turn_carries_them(self):
        from covey.app.memory import memory_turn
        from covey.app.prompts import PICKED_HEAD
        other = "f6e5d4c3b2a1"
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="别的", project_id=other, now=NOW))
        deploy = self.note("Covey 的专项话题改完、检查过就直接部署到用户本机现网")
        mine = self.note("迁移账单的预检脚本在 scripts/check.sh", scope="project", owner_key=PID)
        theirs = self.note("别的专项的库只读", scope="project", owner_key=other)
        answer = self.tool("project_topic_start", request_id="m1", title="导出", prompt="导出账单", workspace="project",
                           readonly=False, why="x", memory=[deploy.code, theirs.code])
        self.assertTrue(answer["ok"], answer)
        self.assertIn(f"带上了记忆「{deploy.title}」", answer["text"])
        self.assertIn(f"「{theirs.title}」：只能带全局的或本专项的", answer["text"])
        topic = answer["data"]["topic_id"]
        sent = self.tool("project_topic_send", request_id="m2", thread=answer["data"]["label"], text="再核对一遍",
                         memory=[mine.code])
        self.assertTrue(sent["ok"], sent)
        data = json.loads((self.state / "topics" / topic / "topic.json").read_text())
        self.assertEqual([(row["code"], row["by"]) for row in data["memory_carried"]], [(deploy.code, "lead"), (mine.code, "lead")])
        memory_turn._plans.clear()
        ctx = SimpleNamespace(state_dir=self.state, topic_id=topic, workspace_name="", device="", options={})
        job = SimpleNamespace(topic_id=topic, chat_id=CHAT, message_id="om_m3", job_id=3, user_text="接着做", sender_id="")
        with mock.patch.dict(os.environ, {"COVEY_MEMORY": "1", projects.MEMORY_ENV: "1"}):
            tail = memory_turn.tail(ctx, job, lambda: True)
        self.assertIn(PICKED_HEAD.format(who="负责人"), tail)
        self.assertIn(deploy.text, tail)
        self.assertIn(mine.text, tail)


class RunnerContinuationTest(ToolsCase):
    """T1170: the owner answered a lead's question while its task runner still ran, so the runner asked the Bridge to queue
    the answer's continuation (app/runner_ipc.py serve_requests), which finds the topic by its topic.json (app/topics.py
    topic_target). A lead's has no root message: the continuation got the context of no topic and was refused with
    "任务未提交：模型配置无法确认。[Errno 2] No such file or directory: '<state>/topic.json'"."""

    def setUp(self):
        super().setUp()
        self.claude = self.app.apps["claude"]
        # The submission check as it runs live (UnifiedCase stubs it): it reads the topic's topic.json.
        del self.claude.models.prepare_submission_context
        base = self.claude.harness.context
        self.model, self.effort = base.model, base.effort
        # The lead's topic.json as app/project/projects.py step_lead writes it: no root message.
        write_topic(self.state, {"topic_id": LEAD}, topic_id=LEAD, chat_id=CHAT, root_id="", thread_id="",
                    harness_id="claude", binding_revision=1, project=projects.project_field(PID, projects.LEAD),
                    workspace_locked=True, harness_locked=True, model_settings_snapshot=True, model=self.model,
                    effort=self.effort, workspace_name="project", workdir=str(self.work))

    def test_a_rootless_topic_is_entered_by_its_topic_json(self):
        from covey.app.topics import topic_target

        target = topic_target(self.claude, CHAT, json.loads(topic_file(self.state, LEAD).read_text()))
        self.assertEqual(target.topic_id, LEAD)
        self.assertEqual(target.history_path, topic_file(self.state, LEAD).parent / "history.jsonl")
        self.assertEqual(target.reply_to_message_id, "")  # A new message at the chat's top level, as a lead's wake-up.
        self.assertEqual((Path(target.workdir), target.workspace_name), (self.work.resolve(), "project"))
        self.assertEqual(target.options.get("harness_id"), "claude")
        with self.assertRaises(ValueError):
            topic_target(self.claude, CHAT, {"root_id": "", "workdir": str(self.work), "workspace_name": "project"})

    def test_an_answers_continuation_from_a_task_runner_is_queued_in_the_lead(self):
        from covey.app import runner_ipc
        from covey.core import run_dir
        from covey.core.state import read_json

        directory = self.state / "runner-requests"
        (directory / run_dir.REQUESTS).mkdir(parents=True)
        op = run_dir.post(directory / run_dir.REQUESTS, {
            "kind": "enqueue_answer", "harness": "claude", "chat_id": CHAT, "topic_id": LEAD,
            "message_id": "answer-" + "c" * 16, "text": "先适配，再开归档", "model": self.model, "effort": self.effort,
            "recovery_context": None, "deadline": time.time() + 30, "title": "", "display": ""})
        gateway = SimpleNamespace(apps=self.app.apps, runtime=self.app.runtime)
        with mock.patch.object(self.claude.messenger, "reply") as said:
            runner_ipc.serve_requests(gateway, None, SimpleNamespace(message_id="lead-job"), self.ctx, directory)
        reply = read_json(directory / run_dir.REPLIES / (op + ".json"))
        self.assertTrue(reply["ok"], reply)
        self.assertNotIn("模型配置无法确认", repr(said.call_args_list))
        job = self.app.runtime.jobs.find(reply["job_id"], "answer-" + "c" * 16)
        self.assertIsNotNone(job)
        self.assertEqual((job.topic_id, Path(job.history_path)), (LEAD, topic_file(self.state, LEAD).parent / "history.jsonl"))
        self.assertEqual((job.model, job.effort), (self.model, self.effort))


class RootlessRetryTest(RunnerContinuationTest):
    """The other way a task of a topic with no root message (a project's lead, the butler's) is entered again: an automatic
    retry and the web page's 检查并继续 (app/turns/auto_retry.py retry_context, checked_target). It looked the topic up by the
    job's own message, which for the Bridge's own messages (``answer-…`` an answer's continuation once T1170 let it queue,
    ``main-…`` the butler's hand-on, ``auto-retry-N-k`` a retry's) routes nowhere: context_for_topic made a new topic of it,
    took a T number and cancelled the retry as unavailable."""

    def topics(self):
        folder = self.state / "topics"
        return (sorted(path.name for path in folder.iterdir() if path.is_dir() and path.name != "aliases"),
                (folder / "counter.json").read_text() if (folder / "counter.json").exists() else "")

    def failed(self, message_id, **fields):
        return write_job(self.state, message_id, topic_id=LEAD, chat_id=CHAT, job_id=5, message_id=message_id,
                         backend="claude", harness_id="claude", binding_revision=1, status="failed",
                         history_path=str(topic_file(self.state, LEAD).parent / "history.jsonl"), **fields)

    def test_a_retry_of_a_bridge_message_stays_in_the_lead_and_makes_no_topic(self):
        from covey.app.turns import auto_retry

        for message in ("answer-" + "c" * 16, "main-tok", "auto-retry-5-1"):
            with self.subTest(message=message):
                record = self.failed(message, reply_to_message_id="")
                before = self.topics()
                reason, target = auto_retry.checked_target(self.app, self.claude, record, [record])
                self.assertEqual(reason, "")
                self.assertEqual((target.topic_id, target.history_path),
                                 (LEAD, topic_file(self.state, LEAD).parent / "history.jsonl"))
                self.assertEqual(target.reply_to_message_id, "")
                self.claude.models.prepare_submission_context(target)  # T1170's symptom: <state>/topic.json not found.
                self.assertEqual(self.topics(), before)  # No topic made of the job's message, no T number taken.

    def test_a_retry_of_the_owners_message_goes_by_its_alias_as_before(self):
        from covey.app.turns import auto_retry
        from covey.core.topics import message_topic, remember_topic_message

        remember_topic_message(self.state, LEAD, CHAT, "om_owner_words")
        record = self.failed("om_owner_words")
        before = self.topics()
        target = auto_retry.retry_context(self.claude, record, auto_retry.record_topic(self.claude, record))
        self.assertEqual((target.topic_id, message_topic(self.state, CHAT, "om_owner_words")), (LEAD, LEAD))
        self.assertEqual(self.topics(), before)


COVEY_ROOT = Path(__file__).resolve().parents[1] / "covey"
# Who may call core/topics.py context_for_topic itself (Submission.event_context and topic_target are the way in): given
# no ``default`` it makes a topic of a message no alias routes, which only a message that opens one may do.
CONTEXT_FOR_TOPIC = {"app/app.py": "a Feishu click, by its card's message or the message's metadata",
                     "app/butler/forks.py": "a fork's new root message", "app/proxy/proxy_topics.py": "代答's new root message",
                     "app/turns/auto_retry.py": "retry_context: a root, or a message whose alias routes to the topic",
                     "core/workspaces.py": "topic_context, with the default workspace"}


class ContextForTopicCallersTest(unittest.TestCase):
    def test_only_the_listed_modules_call_context_for_topic(self):
        """A new caller that builds an event of a rootless topic's message (T1170, the retry's) would make a topic of it."""
        import ast

        found = set()
        for path in sorted(COVEY_ROOT.rglob("*.py")):
            relative = path.relative_to(COVEY_ROOT)
            if relative.parts[0] == "backends" or str(relative) == "core/topics.py":
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "context_for_topic":
                    found.add(str(relative))
        self.assertEqual(found, set(CONTEXT_FOR_TOPIC))


class ToneGuardTest(ToolsCase):
    def test_lead_report_and_handoff_reject_narrow_jargon_and_allow_tech_facts(self):
        from covey.app.project import project_tools

        bad_report = self.tool("project_note", text="这一批已经完成闭环，请主人确认。", report=True)
        self.assertFalse(bad_report["ok"])
        self.assertEqual(bad_report["data"].get("refused"), "tone")
        self.assertIn("闭环", bad_report["text"])
        ok_private = self.tool("project_note", text="先记一条内部备忘，待摸底。", report=False)
        self.assertTrue(ok_private["ok"])

        bad_start = self.tool("project_topic_start", title="查接口", prompt="务必在今天内完成体检，严禁跳过。")
        self.assertFalse(bad_start["ok"])
        self.assertEqual(bad_start["data"].get("refused"), "tone")
        self.assertIn("务必", bad_start["text"])
        self.assertIn("体检", bad_start["text"])

        member = "bb" * 32
        write_topic(self.state, topic_id=member, chat_id=CHAT, topic_number=41, title="查接口",
                    project=projects.project_field(PID, projects.MEMBER))
        projects.add_member(self.state, PID, member)
        bad_send = self.tool("project_topic_send", thread="T41", text="这是红线，请按主人要求收官。")
        self.assertFalse(bad_send["ok"])
        self.assertEqual(bad_send["data"].get("refused"), "tone")

        clean = ("看 T1255 的 `/mnt/data/app/run.py` 和提交 `a1b2c3d4`，用户原话里写了“体检”和 `闭环`。"
                 "\n```\n严禁=1\n```\n把测试跑通再交回结果。")
        self.assertEqual(project_tools._bad_tone_words((clean,), check_pressure=True), [])
        ok_report = self.tool("project_note", text="T1255 已把 `run.py` 改好，提交 `a1b2c3d4`，单测 42 例全过。", report=True)
        self.assertTrue(ok_report["ok"])

    def test_project_finish_rejects_jargon_and_literal_calques(self):
        bad = self.tool(
            "project_finish",
            summary="已按 0 节点待命口径完成收尾，单机边车首验通过，本机主检出零生产变更并兜底落盘。",
        )
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["data"].get("refused"), "tone")
        for expected in ("“口径”写“标准或做法”", "“边车”写“sidecar”", "“首验”写“首次验证”",
                         "“主检出”写“本地主分支”", "“零生产变更”写“没有生产变更”", "“兜底”写“备选方案”", "“落盘”写“存好文件”"):
            self.assertIn(expected, bad["text"])
        ok = self.tool("project_finish", summary="模型已按 0 节点待命配好，单机 sidecar 首次验证通过，本地主分支文档已存好。")
        self.assertTrue(ok["ok"], ok)

    def test_handoffs_guard_plain_swaps_zero_hype_and_overlong_wide_table_demands(self):
        member = "bc" * 32
        write_topic(self.state, topic_id=member, chat_id=CHAT, topic_number=42, title="查问题",
                    project=projects.project_field(PID, projects.MEMBER))
        projects.add_member(self.state, PID, member)

        # project_topic_start / send / fork all enforce PLAIN_WORDS, 降级/断连, and Arabic 0+failure words.
        bad_start = self.tool("project_topic_start", title="核对线上", prompt="先把现网日志落盘，确保 0 报错且 0 断连。")
        self.assertFalse(bad_start["ok"])
        self.assertEqual(bad_start["data"].get("refused"), "tone")
        for expected in ("“现网”写“线上”", "“落盘”写“存好文件”", "“0 报错”写“没有报错”", "“0 断连”写“没有断开连接”"):
            self.assertIn(expected, bad_start["text"])

        bad_send = self.tool("project_topic_send", thread="T42", text="确认 0 失败、0 误杀、零降级后再收口。")
        self.assertFalse(bad_send["ok"])
        self.assertEqual(bad_send["data"].get("refused"), "tone")
        for expected in ("“0 失败”写“没有失败”", "“0 误杀”写“没有误杀”", "“零降级”写“没有降级”", "“收口”写“收尾”"):
            self.assertIn(expected, bad_send["text"])

        bad_fork = self.tool("project_topic_fork", thread="T42", title="另查方案", prompt="换一套兜底思路排查网络断连。")
        self.assertFalse(bad_fork["ok"])
        self.assertEqual(bad_fork["data"].get("refused"), "tone")
        self.assertIn("“兜底”写“备选方案”", bad_fork["text"])
        self.assertIn("“断连”写“连接断开”", bad_fork["text"])

        # Over 1,000 zi + wide-table demand is refused with guidance to shorten and use file paths.
        filler = "请结合指定仓库文件核对每个步骤的实际输入输出，并将完整证据整理到本次运行的产物目录里。" * 28
        overlong_table = self.tool(
            "project_topic_start",
            title="汇总对比",
            prompt=filler + "最后给出一份 5-6 维对比表和分类量化表。",
        )
        self.assertFalse(overlong_table["ok"])
        self.assertEqual(overlong_table["data"].get("refused"), "tone")
        self.assertIn("超过 1000 字", overlong_table["text"])
        self.assertIn("文件路径", overlong_table["text"])

        # Over 1,000 zi with clean everyday prose and no forced wide table is allowed (no false block).
        clean_long = self.tool("project_topic_start", title="复杂多文件改造", prompt=filler)
        self.assertTrue(clean_long["ok"], clean_long)

    def test_goal_checklist_remember_revise_and_ask_enforce_plain_words_with_exemptions(self):
        bad_goal = self.tool("project_goal", text="完成全链路闭环，确保 0 报错")
        self.assertFalse(bad_goal["ok"])
        self.assertEqual(bad_goal["data"].get("refused"), "tone")
        self.assertIn("闭环", bad_goal["text"])
        self.assertIn("“0 报错”写“没有报错”", bad_goal["text"])

        ok_goal = self.tool(
            "project_goal",
            text="按 /mnt/work/covey/reply_check.py 核对 `plain_word_swaps`，参考用户原话“闭环”改清文案",
        )
        self.assertTrue(ok_goal["ok"], ok_goal)

        with mock.patch.dict(os.environ, {"COVEY_COLLAB": "1"}):
            bad_check = self.tool(
                "project_checklist",
                items=[{"id": "I1", "title": "统一口径", "criterion": "验证 0 误杀后落盘"}],
            )
            self.assertFalse(bad_check["ok"])
            self.assertEqual(bad_check["data"].get("refused"), "tone")
            self.assertIn("“口径”写“标准或做法”", bad_check["text"])
            self.assertIn("“0 误杀”写“没有误杀”", bad_check["text"])

            bad_action = self.tool(
                "project_checklist",
                actions=[{"id": "A1", "title": "线上排查", "note": "核对网络断连与兜底策略"}],
            )
            self.assertFalse(bad_action["ok"])
            self.assertEqual(bad_action["data"].get("refused"), "tone")

        bad_mem = self.tool("project_remember", kind="rule", title="按闭环验收", text="修改后确保 0 失败并落盘")
        self.assertFalse(bad_mem["ok"])
        self.assertEqual(bad_mem["data"].get("refused"), "tone")
        self.assertIn("闭环", bad_mem["text"])

        mem_id = self.tool("project_remember", kind="note", title="核对方式", text="先看本地测试日志再改")["data"]["ref"].rsplit(":", 1)[-1]
        bad_revise = self.tool("project_memory_revise", op="update", id=mem_id, text="先核对现网口径")
        self.assertFalse(bad_revise["ok"])
        self.assertEqual(bad_revise["data"].get("refused"), "tone")

        bad_ask = self.tool(
            "project_ask",
            summary="确认是否按新口径推进",
            questions=[{
                "id": "q1",
                "header": "策略选择",
                "question": "要不要启用兜底方案？",
                "kind": "other",
                "options": [{"label": "按方案 A（推荐）", "description": "保证 0 报错"}],
            }],
        )
        self.assertFalse(bad_ask["ok"])
        self.assertEqual(bad_ask["data"].get("refused"), "tone")
        self.assertIn("“口径”写“标准或做法”", bad_ask["text"])
        self.assertIn("“兜底”写“备选方案”", bad_ask["text"])
        self.assertIn("“0 报错”写“没有报错”", bad_ask["text"])

        ok_ask = self.tool(
            "project_ask",
            summary="确认是否采用备选方案",
            questions=[{
                "id": "q1",
                "header": "策略选择",
                "question": "查看 `covey/core/reply_check.py` 后，是否按方案 A 执行？",
                "kind": "other",
                "options": [{"label": "按方案 A（推荐）", "description": "能直接避免报错"}],
            }],
        )
        self.assertTrue(ok_ask["ok"], ok_ask)


class ReportShapeTest(ToolsCase):
    """A report the owner reads (project_note, report=True) says the result, what changed and what is next; the ids, figures
    and parentheses of a member topic's delivery stay in that topic. One written as the delivery pasted in, or in the words
    of the repositories and logs, is refused with where it is dense and the everyday words to use."""

    # Shaped as a lead's report the owner found unreadable: each line a dump of ids, figures and parentheses.
    DENSE = ("推理服务现网已完成旧 v2 清理归零，新的 2×16 整机 v3（镜像 1.0.0.18 + 分段图 + 防裂脑）已切回试跑网关，全套验收通过。\n\n"
             "- 现网与旧资源清理：旧 4×8 部署 31234567 与合约 20001 已双回读归零；新 2×16 整机 32 卡组（部署 31234999、合约 20002，"
             "到期 12-07 08:00）经 v1414 满准入 32 生效，32/32 网关实例健康、漂移 0 error，别的业务未受影响。\n"
             "- 实测验收结果：直连 7/7、经网关功能全过；半准入 c=16 热身 155/155 零失败（吞吐 6,401.9、前缀命中 87.70%）；"
             "满准入 c=32 48 分钟爬坡 431/431 零报错零抢占（前缀命中 91.17%、并发打满 32.0）。\n\n"
             "抽查发现主检出尚落后最后一笔文档合并（!565），已让 T12 补齐。")
    # The same news as the owner asked for it: a line of result, then two or three short items.
    PLAIN = ("推理服务线上已经切到 v3，32 并发放开了，现在可以正常用。\n"
             "- 旧的 4×8 实例和合约都清理掉了，新版本带上了分段图和避免多机冲突的修复\n"
             "- 试跑网关上的功能和 48 分钟压测都跑过了，没有报错和抢占，别的业务没受影响（具体部署号和压测数在 T12 里）\n"
             "- 本地仓库还差最后那笔验收文档没拉齐，我已经让 T12 补上了，复核完就收尾")

    def test_a_report_pasted_from_a_delivery_is_refused_with_where_and_what_to_say(self):
        answer = self.tool("project_note", text=self.DENSE, report=True, kind="milestone")
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["data"].get("refused"), "tone")
        text = answer["text"]
        self.assertRegex(text, r"第 3 行 \d+ 字里有 \d+ 个编号和数字、\d+ 组括号")
        self.assertRegex(text, r"第 4 行 \d+ 字里有")
        self.assertNotIn("第 1 行", text)  # The result line is a sentence.
        for words in ("结论单独一行", "两三条短列表", "明细在 T12", "“零失败”写“没有失败”", "“零报错”写“没有报错”",
                      "“现网”写“线上”", "“裂脑”写“多机冲突”", "“主检出”写“本地主分支”", "改好再调一次"):
            self.assertIn(words, text)
        self.assertNotIn("notes", self.reload())  # Nothing kept of a refused report.
        # The same text as a note on the card only is kept: the owner does not read it as a message.
        self.assertTrue(self.tool("project_note", text=self.DENSE, kind="note")["ok"])

    def test_a_report_dense_only_as_a_whole_is_refused_too(self):
        rows = "\n".join(f"- 第 {n} 批：{n * 101} 条、{n * 7}% 、{n}/{n + 2}" for n in range(1, 8))
        text = project_tools.report_fix("第一批迁完。\n" + rows)
        self.assertIn("整条有", text)
        self.assertIn("明细在 T12", text)

    def test_report_fix_and_project_finish_catch_unparenthesized_bare_code_stacks(self):
        bare_stack = (
            "本轮补齐了权限与超时处理。\n"
            "- 拦住 r13 降级交部分包、067 凭据、b1/008 跨机误拒和 b2/013 意图反转\n"
            "- 后续继续核对验证结果"
        )
        fix = project_tools.report_fix(bare_stack)
        self.assertIn("堆了太多题号或编号", fix)
        self.assertIn("明细在 T12", fix)
        refused_note = self.tool("project_note", text=bare_stack, report=True, kind="milestone")
        self.assertFalse(refused_note["ok"])
        self.assertEqual(refused_note["data"].get("refused"), "tone")
        refused_finish = self.tool("project_finish", summary=bare_stack)
        self.assertFalse(refused_finish["ok"])
        self.assertEqual(refused_finish["data"].get("refused"), "tone")

        # Mentioning 1-2 case IDs with plain explanation is still allowed.
        mild = "本轮修完两类边界问题：case027 仿真环境缺行人已补齐，case036 权限校验已生效，完整清单在 T12。"
        self.assertEqual(project_tools.report_fix(mild), "")
        self.assertTrue(self.tool("project_note", text=mild, report=True, kind="milestone")["ok"])

    def test_short_syncs_and_everyday_words_go_through(self):
        for text in (self.PLAIN,
                     "推理跑到 616/768（80%），剩下的预计 00:25 前跑完；跑完我补齐对比表，再请你定先攻哪个瓶颈",
                     "T12 已把 `run.py` 改好，提交 `a1b2c3d4`，单测 42 例全过。",
                     "计数器已经清零，零碎的告警也收拾掉了，零点前会再跑一轮。",
                     "用户原话里提到“现网”和“零报错”，我按线上环境理解。",
                     "第一批 576 条双审都写完了，没有缺的。\n- 第二批 T153 在跑，预计 18:00 前出结果\n- 有 3 条源数据缺字段，名单在 T153 里",
                     "日志里是这样写的：\n```\n现网 35792627 drift 0 error，回读 1/1 2/2 3/3 4/4 5/5 6/6 7/7 8/8\n```\n意思是线上没有漂移。"):
            self.assertEqual(project_tools.report_fix(text), "", text)
            self.assertTrue(self.tool("project_note", text=text, report=True)["ok"], text)


class MemoryLimitAlignmentTest(ToolsCase):
    def test_memory_text_over_limit_is_refused_by_zi_count_and_tool_spec_documents_rule_caps(self):
        from covey.core import butler_tool_specs, memstore

        spec = next(tool for tool in butler_tool_specs.PROJECT_TOOLS if tool["name"] == "project_remember")
        self.assertIn("最多 10 条、共 1000 字", spec["description"])
        # Over 200 zi is refused explicitly rather than silently truncated.
        too_long = "规" * 201
        refused = self.refused("project_remember", kind="rule", text=too_long)
        self.assertIn("最多 200 字", refused)
        self.assertIn("Bridge 不替你截断", refused)
        # project_memory_revise also refuses over 200 zi instead of silently slicing.
        entry_id = self.tool("project_remember", kind="note", text="先核对基准数")["data"]["ref"].rsplit(":", 1)[-1]
        revise_refused = self.refused("project_memory_revise", op="update", id=entry_id, text="改" * 201)
        self.assertIn("最多 200 字", revise_refused)
        # lead_room counts by zi_count (160 ASCII chars = 80 zi, not 160).
        self.tool("project_remember", kind="rule", text="a" * 160)
        count, used = project_tools.lead_room(self.state, PID)
        self.assertEqual((count, used), (1, 80))
        # revise_decision refuses over DECISION_CHARS instead of silently slicing.
        dec = memstore.add_decision(self.state, scope="project", owner_key=PID,
                                    text="先走方案一", said="summary", by="lead")
        dec_refused = self.refused("project_memory_revise", op="update", id=dec.code, text="定" * (memstore.DECISION_CHARS + 1))
        self.assertIn(f"最多 {memstore.DECISION_CHARS} 字", dec_refused)


class LatestTurnTest(Case):
    """A member topic's latest turn, as its row, the 收尾 gate, the project card, the 派发卡 and the butler's topics_list read
    it: a message merged into its running turn as a supplement and a queued one taken out of the queue come later by job
    number, but neither is a turn of the topic (core/jobs.py newest_turn)."""

    TOPIC = "b1" * 16

    def merged_and_withdrawn(self):
        write_job(self.state, "om_more", topic_id=self.TOPIC, chat_id=CHAT, job_id=8, status="cancelled",
                  merged_into_job_id=7, status_message="已作为补充交给在做的任务 #7，不再单独做")
        write_job(self.state, "om_dropped", topic_id=self.TOPIC, chat_id=CHAT, job_id=9, status="cancelled",
                  never_started=True, cancel_requested_by="card")

    def test_a_turn_waiting_for_the_owner_stays_the_members_latest(self):
        from covey.app.project import project_facts

        self.thread(self.TOPIC, "迁移订单库", 31)
        write_job(self.state, "om_wait", topic_id=self.TOPIC, chat_id=CHAT, job_id=7, status="waiting_user",
                  status_message="等你回答：选哪个库")
        write_json(self.state / "questions" / ("a" * 16 + ".json"), {
            "token": "a" * 16, "topic_id": self.TOPIC, "chat_id": CHAT, "job_key": "om_wait", "job_id": 7,
            "status": "pending", "created_at": NOW})
        self.merged_and_withdrawn()
        row = project_lead.member_row(self.state, self.TOPIC)
        # Before: the merged record was the latest, the member read 已停止 and the 收尾 gate let the project end.
        self.assertEqual((row["status"], row["live"], row["waiting"], row["ended"]), ("等用户回答", True, True, False))
        self.assertEqual(project_lead.live_members(self.state, {"threads": [self.TOPIC]}), ["T31"])
        self.assertEqual(project_facts.newest_job(self.state, self.TOPIC)["job_id"], 7)
        self.assertEqual(dispatch_cards.current_job(self.state, {"mid": "om_wait", "topic_id": self.TOPIC})["job_id"], 7)

    def test_a_member_whose_turns_all_went_to_the_archive_reads_as_it_did_before(self):
        self.thread(self.TOPIC, "迁移订单库", 31)
        write_job(self.state, "om_done", topic_id=self.TOPIC, chat_id=CHAT, job_id=7, status="done", final_text="订单库迁完了")
        shown = ("status", "said", "live", "waiting", "ended")
        before = project_lead.member_row(self.state, self.TOPIC)
        record = read_job_record(job_path(self.state, "om_done"))
        self.assertTrue(job_archive.archive_one(self.state, job_path(self.state, "om_done").name, job_archive.month_of(record),
                                                lambda current: True))
        after = project_lead.member_row(self.state, self.TOPIC)
        self.assertEqual({key: after[key] for key in shown}, {key: before[key] for key in shown})
        self.assertTrue(after["ended"])

    def test_a_failed_turn_with_its_retry_to_come_and_a_running_one_are_read_through_them(self):
        from covey.core.jobs import topic_job_records

        self.thread(self.TOPIC, "迁移订单库", 31)
        write_job(self.state, "om_fail", topic_id=self.TOPIC, chat_id=CHAT, job_id=7, status="failed",
                  auto_retry_state="pending")
        self.merged_and_withdrawn()
        self.assertTrue(project_lead.topic_load(self.state, self.TOPIC, now=NOW)["auto_retry"])
        running = "c1" * 16
        self.thread(running, "补索引", 32)
        write_job(self.state, "om_run", topic_id=running, chat_id=CHAT, job_id=17, status="running", phase="改表结构")
        write_job(self.state, "om_also", topic_id=running, chat_id=CHAT, job_id=18, status="cancelled",
                  merged_into_job_id=17, user_text="顺便把旧索引删了")
        records = sorted(topic_job_records(self.state, running), key=lambda r: int(r["job_id"]))
        row, _ = butler_tools.topic_row(SimpleNamespace(state_dir=self.state, topics=None), running, records, [],
                                        set(), NOW)
        self.assertEqual(row["said"], "在做：改表结构")  # Before: 在做：顺便把旧索引删了 (the supplement's words).
