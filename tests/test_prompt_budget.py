"""Byte ceilings of what every turn of a role carries and of the tool descriptions its Harness loads: the rules of the
butler, a project's lead and a topic, their checkpoint contracts, the Bridge's and the browser's tool descriptions, the
background model's prompts, and the one-off lines the code tells a turn (问题卡退回, the format reminder).

Each ceiling is the size it was when it was set with about 5% of room. A change that needs more raises the ceiling in the
same commit and says why there; one that trims lowers it, so the room does not fill up again unseen. Sizes are UTF-8
bytes (Antigravity counts its tool budget in bytes: backends/agy/home.py ``tool_size``); the web page's 工作空间 shows
the rules in characters (app/memory/rule_layers.py)."""
from __future__ import annotations

import os
import unittest
from unittest import mock

from covey.app.butler import track_judge
from covey.app.memory import memory_learn, memory_weekly
from covey.app.project.project_lead import lead_rules
from covey.app.prompts import RULES_GUIDE, RULES_GUIDE_HEAD, RULES_SEARCH_LEAD, butler_rules, constraints
from covey.app.turns import reply_polish
from covey.app.turns.home_turn import DEVICE_RULE, LEAD_DEVICE_RULE, RULES as HOME_RULES
from covey.backends.agy.home import EAGER_BYTES, tool_size
from covey.core import browser_mcp, device_tools, question_gate
from covey.core.butler_tool_specs import listed
from covey.core.checkpoint import BUTLER_CHECKPOINT_RULE, LEAD_RULE, checkpoint_rules
from covey.core.reply_check import ReplyShape, format_reminder

# The butler's and a lead's MCP servers as a fully set up machine lists them (tests/test_agy.py measures the same).
BUTLER_ENV = {"COVEY_BUTLER_RULES": "1", "COVEY_PROJECTS": "1", "COVEY_KNOWLEDGE": "1", "COVEY_HISTORY_CMD": "/absolute/history",
              "COVEY_PROJECT_TIDY": "suggest", "COVEY_SCHEDULES": "1", "COVEY_TOPIC_FIRST": "1"}
LEAD_ENV = {"COVEY_PROJECT_LEAD": "p1", "COVEY_PROJECT_TRIAGE": "1", "COVEY_COLLAB": "1", "COVEY_PROJECT_AUTOWAKE": "1"}

CEILINGS = {
    # Rules every turn of the role carries.
    "constraints.topic": 4400,
    "constraints.butler": 2400,
    "constraints.lead": 2300,
    "rules.butler": 9000,
    "rules.lead": 9400,
    "checkpoint.topic": 6700,
    "checkpoint.slim": 4600,
    # Tool descriptions a turn's Harness loads (Antigravity's up-front room is EAGER_BYTES).
    "tools.butler": 14100,
    "tools.lead": 14000,
    # 3100 until the click, type and press tools said the Bridge itself asks on the page before a change, and the ask tool
    # that such a request is waited on, not asked again on a card (a second ask for the same click).
    "tools.browser": 3300,
    "tools.devices": 1230,
    # What each role's turn really loads at once: a topic the browser's, the butler the Bridge's, a lead the Bridge's and the
    # read-only device tools' (core/tool_limits_map.py DEVICE_TOOLS). Antigravity moves what does not fit EAGER_BYTES to
    # load on demand without a word (backends/agy/home.py eager_names), so a lead's is held to it exactly, no room added.
    "tools.lead+devices": EAGER_BYTES,
    # The fixed parts of each role's rules together, as one turn has them (constraints, its own rules, its checkpoint
    # contract, the memory's guide and the home block's command lines): parts that grow one by one add up here.
    "role.topic": 11900,
    "role.butler": 12900,
    "role.lead": 12500,
    # The background model's prompts.
    "assist.memory_learn": 2000,
    "assist.memory_repeat": 2000,
    "assist.memory_check": 2100,
    # 2800 until the polish stopped holding every reply to fixed lengths and bracket quotas (its tier and the places a
    # reply runs long go in the request instead: app/turns/reply_polish.py build_polish_payload).
    "assist.reply_polish": 1700,
    "assist.track_judge": 800,
    # Lines the code tells a turn once, when it applies.
    "once.question_bounce": 900,
    "once.format_reminder": 400,
}


def tools_bytes(tools) -> int:
    return sum(tool_size({"description": tool["description"], "inputSchema": tool.get("input_schema", tool.get("inputSchema"))})
               for tool in tools)


def measured() -> dict:
    """The size of each CEILINGS entry now, in a clean environment (no COVEY_ variable of the machine running the test)."""
    clean = {name: value for name, value in os.environ.items() if not name.startswith(("COVEY_", "LARK_BRIDGE_"))}
    size = lambda text: len(text.encode("utf-8"))  # noqa: E731
    with mock.patch.dict(os.environ, clean, clear=True):
        worst = question_gate.Bounce((question_gate.PLAN, question_gate.COST), ("一个写得很长的推荐选项标签",) * 4)
        lead_tools = tools_bytes((*listed(LEAD_ENV), *device_tools.TOOLS))
        topic = (constraints("Claude Code"), checkpoint_rules(topic_first=True), RULES_GUIDE, HOME_RULES, DEVICE_RULE)
        butler = (constraints("Claude Code", butler=True), butler_rules(), BUTLER_CHECKPOINT_RULE, RULES_GUIDE)
        lead = (constraints("Claude Code", lead=True), lead_rules(None, noted=True), LEAD_RULE, RULES_GUIDE_HEAD,
                RULES_SEARCH_LEAD, LEAD_DEVICE_RULE)
        return {
            "constraints.topic": size(constraints("Claude Code")),
            "constraints.butler": size(constraints("Claude Code", butler=True)),
            "constraints.lead": size(constraints("Claude Code", lead=True)),
            "rules.butler": size(butler_rules()),
            "rules.lead": size(lead_rules(None, noted=True)),
            "checkpoint.topic": size(checkpoint_rules(topic_first=True)),
            "checkpoint.slim": size(checkpoint_rules(steps=False, delivery=False, images=False)),
            "tools.butler": tools_bytes(listed(BUTLER_ENV)),
            "tools.lead": tools_bytes(listed(LEAD_ENV)),
            "tools.browser": tools_bytes(browser_mcp.TOOLS),
            "tools.devices": tools_bytes(device_tools.TOOLS),
            "tools.lead+devices": lead_tools,
            "role.topic": sum(size(part) for part in topic),
            "role.butler": sum(size(part) for part in butler),
            "role.lead": sum(size(part) for part in lead),
            "assist.memory_learn": size(memory_learn.SYSTEM),
            "assist.memory_repeat": size(memory_weekly.REPEAT_SYSTEM),
            "assist.memory_check": size(memory_weekly.CHECK_SYSTEM),
            "assist.reply_polish": size(reply_polish.POLISH_SYSTEM),
            "assist.track_judge": size(track_judge.SYSTEM),
            "once.question_bounce": max(size(worst.prompt(to)) for to in (question_gate.CHECKPOINT, question_gate.LEAD, question_gate.NATIVE)),
            "once.format_reminder": size(format_reminder(ReplyShape(6000, 6))),
        }


class PromptBudgetTest(unittest.TestCase):
    def test_each_role_and_each_tool_list_stays_under_its_ceiling(self):
        sizes = measured()
        self.assertEqual(set(sizes), set(CEILINGS))
        for name, size in sizes.items():
            with self.subTest(name):
                self.assertLessEqual(size, CEILINGS[name],
                                     f"{name} grew to {size} bytes (ceiling {CEILINGS[name]}): trim it, or raise the ceiling in "
                                     "the same commit and say why")

    def test_the_ceilings_leave_no_more_than_a_tenth_unused(self):
        """A ceiling far above its size lets the text grow again unseen: lower it when a change trims."""
        sizes = measured()
        for name, ceiling in CEILINGS.items():
            with self.subTest(name):
                self.assertGreaterEqual(sizes[name], ceiling * 0.9 if not name.startswith("once.") else 0,
                                        f"{name} is {sizes[name]} bytes, its ceiling {ceiling}: lower the ceiling")

    def test_the_tools_of_a_role_fit_antigravitys_up_front_room_with_the_ceilings(self):
        """By what each role's turn loads together, not tool list by tool list: a lead's Bridge tools were under their
        ceiling while with the device tools it mounts too they stood 42 bytes from EAGER_BYTES, and a ceiling of the two
        apart (14,000 + 1,230) would have let them pass it."""
        for role in ("tools.browser", "tools.butler", "tools.lead+devices"):
            with self.subTest(role):
                self.assertLessEqual(CEILINGS[role], EAGER_BYTES)
        sizes = measured()
        self.assertLessEqual(sizes["tools.lead"] + sizes["tools.devices"], EAGER_BYTES)


if __name__ == "__main__":
    unittest.main()
