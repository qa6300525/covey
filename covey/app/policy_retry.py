"""Settle pending safety retries recorded by an older Bridge or an adopted runner."""
from __future__ import annotations

from covey.cards.streaming import answer_element
from covey.core.jobs import context_for_record, select_job_records, update_job_record_if
from covey.core.butler import worded
from covey.core.model_policy import FALLBACK_MODELS, POLICY_RECOVERY, retry_recovery

CANCELLED = {
    "disabled": "安全停止后不再换模型重试。",
    "uncertain": "此前的重试是否已提交待核对，不会再次提交。",
}
# Where the task card shows its result (app/cards.py STREAM_CARD_ELEMENT_ID).
BODY_ELEMENT_ID = "answer"


def planned(record):
    """The (model, name) of ``record``'s scheduled retry, or None."""
    model = record.get("policy_retry_model")
    if not record.get("policy_retry_state") or not model:
        return None
    return model, next((name for found, name in FALLBACK_MODELS.values() if found == model), model)


def will_retry(found):
    """The stopped turn's status line goes on so while its retry is scheduled."""
    return f"将换 {found[1]} 重试。"


def unpromise(state_dir, record, reason):
    """``record``'s retry did not run (``reason``, CANCELLED): its status line, which status cards, 手上的事 and Pin
    read, no longer says one comes, nor the text a 重新投递 sends (POLICY_RECOVERY again, unless ``uncertain``: it may
    have been queued). Only while neither changed since (compare and set); the record, as it is now."""
    found = planned(record) or ("", "")
    status, text = str(record.get("status_message") or ""), str(record.get("final_text") or "")
    fields, promise = {}, will_retry(found)
    if status.endswith(promise):
        fields["status_message"] = status[:-len(promise)] + CANCELLED[reason]
    retry_text = worded(retry_recovery(record.get("policy_retry_category") or "", found[1]), record)
    if reason != "uncertain" and text.endswith(retry_text):
        fields["final_text"] = text[:-len(retry_text)] + worded(POLICY_RECOVERY, record)
    if not fields:
        return record
    # policy_retry_unpromised: a stop the policy guard finalized keeps its words otherwise (core/statuses.py).
    return update_job_record_if(state_dir, record["key"], lambda r: (r.get("status_message"), r.get("final_text")) == (
        record.get("status_message"), record.get("final_text")), policy_retry_unpromised=reason, **fields) or record


def show(app, ctx, record, text):
    """Say on the stopped task's card what became of its retry (its status line); best effort."""
    try:
        if not app.cards.set_record_activity(ctx, record, text):
            app.runtime.log(f"policy retry card update for job #{record.get('job_id')} not confirmed")
    except Exception as exc:  # noqa: BLE001 - the record already says it
        app.runtime.log(f"policy retry card update failed: {type(exc).__name__}")


def repaint_body(app, ctx, record):
    """The stopped task's card without the retry ``record``'s text no longer promises (``unpromise``): the recovery
    card the policy guard drew, redrawn from the record, or the task card's result, as its delivery painted it
    (``policy_retry_card``, app/turn_delivery.py TurnDelivery) with the promise taken out; best effort, through Cards."""
    found = planned(record) or ("", "")
    promise = worded(retry_recovery(record.get("policy_retry_category") or "", found[1]), record)
    try:
        if record.get("policy_guard_finalized"):
            target = context_for_record(app.harness.context, record, record.get("reply_to_message_id") or "")
            ok = app.controls.repaint_recovery_card(target, record)
        elif promise in str(record.get("policy_retry_card") or ""):
            body = record["policy_retry_card"].replace(promise, worded(POLICY_RECOVERY, record), 1)
            ok = app.cards.update_record_elements(ctx, record, [answer_element(BODY_ELEMENT_ID, body)])
        else:
            return
        if not ok:
            app.runtime.log(f"policy retry card body for job #{record.get('job_id')} not confirmed")
    except Exception as exc:  # noqa: BLE001 - the record already says it
        app.runtime.log(f"policy retry card body update failed: {type(exc).__name__}")


def settle(app, ctx, record, reason):
    """``record``'s retry did not run (``reason``, CANCELLED): the record and its card say so, the card's body and
    status line both (an uncertain one may have been queued: its body stays)."""
    current = unpromise(ctx.state_dir, record, reason)
    if app is None:
        return
    if reason != "uncertain" and current.get("policy_retry_unpromised"):
        repaint_body(app, ctx, current)
    show(app, ctx, current, CANCELLED[reason])


def tick(gateway, ctx):
    """Cancel old pending retries and reconcile interrupted submissions without sending a request."""
    from covey.core.jobs import jobs_dir
    from covey.core.store import directory_store
    narrow = (
        (lambda f: f.get("policy_retry_state") in ("submitting", "pending"))
        if directory_store(jobs_dir(ctx.state_dir)).carries("policy_retry_state")
        else None
    )
    retries = select_job_records(ctx.state_dir, lambda r: r.get("policy_retry_state") in ("submitting", "pending"),
                                 log=gateway.runtime.log, narrow=narrow)
    keys = {r["key"] for r in retries if r["policy_retry_state"] == "submitting"}
    submitted = {r["retry_of"] for r in select_job_records(ctx.state_dir, lambda r: r.get("retry_of") in keys,
                                                           log=gateway.runtime.log, readonly=True)} if keys else set()
    for record in retries:
        key, old = record["key"], record["policy_retry_state"]
        if old == "pending":
            state, reason = "cancelled", "disabled"
        else:
            queued = record.get("retried_by") or key in submitted
            state, reason = ("queued", "") if queued else ("uncertain", "uncertain")
        current = update_job_record_if(ctx.state_dir, key, lambda r: r.get("policy_retry_state") == old,
                                       policy_retry_state=state, policy_retry_note=reason)
        if current and reason:
            settle(gateway.apps.get(record.get("backend")), ctx, current, reason)
