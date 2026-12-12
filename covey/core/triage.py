"""问题分流的记录和开关 (docs/projects.md 专项的问题分流, COVEY_PROJECT_TRIAGE=1): what a question record says about being held for a
project's lead, and the switch. A member topic's choice question can be kept from the owner for ``DEADLINE`` seconds while the
lead answers it from the project's memory or hands it back; the record's ``triage`` field is the whole of it, and nothing else
about the question changes (its ``status`` stays ``pending``, so nothing that reads questions sees a new state).

``triage`` = {state, at, deadline, project, receipt, why, by, answering}. ``state`` moves only along TRIAGE_TRANSITIONS
(AGENTS.md rule 4): held → answered_by_lead | escalated, both final. Pure; the questions' own file is written by
app/project/triage.py, under the question lock.

Switch off, no record has the field and every function here says "not held". With 话题优先 on (COVEY_TOPIC_FIRST=1) the
switch is off unless COVEY_PROJECT_TRIAGE is set on (``enabled``)."""
from __future__ import annotations

from covey.core import projects
from covey.core.process_env import env_flag

ENV = "COVEY_PROJECT_TRIAGE"  # Default off (legacy test-only override).
DEADLINE = 60  # Seconds a question is held for the lead before it goes to the owner.
ANSWERING = 60  # Seconds an answer the lead is sending is left alone by the timeout.
HELD, ANSWERED, ESCALATED = "held", "answered_by_lead", "escalated"
TRIAGE_TRANSITIONS = {HELD: {ANSWERED, ESCALATED}, ANSWERED: set(), ESCALATED: set()}
STATES = frozenset(TRIAGE_TRANSITIONS)


def enabled() -> bool:
    """问题分流全员统一默认关闭（话题选择题直接发给用户）；仅保留历史测试显式覆盖。"""
    return projects.enabled() and env_flag(ENV, False)


def handed_value(environ=None) -> str:
    """透传给负责人 MCP 服务的 COVEY_PROJECT_TRIAGE 值；未设时统一传 "0"。"""
    from covey.core import env as cenv

    raw = cenv.get(ENV, None, environ)
    if raw is not None:
        return raw.strip()
    return "0"


def of(record) -> dict:
    """The record's ``triage`` field, {} when it has none (or an invalid one)."""
    found = record.get("triage") if isinstance(record, dict) else None
    return found if isinstance(found, dict) and found.get("state") in STATES else {}


def state(record) -> str:
    return of(record).get("state", "")


def held(record) -> bool:
    """Whether the question is kept from the owner for the lead: pending, and held."""
    return isinstance(record, dict) and record.get("status", "pending") == "pending" and state(record) == HELD


def expired(record, now) -> bool:
    """Whether a held question has waited past its deadline (and no answer of the lead's is on its way)."""
    found = of(record)
    if found.get("state") != HELD:
        return False
    if now - float(found.get("answering") or 0) < ANSWERING and found.get("answering"):
        return False
    return now >= float(found.get("deadline") or 0)


def moved(record, new, **fields) -> dict:
    """``record`` with its triage state ``new`` and ``fields`` added; ValueError for a move TRIAGE_TRANSITIONS does not have."""
    found = of(record)
    if new not in TRIAGE_TRANSITIONS.get(found.get("state", ""), ()):
        raise ValueError(f"无效的分流状态转换：{found.get('state')} → {new}")
    return {**record, "triage": {**found, **fields, "state": new}}
