"""The status machines of the records: question and job transitions, the job status groups, the form
records' statuses, and how a job record merges a late write. Pure data and functions (no I/O): the
record stores (core/store.py, core/jobs.py) enforce them."""
from __future__ import annotations

import logging

_log = logging.getLogger(__name__)

# Fields tightly bound to a job's execution/delivery status transition: reverted when an illegal
# status transition is rejected while unrelated business fields in the same write are preserved.
STATUS_BOUND_FIELDS = frozenset({
    'status', 'status_message', 'execution_status',
    'delivery_ok', 'question_delivery_ok', 'resumed_by',
    'interrupted_by', 'interrupted_at',
    'failure_code', 'failure_detail', 'failure_said', 'failure_error_id',
    'verified_reply_authorized', 'verified_reply_state', 'result_retry_policy',
    'timings', 'latency_ms',
    'final_text', 'auto_retry_state', 'cancel_requested_at', 'cancel_requested_by',
    'cancel_requested_by_id', 'cancel_why', 'cancel_reason', 'never_started', 'updated_at',
})


QUESTION_TRANSITIONS = {
    'pending': {'submitting', 'cancelled', 'superseded', 'set_aside'},
    'submitting': {'answered', 'uncertain', 'cancelled'},
    'answered': {'uncertain'},
    'uncertain': {'pending', 'answered', 'cancelled'},
    # 不处理 (T604 #15, app/questions/questions.py set_aside): off the 等你 lists, each question 不回答此题, nothing sent yet. Back to
    # pending on 撤销, until the topic's next turn takes it as its answer (take_set_aside), or cancelled with its binding.
    'set_aside': {'pending', 'answered', 'cancelled'},
    'cancelled': set(),
    'superseded': set(),
}
# Questions still waiting on the user or on their answer's delivery: answered, cancelled and
# superseded ones are settled (an answered one turns uncertain only when its delivery is checked again).
OPEN_QUESTIONS = frozenset({'pending', 'submitting', 'uncertain'})


# How a run ends.
TERMINAL = frozenset({'done', 'failed', 'cancelled', 'interrupted'})


JOB_TRANSITIONS = {
    'waiting_workspace': {'queued', 'cancelled', 'failed'},
    'queued': {'running', 'waiting_user', 'done', 'cancel_requested', 'cancelled', 'interrupted', 'failed'},
    'running': {'done', 'failed', 'waiting_user', 'cancel_requested', 'cancelled', 'interrupted'},
    'cancel_requested': {'cancelled', 'interrupted', 'failed', 'done'},
    'waiting_user': {'continued', 'running', 'cancelled', 'interrupted'},
    'continued': set(),
    **{state: set() for state in TERMINAL},
}
# Not finished: some later status can still follow.
NOT_ENDED = frozenset(state for state, following in JOB_TRANSITIONS.items() if following)
# Finished: no later status can follow (TERMINAL, and continued: answered, its follow-up is a new job).
ENDED = frozenset(state for state, following in JOB_TRANSITIONS.items() if not following)
# Queued or executing, in this process or a task runner.
RUNNING = frozenset({'queued', 'running', 'cancel_requested'})
# Not finished, nothing executing: waiting for a workspace or for the user's answer.
WAITING = NOT_ENDED - RUNNING

# The statuses a form record (app/form_cards.py) moves through, by its folder in the state directory; '' is no
# record yet. Only the tests check it (tests/support/form_transitions.py): no writer reads it yet.
FORM_TRANSITIONS = {
    # build_launch_card saves each new form ready, then publish_launch_cards publishes the topic's first
    # (publish_form); a rebuilt card's form stays ready on the card it replaced, or unpublished.
    'launch-forms': {
        '': {'ready'},
        'ready': {'publishing', 'replaced', 'unpublished', 'managing_workspaces', 'creating_worktree', 'done',
                  'closed'},
        'publishing': {'ready', 'delivery_failed'},
        'managing_workspaces': {'replaced', 'closed'},
        'creating_worktree': {'done', 'worktree_failed'},
        **{state: set() for state in ('replaced', 'unpublished', 'done', 'closed', 'delivery_failed',
                                      'worktree_failed')},
    },
    'switch-forms': {
        '': {'publishing'},
        'publishing': {'ready', 'delivery_failed'},
        'ready': {'cancelled', 'done'},
        **{state: set() for state in ('cancelled', 'done', 'delivery_failed')},
    },
    'rewind-forms': {
        '': {'publishing'},
        'publishing': {'ready', 'delivery_failed'},
        'ready': {'cancelled', 'done'},
        'done': {'undone'},
        **{state: set() for state in ('cancelled', 'undone', 'delivery_failed')},
    },
}
# Launch-form statuses besides FORM_TRANSITIONS' plain ones: a launch card that became the workspace
# manager (app/launch/workspace_manager.py), and one being turned into a worktree (app/launch/launch.py).
MANAGING = 'managing_workspaces'
WORKTREE_STATUS = 'creating_worktree'
# Launch forms the stale closer closes (core/stale.py, app/stale.py); one in WORKTREE_STATUS keeps
# its topic open.
OPEN_FORMS = frozenset({'ready', MANAGING})


# Retry states shared by automatic retries (auto_retry_state) and safety-fallback retries (policy_retry_state).
RETRY_PENDING_STATES = frozenset({'pending', 'submitting'})
RETRY_AHEAD_STATES = frozenset({'pending', 'submitting', 'queued'})


def retry_pending(job, include_queued: bool = False) -> bool:
    """Whether ``job`` has an automatic or safety-fallback retry pending (or already queued when ``include_queued``)."""
    if not isinstance(job, dict):
        return False
    states = RETRY_AHEAD_STATES if include_queued else RETRY_PENDING_STATES
    return job.get('auto_retry_state') in states or job.get('policy_retry_state') in states


def retry_queued(job) -> bool:
    """Whether ``job`` has already queued an automatic or safety-fallback retry."""
    if not isinstance(job, dict):
        return False
    return job.get('auto_retry_state') == 'queued' or job.get('policy_retry_state') == 'queued'


def merge_job_record(current, fields):
    """Terminal execution state cannot be reverted by a late heartbeat."""
    old, new = current.get('status'), fields.get('status', current.get('status'))
    failed_delivery = (
        old == 'failed'
        and (
            current.get('delivery_ok') is False
            or current.get('question_delivery_ok') is False
            or bool(current.get('checkpoint_question_error'))
            or bool(current.get('checkpoint_question_registration_pending'))
        )
    )
    recovery = (
        fields.get('status') == 'continued'
        and bool(fields.get('resumed_by'))
        and (old == 'waiting_user' or failed_delivery)
    )
    saved_reply = bool(current.get('final_text')) or (
        current.get('checkpoint_question_deferred') is True and current.get('final_text') == '')
    # A repair restores how the turn ended (its execution_status), never a queued or running status: an ended job going
    # back to running is what rule 4 forbids, and formal/CoveyFormal/JobStatus.lean proves it holds only with this check.
    delivery_repaired = (old in {'failed', 'interrupted'} and fields.get('delivery_ok') is True
        and saved_reply and fields.get('status') == current.get('execution_status', 'done')
        and fields.get('status') not in RUNNING)
    deferred_delivery_failed = (old in {'running', 'waiting_user'}
        and fields.get('status') == 'failed' and fields.get('question_delivery_ok') is False
        and current.get('checkpoint_question_deferred') is True and current.get('execution_status') == 'waiting_user')
    illegal = (
        old in JOB_TRANSITIONS
        and new != old
        and new not in JOB_TRANSITIONS[old]
        and not (recovery or delivery_repaired or deferred_delivery_failed)
        and not fields.get('policy_guard_finalized')
    )
    if illegal:
        key = current.get('key')
        if not key:
            key = fields.get('key') or ''
        reverted = sorted(k for k in fields if k in STATUS_BOUND_FIELDS)
        _log.warning("rejected illegal job transition key=%s %s->%s; reverted=%s", key, old, new, reverted)
        result = {**current, **{k: v for k, v in fields.items() if k not in STATUS_BOUND_FIELDS}}
    else:
        result = {**current, **fields}
        if delivery_repaired and new != 'interrupted':
            result.pop('interrupted_by', None)
            result.pop('interrupted_at', None)
    if current.get('policy_guard_finalized') or fields.get('policy_guard_finalized'):
        result.update(status='cancelled', execution_status='cancelled', native_resume_allowed=False,
                      verified_reply_authorized=False, verified_reply_state='revoked', auto_retry_state='cancelled')
        if current.get('policy_guard_finalized'):
            # Only app/turns/policy_retry.py unpromise, taking a retry's promise out (it names the reason), changes the
            # text and status line the guard wrote.
            words = () if fields.get('policy_retry_unpromised') else ('final_text', 'status_message')
            for key in ('policy_stop', 'result_retry_policy', *words):
                result[key] = current.get(key)
    result['schema_version'] = 1
    result['revision'] = int(current.get('revision', 0)) + 1
    return result
