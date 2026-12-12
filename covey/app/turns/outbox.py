"""Resume delivery of authorized saved replies only; never run a Harness."""
from __future__ import annotations

import time

from covey.app.channels.plain_presenter import is_external_channel
from covey.core.jobs import context_for_record, find_job_record, select_job_records, upsert_job_record
from covey.cards.relay_card import STOPPED
from covey.core.loops import every
from covey.core import recovery
from covey.core.recovery import classify, needs_question
from covey.core.store import directory_store, update_question
from covey.core.topics import read_topic


RETRY_NOTE = "检查并继续：新开一个任务，带上本轮的检查点和结果，先核查已完成的工作再继续，避免重复提交外部任务。"
REDELIVER_NOTE = "重新发送：只把保存好的回复再发一次，不重新做。"
REDELIVER_LABEL = recovery.REDELIVER_LABEL
AUDIT_REFUSED_NOTE = "飞书内容审核拒收了这条结果，打码后仍未通过；原文保存在本地任务记录，请在本话题继续说明需求"
PAUSED_REASON = "结果没送到话题"  # The 停住了 at the top level of a result the outbox gave up on (app/butler/butler_relay.py settle_missing).


def retry_label(record):
    """The recovery button for ``record``, "" for none (core/recovery.py)."""
    return classify(record).label


def record_attempt(state, key, failure, *, delivered=False, now=None):
    """One send of job ``key``'s saved result (``failure`` None when it went or is unclassified): the record's outbox
    state ``delivered``, ``pending`` (tried again later) or ``paused`` (given up: not retryable, or 12 tries); returned."""
    now = time.time() if now is None else now
    record = find_job_record(state, key) or {}
    attempts = int(record.get('outbox_attempts') or 0) + 1
    retryable = failure is not None and failure.retryable
    status = 'delivered' if delivered else ('pending' if retryable and attempts < 12 else 'paused')
    delay = max(min(300, 5 * 2 ** min(attempts - 1, 6)), failure.retry_after if failure else 0)
    upsert_job_record(state, key, outbox_state=status, outbox_attempts=attempts,
                      outbox_next_at=now + delay,
                      delivery_error='' if delivered else (failure.category if failure else 'delivery_unclassified'),
                      **({'timings': {'delivered': now}} if delivered else {}))
    return status


def due(record, now):
    """A saved result the outbox sends now: authorized (or a paused question), not delivered, its retry time reached."""
    paused = bool(record.get('paused_question_delivery'))
    if record.get('outbox_version') != 1 or (record.get('delivery_ok') is True and not needs_question(record)):
        return False
    return not ((not paused and (record.get('verified_reply_authorized') is not True
                                 or record.get('verified_reply_state') != 'authorized'))
                or record.get('outbox_state') in {'paused', 'delivered'}
                or record.get('outbox_next_at', 0) > now)


def settle_web_only(gateway, ctx, record, *, now=None) -> None:
    """Complete a pure-web authorized reply or paused question without entering Feishu redelivery retries."""
    state = ctx.state_dir
    key = record["key"]
    paused = bool(record.get("paused_question_delivery"))
    want_question = paused or needs_question(record)
    if want_question:
        for path, saved in directory_store(state / "questions").query(job_id=record.get("job_id")):
            if saved.get("topic_id") != record.get("topic_id") or saved.get("chat_id") != record.get("chat_id"):
                continue
            update_question(
                path,
                lambda current: {**current, "body_delivery_confirmed": True, "display_pending": False},
                expected={"pending"},
            )
    final_status = "waiting_user" if want_question else (record.get("execution_status") or "done")
    upsert_job_record(
        state,
        key,
        delivery_ok=True,
        status=final_status,
        **({"question_delivery_ok": True} if want_question else {}),
    )
    record_attempt(state, key, None, delivered=True, now=now)
    web_sync = getattr(gateway, "web_sync", None) if "web_sync" in getattr(gateway, "__dict__", {}) else None
    if web_sync is not None and record.get("topic_id"):
        try:
            web_sync.task_ended(record["topic_id"])
        except Exception as exc:  # noqa: BLE001 - best-effort sync wake
            gateway.runtime.log(f"web sync wake after pure-web settle failed: {type(exc).__name__}")


def tick(gateway, ctx, *, now=None):
    now = time.time() if now is None else now
    for record in select_job_records(ctx.state_dir, lambda record: due(record, now),
                                     log=gateway.runtime.log, active="outbox_pending"):
        paused = bool(record.get('paused_question_delivery'))
        if gateway.runtime.jobs.settling(record.get('message_id')):
            continue  # The first sender still owns this result.
        access = getattr(gateway.runtime, 'access', None)
        ext_channel = is_external_channel(record)
        if access is not None and not access.feishu_deliverable(record.get('chat_id', '')) and not ext_channel:
            settle_web_only(gateway, ctx, record, now=now)
            continue
        backend = record.get('backend')
        owner = gateway.apps.get(backend)
        if owner is None:
            continue  # A Harness no longer in the roster: its saved reply is left as it is, unread.
        try:
            target = context_for_record(owner.harness.context, record)
            topic = read_topic(target)
            if topic.get('chat_id') != record['chat_id'] or (topic.get('harness_id') and topic['harness_id'] != backend):
                raise ValueError('saved topic mismatch')
            if paused:
                owner.controls.redeliver_paused_question(target, record['chat_id'], record)
            else:
                owner.controls.redeliver_verified_result(target, record['chat_id'], record)
            current = find_job_record(ctx.state_dir, record['key'])
            if (not paused and current and current.get('delivery_ok') and current.get('card_id')
                    and current.get('execution_status') != 'waiting_user'):
                # Update existing status card; no new menu, topic or model run.
                owner.controls.repaint_recovery_card(target, current)
        except (OSError, ValueError, KeyError, TypeError):
            upsert_job_record(ctx.state_dir, record['key'], outbox_state='paused',
                              delivery_error='reconciliation_required')
            # Given up: a turn the butler handed on says 停住了 at the top level (app/butler/butler_relay.py settle_missing).
            owner.controls.settle_relay(owner.harness.context, record, STOPPED, PAUSED_REASON)


def relay_stale(gateway, ctx):
    """A 做完了 relay left waiting for others of its chat for over two merge windows goes now (app/butler/relay_send.py
    flush_stale: its task runner and window are gone). One step of the loop: nothing to read when none waits. Never
    raises: the next round tries again."""
    from covey.app.butler import relay_send
    from covey.app.channels.plain_presenter import resolve_plain_channel
    from covey.core import butler

    try:
        if not butler.available():
            return
        access = getattr(gateway.runtime, "access", None)
        feishu_on = access is None or access.channel_enabled("feishu")
        channels = getattr(gateway.runtime, "channels", None)
        has_plain = bool(channels and any(not c.capabilities.rich_cards for c in channels.list_channels()))
        if not feishu_on and not has_plain:
            return
        feishu_sender = relay_send.messenger_send(gateway.messenger, ctx.profile, gateway.voice) if feishu_on else None

        def choose(saved):
            route = resolve_plain_channel(gateway.runtime, saved, ctx)
            if route is not None:
                return relay_send.channel_send(gateway.runtime, route[0], route[1])
            return feishu_sender

        send = feishu_sender if feishu_sender is not None else (lambda *_a, **_k: False)
        relay_send.flush_stale(
            ctx.state_dir,
            send,
            profile=ctx.profile,
            log=gateway.runtime.log,
            resolve_send=choose,
        )
    except Exception as exc:  # noqa: BLE001 - the pending relays are kept; the next round tries again
        gateway.runtime.log(f"main relay stale not sent: {type(exc).__name__}")


def run(gateway, ctx, *also):
    """Every 5 s: resume saved deliveries, then each of ``also`` (same arguments), such as the
    automatic retries; one step's failure does not stop the others."""
    every(gateway.runtime, 5, tick, relay_stale, *also, args=(gateway, ctx), isolate="outbox")
