"""Unified pure read model for topic waiting and blocking state (``waiting_on``).

Zero I/O and zero locks: consumes already-loaded job, question, and optional launch-form
records to compute a single authoritative classification across the scheduler, board and
owner ledger, stale closer, project views, schedules, and collaboration checks.
"""
from __future__ import annotations

import dataclasses
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping

from covey.core import triage
from covey.core.statuses import OPEN_FORMS, OPEN_QUESTIONS, RUNNING

# Waiting party precedence: owner > lead > uncertain > none.
NONE = "none"
OWNER = "owner"
LEAD = "lead"
UNCERTAIN = "uncertain"

# Specific wait kind.
KIND_NONE = "none"
KIND_QUESTION = "question"
KIND_START = "start"
KIND_PLAIN_WAIT = "plain_wait"
KIND_TRIAGE = "triage"
KIND_UNCERTAIN = "uncertain"
KIND_SUBMITTING = "submitting"
KIND_UNSHOWN = "unshown"

SET_ASIDE = "set_aside"


@dataclasses.dataclass(frozen=True)
class QuestionState:
    """Pure semantic classification of a single question record."""
    status: str
    party: str
    asks_owner: bool
    triage_held: bool
    unshown_for_owner: bool
    in_flight: bool
    uncertain: bool
    set_aside: bool
    orphaned_live: bool
    blocks_queue: bool


@dataclasses.dataclass(frozen=True)
class TopicWait:
    """Unified waiting and blocking state for one topic."""
    party: str
    kind: str
    waiting_owner: bool
    actionable_owner: bool
    blocks_queue: bool
    has_uncertain: bool
    has_in_flight: bool
    has_triage_held: bool
    has_unshown: bool
    only_set_aside: bool
    idle: bool
    question: Mapping[str, Any] | None = None
    job: Mapping[str, Any] | None = None
    launch_form: Mapping[str, Any] | None = None
    since: float = 0.0
    card: str = ""


def question_for_job(question: Mapping[str, Any], job: Mapping[str, Any]) -> bool:
    """Whether ``question`` belongs to ``job`` (preferring ``job_key``, else matching ``job_id``)."""
    key, number = job.get("key"), job.get("job_id")
    q_key = question.get("job_key")
    if key and q_key:
        return q_key == key
    return number is not None and question.get("job_id") == number


def classify_question(
    question: Mapping[str, Any],
    job: Mapping[str, Any] | None = None,
    job_checked: bool = False,
) -> QuestionState:
    """Classify one question record without I/O.

    When ``job_checked`` is True, a ``native_live_question`` whose owning job is missing or not in
    ``RUNNING`` is marked ``orphaned_live`` and does not block the queue.
    """
    raw_status = question.get("status", "pending")
    status = raw_status if isinstance(raw_status, str) else ""
    triage_state = triage.state(question)
    orphaned_live = False
    if question.get("native_live_question") is True:
        q_key = str(question.get("job_key") or "")
        if not q_key:
            orphaned_live = True
        elif job_checked:
            orphaned_live = (job or {}).get("status") not in RUNNING
    triage_held = not orphaned_live and status == "pending" and triage_state == triage.HELD
    asks_owner = (
        not orphaned_live
        and status == "pending"
        and not question.get("display_pending")
        and (not question.get("body_delivery_required") or question.get("body_delivery_confirmed") is True)
        and bool(question.get("question_message_id"))
        and bool(question.get("topic_id"))
    )
    unshown_for_owner = (
        not orphaned_live
        and status == "pending"
        and not asks_owner
        and bool(question.get("topic_id"))
        and triage_state not in (triage.HELD, triage.ANSWERED)
    )
    in_flight = status == "submitting"
    uncertain = status == "uncertain"
    is_set_aside = status == SET_ASIDE
    blocks_queue = (
        status in OPEN_QUESTIONS
        and question.get("blocking", True) is not False
        and not orphaned_live
    )
    if orphaned_live:
        party = NONE
    elif asks_owner:
        party = OWNER
    elif triage_held:
        party = LEAD
    elif uncertain or in_flight or (status == "pending" and triage_state != triage.ANSWERED):
        party = UNCERTAIN
    else:
        party = NONE
    return QuestionState(
        status=status,
        party=party,
        asks_owner=asks_owner,
        triage_held=triage_held,
        unshown_for_owner=unshown_for_owner,
        in_flight=in_flight,
        uncertain=uncertain,
        set_aside=is_set_aside,
        orphaned_live=orphaned_live,
        blocks_queue=blocks_queue,
    )


def job_set_aside(record: Mapping[str, Any], questions: Iterable[Mapping[str, Any]]) -> bool:
    """Whether ``record`` waits only on questions the owner set aside (none still asking the owner)."""
    if record.get("status") != "waiting_user":
        return False
    mine = [q for q in questions if question_for_job(q, record)]
    return (
        any(q.get("status") == SET_ASIDE for q in mine)
        and not any(classify_question(q, job=record, job_checked=True).asks_owner for q in mine)
    )


def _timestamp(record: Mapping[str, Any], *fields: str) -> float:
    for name in fields:
        value = record.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                continue
            try:
                dt = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
                return dt.timestamp()
            except ValueError:
                continue
    return 0.0


def _newest_question(items: list[Mapping[str, Any]], *fields: str) -> Mapping[str, Any]:
    return max(items, key=lambda row: _timestamp(row, *fields))


def _newest_job(items: list[Mapping[str, Any]]) -> Mapping[str, Any]:
    def key(row: Mapping[str, Any]) -> tuple[int, float]:
        raw = row.get("job_id")
        try:
            num = int(raw or 0)
        except (TypeError, ValueError):
            num = 0
        return num, _timestamp(row, "updated_at", "created_at")
    return max(items, key=key)


def waiting_on(
    jobs: Iterable[Mapping[str, Any]],
    questions: Iterable[Mapping[str, Any]],
    *,
    launch_form: Mapping[str, Any] | None = None,
    jobs_by_key: Mapping[str, Mapping[str, Any]] | Callable[[], Mapping[str, Mapping[str, Any]]] | None = None,
    top_level: bool = False,
    has_revisit: bool = False,
) -> TopicWait:
    """Compute a topic's unified waiting and blocking state from its job, question, and launch records.

    Explicitly distinguishes:
    - ``OWNER``: shown user question card (``question``), clickable launch card (``start``), or a
      ``waiting_user`` job with no question record yet (``plain_wait``);
    - ``LEAD``: pending question held for a project lead (``triage``);
    - ``UNCERTAIN``: unconfirmed answer delivery (``uncertain``), in-flight answer submission
      (``submitting``), or an owner question whose card has not yet been shown (``unshown``);
    - ``NONE``: idle, running without open questions, or waiting only on ``set_aside`` questions.
    """
    job_list = tuple(jobs or ())
    question_list = tuple(questions or ())
    resolved_lookup: Mapping[str, Mapping[str, Any]] | None = None
    lookup_loaded = False

    def resolve_job(q_key: str) -> tuple[Mapping[str, Any] | None, bool]:
        nonlocal resolved_lookup, lookup_loaded
        if jobs_by_key is not None:
            if not lookup_loaded:
                resolved_lookup = jobs_by_key() if callable(jobs_by_key) else jobs_by_key
                lookup_loaded = True
            return (resolved_lookup or {}).get(q_key), True
        if job_list:
            if not lookup_loaded:
                resolved_lookup = {str(r["key"]): r for r in job_list if r.get("key")}
                lookup_loaded = True
            return (resolved_lookup or {}).get(q_key), True
        return None, False

    owner_qs: list[Mapping[str, Any]] = []
    lead_qs: list[Mapping[str, Any]] = []
    uncertain_qs: list[Mapping[str, Any]] = []
    submitting_qs: list[Mapping[str, Any]] = []
    unshown_qs: list[Mapping[str, Any]] = []
    other_pending_qs: list[Mapping[str, Any]] = []
    any_blocking_q = False

    for q in question_list:
        if q.get("native_live_question") is True and q.get("job_key"):
            owner_job, checked = resolve_job(str(q["job_key"]))
        else:
            owner_job, checked = None, False
        qstate = classify_question(q, job=owner_job, job_checked=checked)
        if qstate.blocks_queue:
            any_blocking_q = True
        if qstate.orphaned_live:
            continue
        if qstate.asks_owner:
            owner_qs.append(q)
        elif qstate.triage_held:
            lead_qs.append(q)
        elif qstate.uncertain:
            uncertain_qs.append(q)
        elif qstate.in_flight:
            submitting_qs.append(q)
        elif qstate.unshown_for_owner:
            unshown_qs.append(q)
        elif qstate.party == UNCERTAIN:
            other_pending_qs.append(q)

    running = any(j.get("status") in RUNNING for j in job_list)
    waiting_user_jobs = [j for j in job_list if j.get("status") == "waiting_user"]
    plain_wait_jobs = [j for j in waiting_user_jobs if not any(question_for_job(q, j) for q in question_list)]
    set_aside_jobs = [j for j in waiting_user_jobs if job_set_aside(j, question_list)]
    start_jobs = [j for j in job_list if j.get("status") == "waiting_workspace"]
    valid_form = (
        launch_form
        if isinstance(launch_form, Mapping)
        and launch_form.get("status") in OPEN_FORMS
        and bool(launch_form.get("message_id"))
        else None
    )

    blocks_queue = False if top_level else (any_blocking_q or bool(plain_wait_jobs))

    party = NONE
    kind = KIND_NONE
    picked_q: Mapping[str, Any] | None = None
    picked_job: Mapping[str, Any] | None = None
    picked_form: Mapping[str, Any] | None = None
    since = 0.0
    card = ""

    if owner_qs:
        picked_q = _newest_question(owner_qs, "created_at")
        party, kind = OWNER, KIND_QUESTION
        since = _timestamp(picked_q, "created_at")
        mirror_id = picked_q.get("mirror_message_id")
        card = str(mirror_id if mirror_id else picked_q.get("question_message_id") or "")
        picked_job = next((j for j in job_list if question_for_job(picked_q, j)), None)
    elif start_jobs and valid_form is not None:
        picked_job = _newest_job(start_jobs)
        picked_form = valid_form
        party, kind = OWNER, KIND_START
        since = _timestamp(picked_job, "updated_at", "created_at")
        card = str(valid_form.get("message_id") or "")
    elif lead_qs:
        picked_q = _newest_question(lead_qs, "created_at")
        party, kind = LEAD, KIND_TRIAGE
        since = _timestamp(picked_q, "created_at")
        picked_job = next((j for j in job_list if question_for_job(picked_q, j)), None)
    elif uncertain_qs:
        picked_q = _newest_question(uncertain_qs, "updated_at", "created_at")
        party, kind = UNCERTAIN, KIND_UNCERTAIN
        since = _timestamp(picked_q, "updated_at", "created_at")
        picked_job = next((j for j in job_list if question_for_job(picked_q, j)), None)
    elif submitting_qs:
        picked_q = _newest_question(submitting_qs, "answered_at", "created_at")
        party, kind = UNCERTAIN, KIND_SUBMITTING
        since = _timestamp(picked_q, "answered_at", "created_at")
        picked_job = next((j for j in job_list if question_for_job(picked_q, j)), None)
    elif unshown_qs or other_pending_qs:
        picked_q = _newest_question(unshown_qs or other_pending_qs, "created_at")
        party, kind = UNCERTAIN, KIND_UNSHOWN
        since = _timestamp(picked_q, "created_at")
        picked_job = next((j for j in job_list if question_for_job(picked_q, j)), None)
    elif plain_wait_jobs:
        picked_job = _newest_job(plain_wait_jobs)
        party, kind = OWNER, KIND_PLAIN_WAIT
        since = _timestamp(picked_job, "updated_at", "created_at")
        card = str(picked_job.get("card_message_id") or "")

    only_set_aside = party == NONE and bool(set_aside_jobs)
    return TopicWait(
        party=party,
        kind=kind,
        waiting_owner=party == OWNER,
        actionable_owner=kind in (KIND_QUESTION, KIND_START),
        blocks_queue=blocks_queue,
        has_uncertain=bool(uncertain_qs),
        has_in_flight=bool(submitting_qs),
        has_triage_held=bool(lead_qs),
        has_unshown=bool(unshown_qs),
        only_set_aside=only_set_aside,
        idle=not running and party == NONE and not has_revisit,
        question=picked_q,
        job=picked_job,
        launch_form=picked_form,
        since=since,
        card=card,
    )
