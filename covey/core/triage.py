"""问题分流的记录和开关 (docs/projects.md 专项的问题分流, COVEY_PROJECT_TRIAGE=1): what a question record says about being held for a
project's lead, and the switch. A member topic's choice question can be kept from the owner for ``DEADLINE`` seconds while the
lead answers it from the project's memory or hands it back; the record's ``triage`` field is the whole of it, and nothing else
about the question changes (its ``status`` stays ``pending``, so nothing that reads questions sees a new state).

``triage`` = {state, at, deadline, project, receipt, why, by, answering}. ``state`` moves only along TRIAGE_TRANSITIONS
(AGENTS.md rule 4): held → answered_by_lead | escalated, both final. Pure; the questions' own file is written by
app/triage.py, under the question lock.

Switch off, no record has the field and every function here says "not held"."""
from __future__ import annotations

from collections.abc import Mapping

from covey.core import env as cenv, projects

ENV = "COVEY_PROJECT_TRIAGE"  # ``1`` (and COVEY_PROJECTS=1): on; anything else, unset too: off.
DEADLINE = 180  # Seconds a question is held for the lead before it goes to the owner.
ANSWERING = 90  # Seconds an answer the lead is sending is left alone by the timeout.
HELD, ANSWERED, ESCALATED, BOUNCED = "held", "answered_by_lead", "escalated", "bounced"
MODE_EVIDENCE, MODE_REVERSIBLE = "evidence", "reversible"
MODES = frozenset({MODE_EVIDENCE, MODE_REVERSIBLE})
BOUNCE_MAX = 2  # Hard upper limit on consecutive bounces per member topic before escalation is required.
# What the topic's model reads before a lead's answer (app/answers.py answer_message): the answer is headed 用户补充回答 as
# his own are, and the topic thanked him for a confirmation he never gave; the owner's card and the web page keep the
# 补充说明 (app/triage.py NOTE) and nothing of this.
LEAD_ANSWERED = ("这道题是专项负责人按专项记忆替用户答的，用户没有亲自点：这一轮由负责人推进，"
                 "收尾写明是负责人定的（如“负责人按专项规矩选了 B”），不对用户写“按你刚才的确认”。")
LEAD_REVERSIBLE_ANSWERED = ("这道题是专项负责人按低风险可逆原则代拍板的，用户没有亲自点：这一轮由负责人推进，"
                            "收尾写明是负责人按可逆原则定的、如需改回怎么处理，不对用户写“按你刚才的确认”。")
TRIAGE_TRANSITIONS = {HELD: {ANSWERED, ESCALATED, BOUNCED}, ANSWERED: set(), ESCALATED: set(), BOUNCED: set()}
STATES = frozenset(TRIAGE_TRANSITIONS)


def enabled() -> bool:
    """Whether COVEY_PROJECTS=1 and COVEY_PROJECT_TRIAGE=1 (read on every call)."""
    return projects.enabled() and str(cenv.get(ENV, "")).strip() == "1"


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


def is_lead_bounce(record) -> bool:
    """Whether ``record`` was (or is being) bounced back to its member topic by a project lead (project_bounce).
    Prioritizes actual submitted ``answer_event`` over stale triage intent so an owner answer after a failed
    bounce escalation is never misclassified as a lead bounce."""
    if not isinstance(record, Mapping) or record.get("steward"):
        return False
    ev = str(record.get("answer_event") or "").strip()
    if ev:
        if ev.startswith("lead-bounce-"):
            return True
        if state(record) != BOUNCED:
            return False
    if state(record) == BOUNCED:
        return True
    tri = of(record)
    if tri.get("action") == "bounce" and (tri.get("state") == HELD or tri.get("delivery_outcome") == "unconfirmed"):
        return True
    return False
