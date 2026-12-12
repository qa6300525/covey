"""Unit and consistency tests for covey/core/limits.py."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from covey.app.butler import batch_switch, butler_knowledge, butler_projects, butler_search, butler_tools, butler_topics
from covey.app.memory import memory_picks, memory_turn
from covey.app.project import project_lead, project_tools, triage
from covey.core import (
    butler_tool_specs,
    criteria,
    limits,
    memory_review,
    memstore,
    project_actions,
    project_checklist,
    project_memory,
    projects,
    schedules,
    topics,
)
from covey.core.text import ZI_RULE, zi_count


def _tool_by_name(name: str) -> dict:
    pool = (
        *butler_tool_specs.TOOLS,
        *butler_tool_specs.PROJECT_TOOLS,
        *butler_tool_specs.TRIAGE_TOOLS,
        *butler_tool_specs.CHECKLIST_TOOLS,
        *butler_tool_specs.TOPIC_FIRST_TOOLS,
        *butler_tool_specs.BUTLER_PROJECT_TOOLS,
    )
    for item in pool:
        if item["name"] == name:
            return item
    raise KeyError(name)


class LimitsModuleTest(unittest.TestCase):
    def test_count_text_and_cut_zi_follow_zi_rule(self):
        # 200 ASCII characters = 100 zi (within 200 zi), whereas 200 CJK characters = 200 zi.
        mixed = "发布步骤：" + "abcd1234" * 30  # 5 CJK + 240 ASCII = 125 zi, len=245
        self.assertEqual(limits.count_text(mixed, limits.UNIT_ZI), 125)
        self.assertEqual(limits.count_text(mixed, limits.UNIT_CHAR), 245)
        self.assertFalse(limits.LIMIT_MEMORY_TEXT.exceeds(mixed))
        self.assertEqual(limits.cut_zi(mixed, limits.MEMORY_TEXT_CHARS), mixed)

        long_cjk = "字" * 210
        self.assertTrue(limits.LIMIT_MEMORY_TEXT.exceeds(long_cjk))
        cut_value = limits.cut_zi(long_cjk, limits.MEMORY_TEXT_CHARS)
        self.assertEqual(zi_count(cut_value), limits.MEMORY_TEXT_CHARS)
        self.assertEqual(limits.cut_zi("  一\n  二  ", 0), "")
        with self.assertRaises(ValueError):
            limits.count_text("abc", "bytes")

    def test_overlong_message_reports_exact_excess_and_longest_lines(self):
        text = "短行\n" + ("中" * 12) + "\n" + ("长" * 15)
        msg = limits.overlong_message("text", text, 20)
        self.assertIn("text 最多 20 字", msg)
        self.assertIn("至少要删 9 字", msg)
        self.assertIn(ZI_RULE, msg)
        self.assertIn("第 3 行 15 字", msg)
        self.assertIn("第 2 行 12 字", msg)

    def test_limit_within_words_and_item_measurement(self):
        self.assertEqual(limits.LIMIT_ASK_COUNT.within_words(), f"最多 {limits.ASK_MAX} 条")
        self.assertTrue(limits.LIMIT_ASK_COUNT.exceeds([1, 2, 3, 4, 5]))
        self.assertFalse(limits.LIMIT_ASK_COUNT.exceeds([1, 2, 3, 4]))
        self.assertIn(ZI_RULE, limits.LIMIT_PROJECT_NOTE.within_words(include_rule=True))
        self.assertNotIn(ZI_RULE, limits.LIMIT_SEND_NOTE.within_words(include_rule=True))

    def test_all_consumer_modules_bind_to_shared_limits(self):
        self.assertEqual(memstore.TITLE_CHARS, limits.MEMORY_TITLE_CHARS)
        self.assertEqual(memstore.TEXT_CHARS, limits.MEMORY_TEXT_CHARS)
        self.assertEqual(memstore.DECISION_CHARS, limits.MEMORY_DECISION_CHARS)
        self.assertEqual(project_memory.TEXT, limits.MEMORY_TEXT_CHARS)
        self.assertEqual(project_memory.ANSWER_TEXT, limits.MEMORY_DECISION_CHARS)
        self.assertEqual(memory_review.RULE_CAPS, dict(limits.MEMORY_RULE_CAPS))
        self.assertEqual(memory_turn.RULE_CAPS, dict(limits.MEMORY_RULE_CAPS))
        self.assertEqual((memory_picks.MAX, memory_picks.CHARS), (limits.MEMORY_PICKS_MAX, limits.MEMORY_PICKS_CHARS))
        self.assertEqual(
            (butler_knowledge.SEARCH_LIMIT, butler_knowledge.SEARCH_MAX, butler_knowledge.SEARCH_TEXT),
            (limits.MEMORY_SEARCH_DEFAULT, limits.MEMORY_SEARCH_MAX, limits.MEMORY_SEARCH_TEXT_CHARS),
        )
        self.assertEqual(topics.TITLE_CHARS, limits.TOPIC_TITLE_CHARS)
        self.assertEqual(projects.NAME_CHARS, limits.PROJECT_NAME_CHARS)
        self.assertEqual(
            (schedules.TITLE_CHARS, schedules.PROMPT_CHARS, schedules.COUNT, schedules.HOURS_MAX),
            (limits.SCHEDULE_TITLE_CHARS, limits.SCHEDULE_PROMPT_CHARS, limits.SCHEDULE_COUNT, limits.SCHEDULE_HOURS_MAX),
        )
        self.assertEqual(criteria.MAX_ITEMS, limits.CRITERIA_MAX)
        self.assertEqual((butler_topics.REPOS_MAX, butler_topics.REPO_NAME_CHARS), (limits.REPOS_MAX, limits.REPO_NAME_CHARS))
        self.assertEqual(
            (butler_tools.LIMIT, butler_tools.MAX_LIMIT, butler_tools.TURNS, butler_tools.MAX_TURNS),
            (limits.TOPICS_LIST_DEFAULT, limits.TOPICS_LIST_MAX, limits.TOPIC_READ_DEFAULT, limits.TOPIC_READ_MAX),
        )
        self.assertEqual(
            (butler_search.LIMIT, butler_search.MAX_LIMIT, butler_search.MAX_CLUES),
            (limits.TOPICS_SEARCH_DEFAULT, limits.TOPICS_SEARCH_MAX, limits.TOPICS_SEARCH_CLUES_MAX),
        )
        self.assertEqual(
            (butler_projects.LISTED_PAUSED, butler_projects.LISTED_ENDED),
            (limits.PROJECT_LIST_PAUSED, limits.PROJECT_LIST_ENDED),
        )
        self.assertEqual(batch_switch.MOST, limits.BATCH_SWITCH_MAX)
        self.assertEqual((project_lead.TEXT, project_lead.NOTE_TEXT), (limits.PROJECT_GOAL_ZI, limits.PROJECT_NOTE_ZI))
        self.assertEqual(project_tools.ASK_MAX, limits.ASK_MAX)
        self.assertEqual(butler_tool_specs.ASK_MAX, limits.ASK_MAX)
        self.assertEqual(triage.GROUNDS_MAX, limits.GROUNDS_MAX)
        self.assertEqual(
            (project_checklist.MAX_ITEMS, project_checklist.MAX_TOTAL, project_checklist.SHORT, project_checklist.TITLE),
            (limits.CHECKLIST_OPEN_MAX, limits.CHECKLIST_TOTAL_MAX, limits.CHECKLIST_SHORT_TITLE_CHARS, limits.CHECKLIST_TITLE_CHARS),
        )
        self.assertEqual(
            (project_actions.MAX_OPEN, project_actions.TITLE, project_actions.NOTE, project_actions.BACKGROUND),
            (limits.ACTION_OPEN_MAX, limits.ACTION_TITLE_CHARS, limits.ACTION_NOTE_CHARS, limits.PROJECT_BACKGROUND_CHARS),
        )

    def test_tool_specs_match_runtime_limits(self):
        mem_search = _tool_by_name("memory_search")["input_schema"]["properties"]["limit"]
        self.assertEqual(mem_search["maximum"], limits.MEMORY_SEARCH_MAX)
        self.assertIn(f"默认 {limits.MEMORY_SEARCH_DEFAULT}", mem_search["description"])

        remember = _tool_by_name("project_remember")
        self.assertIn(f"最多 {limits.LEAD_RULE_MAX_COUNT} 条、共 {limits.LEAD_RULE_MAX_ZI} 字", remember["description"])
        self.assertIn(f"最多 {limits.MEMORY_TEXT_CHARS} 字", remember["input_schema"]["properties"]["text"]["description"])
        self.assertIn(ZI_RULE, remember["input_schema"]["properties"]["text"]["description"])

        goal = _tool_by_name("project_goal")
        self.assertIn(f"最多 {limits.PROJECT_GOAL_ZI} 字", goal["input_schema"]["properties"]["text"]["description"])
        self.assertIn(ZI_RULE, goal["input_schema"]["properties"]["text"]["description"])

        checklist = _tool_by_name("project_checklist")["input_schema"]["properties"]["items"]
        self.assertIn(f"未满足最多 {limits.CHECKLIST_OPEN_MAX} 条", checklist["description"])
        self.assertIn(f"共最多 {limits.CHECKLIST_TOTAL_MAX} 条", checklist["description"])

        ask = _tool_by_name("project_ask")
        self.assertEqual(ask["input_schema"]["properties"]["questions"]["maxItems"], limits.ASK_MAX)
        from covey.app.project import project_lead  # The schema holds it (maxItems); the lead's rules say it.
        self.assertIn(f"一次最多 {limits.ASK_MAX} 题", project_lead.lead_rules())

    def test_memstore_project_memory_and_memory_turn_all_count_by_zi(self):
        # Mixed CJK + ASCII text that is > 200 chars by len() but <= 200 by zi_count() must succeed everywhere.
        mixed = "规矩：" + "check_flag_value_" * 15  # 3 CJK + 255 ASCII = 131 zi, len=258
        self.assertGreater(len(mixed), limits.MEMORY_TEXT_CHARS)
        self.assertLessEqual(zi_count(mixed), limits.MEMORY_TEXT_CHARS)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            entry = memstore.add(state, kind="rule", scope="global", text=mixed, title="混合规矩")
            self.assertEqual(entry.text, mixed)
            self.assertEqual(project_memory.clean(mixed), mixed)
            # Pick rules uses zi_count consistently with lead_room.
            picked, left = memory_turn.pick_rules([entry], "project", caps=(10, 150))
            self.assertEqual([e.ref for e in picked], [entry.ref])
            self.assertEqual(left, [])


if __name__ == "__main__":
    unittest.main()
