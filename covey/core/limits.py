"""Shared business and tool limits: single source of truth for lengths, counts, and sizing rules.

Both tool schemas (core/butler_tool_specs.py) and runtime validators (core/memstore.py,
app/butler/butler_topics.py, app/project/project_lead.py, app/project/project_tools.py, ...)
read from here so prompts and checks stay aligned on both numbers and counting units.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from covey.core.text import ZI_RULE, cut, zi_count

UNIT_ZI = "zi"
UNIT_CHAR = "char"
UNIT_ITEM = "item"

ACTION_REFUSE = "refuse"
ACTION_CUT = "cut"

# -------------------------------------------------------------------------------------- counting helpers


def count_text(text, unit: str = UNIT_ZI) -> int:
    """Measure ``text`` in the limit's unit: ``zi`` (ZI_RULE) or ``char`` (Unicode code points)."""
    value = str(text or "")
    if unit == UNIT_ZI:
        return zi_count(value)
    if unit == UNIT_CHAR:
        return len(value)
    raise ValueError(f"unsupported text counting unit: {unit!r}")


def cut_zi(text, limit: int) -> str:
    """Keep single-line normalized ``text`` whole when within ``limit`` zi; otherwise truncate within ``limit`` zi."""
    normalized = " ".join(str(text or "").split())
    if limit <= 0:
        return ""
    if zi_count(normalized) <= limit:
        return normalized
    lo, hi = 0, len(normalized)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if zi_count(normalized[:mid]) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return normalized[:lo].rstrip()


def overlong_message(name: str, text: str, limit: int, max_rows: int = 5) -> str:
    """Explain why ``text`` exceeds ``limit`` zi, showing how much to trim and the longest lines."""
    rows = sorted(
        ((zi_count(line), at, line) for at, line in enumerate(text.split("\n"), 1) if line.strip()),
        key=lambda row: (-row[0], row[1]),
    )[:max_rows]
    longest = "；".join(f"第 {at} 行 {size} 字「{cut(line.strip(), 12)}」" for size, at, line in rows)
    size = zi_count(text)
    return (
        f"{name} 最多 {limit} 字（这次 {size} 字，至少要删 {size - limit} 字；{ZI_RULE}，换行不算）。"
        f"最长的几行：{longest}。删掉或缩短这几行，其余照抄再调一次，不用整段重写；Bridge 不替你截断。"
    )


@dataclass(frozen=True)
class Limit:
    """One bounded business or tool parameter constraint."""

    name: str
    max_value: int
    unit: str = UNIT_ZI
    on_exceed: str = ACTION_REFUSE

    def measure(self, value) -> int:
        if self.unit == UNIT_ITEM:
            return len(value)
        return count_text(value, self.unit)

    def exceeds(self, value) -> bool:
        return self.measure(value) > self.max_value

    def within_words(self, include_rule: bool = False) -> str:
        """Short Chinese phrase for tool schemas and prompts."""
        if self.unit == UNIT_ITEM:
            return f"最多 {self.max_value} 条"
        base = f"最多 {self.max_value} 字"
        if include_rule and self.unit == UNIT_ZI:
            return f"{base}（{ZI_RULE}）"
        return base


# -------------------------------------------------------------------------------------- memory & rules

MEMORY_TITLE_CHARS = 40
MEMORY_TEXT_CHARS = 200
MEMORY_DECISION_CHARS = 600
MEMORY_WHY_CHARS = 200
# 字 of one rule the background model words from what the owner said (记忆自己长's turn by turn and weekly, 首次导入): one
# figure for all three, so the same request is not written at 80 in one place and 30 in another.
LEARNED_RULE_ZI = 80
MEMORY_RULE_CAPS = MappingProxyType({
    "global": (15, 1200),
    "project": (10, 1000),
    "topic": (5, 400),
})
LEAD_RULE_MAX_COUNT, LEAD_RULE_MAX_ZI = MEMORY_RULE_CAPS["project"]
MEMORY_PICKS_MAX = 5
MEMORY_PICKS_CHARS = 800
MEMORY_SEARCH_DEFAULT = 8
MEMORY_SEARCH_MAX = 20
MEMORY_SEARCH_TEXT_CHARS = 120

# -------------------------------------------------------------------------------------- titles

TOPIC_TITLE_CHARS = 40
TOPIC_DISPATCH_TITLE_CHARS = 20
PROJECT_NAME_CHARS = 60
SCHEDULE_TITLE_CHARS = 20
SCHEDULE_PROMPT_CHARS = 2000
SCHEDULE_COUNT = 30
SCHEDULE_HOURS_MAX = 12

# -------------------------------------------------------------------------------------- notes, briefs, asks & tools

PROJECT_NOTE_ZI = 600
PROJECT_GOAL_ZI = 200
PROJECT_BACKGROUND_CHARS = 300
PROJECT_DECISIONS_IN_PACK = 10
PROJECT_NOTES_KEPT = 100
PROJECT_DECISIONS_KEPT = 50
PROJECT_LINE_CHARS = 260
PROJECT_RECEIPT_CHARS = 1200
PROJECT_INBOX_ROWS = 20

SEND_NOTE_CHARS = 100
TOPIC_WHY_CHARS = 200
STOP_WHY_CHARS = 120
OVERLONG_ROWS = 5

ASK_MAX = 4
CRITERIA_MAX = 4
REPOS_MAX = 10
REPO_NAME_CHARS = 64

CHECKLIST_OPEN_MAX = 20
CHECKLIST_TOTAL_MAX = 300
CHECKLIST_TEXT_CHARS = 200
CHECKLIST_HOW_CHARS = 120
CHECKLIST_NEEDS_MAX = 6
CHECKLIST_CLOSED_KEPT = 100
CHECKLIST_TITLE_CHARS = 24
CHECKLIST_SHORT_TITLE_CHARS = 14
CHECKLIST_TOPICS_MAX = 6

ACTION_OPEN_MAX = 10
ACTION_TITLE_CHARS = 30
ACTION_NOTE_CHARS = 80
ACTION_TOPICS_MAX = 30

GROUNDS_MAX = 6
BATCH_SWITCH_MAX = 20

TOPICS_LIST_DEFAULT = 20
TOPICS_LIST_MAX = 60
TOPICS_SEARCH_CLUES_MAX = 5
TOPICS_SEARCH_DEFAULT = 10
TOPICS_SEARCH_MAX = 30
TOPIC_READ_DEFAULT = 2
TOPIC_READ_MAX = 5

PROJECT_LIST_PAUSED = 30
PROJECT_LIST_ENDED = 3

# Named Limit objects for structured validation and schema generation.
LIMIT_MEMORY_TITLE = Limit("title", MEMORY_TITLE_CHARS, UNIT_ZI, ACTION_REFUSE)
LIMIT_MEMORY_TEXT = Limit("text", MEMORY_TEXT_CHARS, UNIT_ZI, ACTION_REFUSE)
LIMIT_MEMORY_DECISION = Limit("text", MEMORY_DECISION_CHARS, UNIT_ZI, ACTION_REFUSE)
LIMIT_MEMORY_WHY = Limit("why", MEMORY_WHY_CHARS, UNIT_ZI, ACTION_REFUSE)
LIMIT_PROJECT_NOTE = Limit("text", PROJECT_NOTE_ZI, UNIT_ZI, ACTION_REFUSE)
LIMIT_PROJECT_GOAL = Limit("text", PROJECT_GOAL_ZI, UNIT_ZI, ACTION_REFUSE)
LIMIT_PROJECT_BACKGROUND = Limit("background", PROJECT_BACKGROUND_CHARS, UNIT_CHAR, ACTION_CUT)
LIMIT_SEND_NOTE = Limit("note", SEND_NOTE_CHARS, UNIT_CHAR, ACTION_CUT)
LIMIT_TOPIC_TITLE = Limit("title", TOPIC_TITLE_CHARS, UNIT_CHAR, ACTION_REFUSE)
LIMIT_TOPIC_DISPATCH_TITLE = Limit("title", TOPIC_DISPATCH_TITLE_CHARS, UNIT_CHAR, ACTION_CUT)
LIMIT_STOP_WHY = Limit("why", STOP_WHY_CHARS, UNIT_CHAR, ACTION_CUT)
LIMIT_ASK_COUNT = Limit("questions", ASK_MAX, UNIT_ITEM, ACTION_REFUSE)
LIMIT_CHECKLIST_OPEN = Limit("items", CHECKLIST_OPEN_MAX, UNIT_ITEM, ACTION_REFUSE)
LIMIT_CHECKLIST_TOTAL = Limit("items", CHECKLIST_TOTAL_MAX, UNIT_ITEM, ACTION_REFUSE)
