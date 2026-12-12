"""普通话题自动备用 in the Bridge: a failed turn's topic moved to the backup model its rule names and the turn gone on there
(core/worker_failover.py decides; the owner's rules in web settings, off by default).

- ``after_turn`` (app/turns/detached.py after_job, once the task runner has exited; never in a task runner, rule 8): with
  the pool on, an ordinary topic's turn that failed on a lasting limit of its route, or on a safety refusal with 遇到安全拒答
  自动交接 on, moves at once, no click.
- 用备用模型接着做 (cards/recovery.py BACKUP_KIND, ``WorkerFailover.backup_action``) moves it on a click, whether it would
  have moved by itself or not, the uncommitted changes it leaves named in the handoff.
- 切回原模型 (``restore``: the web page's bar, through its settings row, app/web/web_settings.py) puts the topic back on the
  binding it left.

A move (``go_on``) cancels the failed turn's pending automatic retry, rebinds the topic (app/binding.py switch_topic, which
writes the move on topic.json and in its switch, so the next run's handoff says why and what to check first,
app/launch/switch_handoff.py) and queues the turn again on the backup model as 检查并继续 does (TaskControls.requeue: its
``retry_of`` keeps it in the round). By itself a topic moves once a round at most, never onto a route that rests, and
never onto another Harness while a repository it writes has uncommitted changes: its card then says what to check
(``hold``) and the click moves it.
"""
from __future__ import annotations

from pathlib import Path

from covey.app import availability
from covey.app.binding import STALE_CARD, busy_reason, switch_topic
from covey.app.card_actions import action_value
from covey.app.card_lanes import after_ack
from covey.app.turns import auto_retry, policy_retry, quota_failure
from covey.app.turns.scheduler_failover import backup_usable
from covey.cards.recovery import result_note
from covey.core import butler_settings, failure, file_cache
from covey.core import worker_failover as pool_rules
from covey.core.jobs import find_job_record, topic_job_records, update_job_record_if, upsert_job_record
from covey.core.locks import topic_lock
from covey.core.state import read_object
from covey.core.topics import topic_file

CANCEL_REASON = "worker_failover"  # app/turns/auto_retry.py CANCELLED: the pending retry on the old route.
QUEUED = "原模型{why}，已切到备用模型 {name} 接着做"
MOVED = "已切到备用模型接着做"
HELD_GIST = "写仓有没提交的改动：先核对再换模型，点“用备用模型接着做”会把核对要求带进交接"
NO_OFFER = "备用池现在没有能接这一轮的模型（备用池关了、规则改了，或这一轮已经接着做了）；可以点“换个模型”自己选。"
FAILED = "没有换到备用模型：出了点问题，话题配置没变。可以点“换个模型”自己选。"
NOT_QUEUED = "已换到备用模型 {name}，但这一轮没能重新排上；在话题里发一句就会用备用模型接着做。"
NOT_MOVED = "本话题没在用备用模型，不用切回。"
TROUBLE = {"backup_harness_off": "备用模型的 Harness 现在没启用",
           "backup_resting": "备用模型的线路刚报过限流或故障，还在冷却",
           "backup_unavailable": "备用模型的 Harness 现在用不了（刚报过限流、额度用完或没登录）",
           "backup_quota_held": "备用模型所在网关的额度用完了"}


def trouble(topics, state_dir, record, target, now=None) -> str:
    """Why ``target`` cannot take the topic now (a key of TROUBLE, or the backend's refusal), '' when it can: its Harness is
    enabled, its route does not rest (core/worker_failover.py rest), another Harness is not known unusable now
    (app/availability.py), its gateway's quota is not held and its backend does not refuse such a turn before it starts."""
    app = topics.apps.get(target.harness)
    if app is None:
        return "backup_harness_off"
    if pool_rules.resting(state_dir, target.harness, target.model, now):
        return "backup_resting"
    if target.harness != record.get("backend") and not availability.usable(topics.runtime, state_dir, target.harness, now):
        return "backup_unavailable"
    ok, why = backup_usable(state_dir, app, pool_rules.triple(target), log=topics.runtime.log, tools=False)
    return "" if ok else why


def stamp(state_dir, record, state, note) -> dict | None:
    """``record``'s move as ``state`` (core/worker_failover.py SWITCHED, HELD, SKIPPED) with ``note``, once: None when an earlier
    call said already."""
    return update_job_record_if(state_dir, record["key"], lambda r: not r.get(pool_rules.STATE),
                                **{pool_rules.STATE: state, pool_rules.NOTE: note})


def hold(app, ctx, record, trees) -> None:
    """A move by itself onto another Harness while repositories the topic writes have uncommitted changes (``trees``): none,
    and the failed card's fold says what to check (its note under the buttons, which already offer 用备用模型接着做)."""
    words = pool_rules.tree_words(trees)
    current = stamp(ctx.state_dir, record, pool_rules.HELD, f"写仓待核实：{words}")
    if current is None:
        return
    other = auto_retry.other_harness(ctx.state_dir, current, getattr(app, "topics", None))
    label, follow = auto_retry.next_steps(current, other)
    backup = auto_retry.backup_name(ctx.state_dir, current)
    kind = auto_retry.kind_of(current) if auto_retry.pending(current) else ""
    lines = (f"没有自动换模型：写仓待核实（{words}），备用模型换了引擎，看不到原模型做到哪。先在这些目录跑 git status 核对；"
             "点“用备用模型接着做”会把这条核对要求写进交接。")
    element = result_note(lines + "\n" + auto_retry.result_note_text(label, follow, kind, backup), HELD_GIST)
    try:
        if not app.cards.update_record_elements(ctx, current, [element]):
            app.runtime.log(f"worker failover hold note for job #{record.get('job_id')} not confirmed")
    except Exception as exc:  # noqa: BLE001 - the record says it; the card is best effort
        app.runtime.log(f"worker failover hold note failed: {type(exc).__name__}")


def _tell_page(topics, state_dir, topic_id, sync=None) -> None:
    """The web page reads the topic's binding again (its bar says whether it is on a backup model): ``sync``, the Bridge's
    web sync (app/web/web_sync.py) when the caller has it; without it the page catches up on its next pass."""
    file_cache.drop(topic_file(state_dir, topic_id))
    if callable(getattr(sync, "task_ended", None)):
        try:
            sync.task_ended(topic_id)
        except Exception as exc:  # noqa: BLE001 - the page catches up on its next pass
            topics.runtime.log(f"worker failover web sync wake failed: {type(exc).__name__}")


def go_on(topics, state_dir, record, target, *, automatic, reason, trees=(), operator_id="", sync=None) -> tuple:
    """Move ``record``'s topic to ``target`` and queue its turn again there; (the new job's number, what it says) or (None,
    why not: the topic is gone, none the pool moves (core/worker_failover.py unfit), busy, has a newer turn or a retry that
    took this one, or the switch refused). ``automatic``: by itself (``after_turn``), else a click; ``reason``: the failure's
    code, which the handoff and the new card name; ``trees``: the uncommitted changes the handoff tells the new model to
    check; ``sync``: the web sync told of it (``_tell_page``).

    In this order, under the topic's lock: the switch first (a refused one leaves everything as it was, its pending automatic
    retry too), the round's move on record, the retry on the old route cancelled (its card's words are true now; one the
    outbox's tick claimed meanwhile is refused by the queued turn), then the turn queued on the backup model with a chain of
    retries of its own (TaskControls.requeue ``model_override``)."""
    state, chat, topic_id = Path(state_dir), str(record.get("chat_id") or ""), str(record.get("topic_id") or "")
    # As 换配置 reads it: a topic whose Harness was turned off since its turn failed moves too (``app`` None then).
    found = topics.switch_target(state, topic_id, chat)
    if found is None:
        return None, "这个话题现在找不到了，没有换模型。"
    app, ctx, topic = found
    why = pool_rules.unfit(record, topic)
    if why:
        return None, STALE_CARD if why == pool_rules.STALE else NO_OFFER
    name = pool_rules.route_words(target.harness, target.model)
    note = QUEUED.format(why=pool_rules.REASONS.get(reason, "受限"), name=name)
    with topic_lock(ctx):  # As 检查并继续: one retry at a time in the topic, nothing in between the switch and the queue.
        if topics.runtime.jobs.topic_jobs(topic_id, chat):
            return None, "本话题还有任务在排队或执行，等它做完再换模型。"
        if any(int(other.get("job_id") or 0) > int(record["job_id"])
               and str(other.get("merged_into_job_id")) != str(record["job_id"])
               for other in topic_job_records(state, topic_id, chat_id=chat)):
            return None, "本话题已经有了更新的一轮，没有换模型；需要时在最新的任务卡上操作。"
        record = find_job_record(state, record["key"]) or record  # As it is now: a retry may have taken it since.
        if record.get("retried_by") or record.get("auto_retry_state") == "submitting":
            return None, "这一轮已经接着做了，没有换模型；需要时在最新的任务卡上操作。"
        if policy_retry.pending(record):
            return None, "这一轮正在换旧模型重试，没有换备用模型；不想等就先点“不用重试”。"
        # The same Harness keeps the topic's work mode; another one's means nothing there.
        mode = str(topic.get("work_mode") or "") if target.harness == topic["harness_id"] else ""
        form = {"harness_id": topic["harness_id"], "binding_revision": topic.get("binding_revision", 1),
                "job_id": record["job_id"],
                "failover": {"reason": reason, "auto": automatic, "job_id": record["job_id"], "check": list(trees)}}
        try:
            switch_topic(topics, ctx, chat, form, target.harness, target.model, target.effort, mode)
        except ValueError as exc:
            return None, f"没有换模型：{exc}"
        upsert_job_record(state, record["key"], **{pool_rules.STATE: pool_rules.SWITCHED, pool_rules.NOTE: name})
        if auto_retry.pending(record):
            auto_retry.cancel(app, ctx, record, CANCEL_REASON)
        moved = topics.target(state, topic_id, chat)
        said = ""
        if moved is not None:
            new_app, new_ctx, _ = moved
            try:
                said = new_app.controls.requeue(new_ctx, chat, f"{record['message_id']}-backup", record,
                                                operator_id=operator_id, model_override=(target.model, target.effort),
                                                queued_note=note, moved_note=MOVED)
            except Exception as exc:  # noqa: BLE001 - the switch is done: the next message goes on on the backup model
                topics.runtime.log(f"worker failover requeue failed job=#{record['job_id']}: {type(exc).__name__}")
    _tell_page(topics, state, topic_id, sync)
    went = str((find_job_record(state, record["key"]) or {}).get("retried_by") or "")
    job = find_job_record(state, went) if went else None
    if not isinstance(job, dict):
        topics.runtime.log(f"worker failover switched topic={topic_id[:12]} job=#{record['job_id']} but queued nothing: "
                           f"{said or 'no route'}")
        return None, NOT_QUEUED.format(name=name)
    topics.runtime.log(f"worker failover topic={topic_id[:12]} job=#{record['job_id']} -> #{job.get('job_id')} "
                       f"{record.get('backend')}:{record.get('model')} -> {target.harness}:{target.model} "
                       f"({'auto' if automatic else 'click'}, {reason})")
    return job.get("job_id"), note


def after_turn(gateway, app, job, ctx, *, now=None) -> bool:
    """Move ``job``'s topic to its backup model when the 备用池 says so (module docstring): True when its turn went on there.
    Every reason it does not is logged, except that the pool is off, the turn did not fail on a limit or a refusal, or the
    topic is the butler's or a lead's. Never raises: the steps of app/turns/detached.py after_job after it still run."""
    runtime, topics = getattr(gateway, "runtime", None), getattr(gateway, "topics", None)
    if runtime is None or topics is None or getattr(runtime, "in_runner", False):
        return False
    try:
        return _after_turn(gateway, app, job, ctx, now)
    except Exception as exc:  # noqa: BLE001 - logged; the turn's failure card stays as it is
        runtime.log(f"worker failover after turn failed job=#{getattr(job, 'job_id', '?')}: {type(exc).__name__}: {exc}")
        return False


def _after_turn(gateway, app, job, ctx, now):
    runtime, topics, state = gateway.runtime, gateway.topics, Path(ctx.state_dir)
    pool = butler_settings.load(state).worker_failover
    record = find_job_record(state, job.message_id) if pool.enabled else None
    if not isinstance(record, dict) or record.get(pool_rules.STATE):
        return False
    code = failure.failure_code(record)
    refusal = code in pool_rules.REFUSALS
    target = pool_rules.offer(pool, record) if code in pool_rules.LIMITS or (refusal and pool.on_refusal) else None
    if target is None:
        return False
    if refusal and record.get("policy_retry_state") in ("pending", "submitting", "queued"):
        return False  # The built-in retry on an older model goes first (app/turns/policy_retry.py); its own refusal may move.
    topic = read_object(topic_file(state, record["topic_id"]))
    why = pool_rules.unfit(record, topic)
    if why == "not an ordinary topic":
        return False  # The butler's and a lead's backup is the 备用调度模型 (app/turns/scheduler_failover.py).
    why = why or ("moved already this round" if pool_rules.switched_in_round(state, record) else "")
    if why:
        stamp(state, record, pool_rules.SKIPPED, why)
        runtime.log(f"worker failover skipped job=#{record.get('job_id')}: {why}")
        return False
    if not refusal:
        snapshot = None
        if record.get("backend") == "claude" and quota_failure.own_login(ctx, "claude"):
            try:
                snapshot = quota_failure.snapshot(ctx, now)
            except Exception as exc:  # noqa: BLE001 - judged without it, as the butler's backup is
                runtime.log(f"worker failover snapshot lookup failed: {type(exc).__name__}")
        moves, why = pool_rules.decide(state, record, target, claude_snapshot=snapshot, now=now)
        if not moves:
            runtime.log(f"worker failover not yet job=#{record.get('job_id')}: {why}")
            return False
        reset_at = record.get("auto_retry_reset_at")
        if reset_at is None and isinstance(record.get("limit"), dict):
            reset_at = record["limit"].get("reset_at")
        pool_rules.rest(state, str(record.get("backend") or ""), str(record.get("model") or ""), code, reset_at, now)
    why = trouble(topics, state, record, target, now)
    if why:
        stamp(state, record, pool_rules.SKIPPED, TROUBLE.get(why, why))
        runtime.log(f"worker failover skipped job=#{record.get('job_id')}: {why}")
        return False
    trees = pool_rules.unsaved(topic)
    if trees and target.harness != record.get("backend"):
        hold(app, ctx, record, trees)
        runtime.log(f"worker failover held job=#{record.get('job_id')}: uncommitted changes in {len(trees)} repositories")
        return False
    went, said = go_on(topics, state, record, target, automatic=True, reason=code, trees=trees,
                       sync=getattr(gateway, "web_sync", None))
    if went is not None:
        return True
    runtime.log(f"worker failover did not go on job=#{record.get('job_id')}: {said}")
    moved = topics.target(state, record["topic_id"], str(record.get("chat_id") or ""))
    if moved is not None and pool_rules.status(moved[2]) is not None:
        # Switched by itself and nothing queued: the topic says so, as a click's answer would (``WorkerFailover.carry``).
        moved[0].messenger.reply(moved[1], record["chat_id"], said, moved[0].key("worker-backup", record["key"]),
                                 voice=moved[0].voice)
    return False


def restore(topics, state_dir, topic_id, chat, sync=None) -> str:
    """切回原模型: ``topic_id`` back on the binding its move to a backup model left (core/worker_failover.py status), from its
    next message on; what it says. ValueError when the topic is on no such move, busy, or that Harness is not enabled."""
    state = Path(state_dir)
    found = topics.target(state, topic_id, chat)
    if found is None:
        raise ValueError("这个话题现在找不到了，没有切回。")
    _, ctx, topic = found
    move = pool_rules.status(topic)
    if move is None:
        raise ValueError(NOT_MOVED)
    origin = move["from"]
    if origin["harness"] not in topics.apps:
        raise ValueError("原模型的 Harness 现在没启用，切不回去；可以在换配置里选别的模型。")
    reason = busy_reason(topics, ctx, chat, "切回原模型")  # switch_topic checks it again under the lock, as 确认更换.
    if reason:
        raise ValueError(reason)
    form = {"harness_id": topic["harness_id"], "binding_revision": topic.get("binding_revision", 1), "job_id": None}
    switch_topic(topics, ctx, chat, form, origin["harness"], origin["model"], origin["effort"], origin.get("work_mode", ""))
    _tell_page(topics, state, topic_id, sync)
    until = pool_rules.resting(state, origin["harness"], origin["model"])
    rests = f"；它可能还在冷却，预计 {failure.clock(until)} 恢复" if until else ""
    topics.runtime.log(f"worker failover restored topic={topic_id[:12]} -> {origin['harness']}:{origin['model']}")
    return f"已切回原模型 {pool_rules.route_words(origin['harness'], origin['model'])}，下一条消息起生效{rests}。"


class WorkerFailover:
    """用备用模型接着做 on a failed or refused task's card (app/card_actions.py ACTIONS, cards/recovery.py BACKUP_KIND)."""

    def __init__(self, harness, *, runtime, messenger, topics) -> None:
        self.harness, self.runtime, self.messenger, self.topics = harness, runtime, messenger, topics
        self.voice = harness.voice

    def backup_action(self, ctx, event) -> bool:
        raw = action_value(event)
        if not ctx.topic_id or raw.get("topic_id") != ctx.topic_id:
            return True
        chat = str(event.get("chat_id") or "")
        click = f"{raw.get('job_id')}-{event.get('event_id')}"  # A click's own reply, once (the record's job and the event).
        try:
            job_id = int(raw.get("job_id") or 0)
        except (TypeError, ValueError):
            return True
        record = self.harness.topic_record(ctx, chat, job_id)
        if not record:
            raise ValueError("当前话题找不到这一轮任务")
        operator = str(event.get("operator_id") or "")
        after_ack(lambda: self.carry(ctx, chat, record, operator, click))
        return True

    def carry(self, ctx, chat, record, operator, click) -> None:
        """The click's move (``go_on``); a reply in the topic only when nothing went on (the cards say the rest)."""
        try:
            target = pool_rules.offered(ctx.state_dir, record)
            why = "" if target is None else trouble(self.topics, ctx.state_dir, record, target)
            if target is None:
                said = NO_OFFER
            elif why:
                said = f"没有换到备用模型：{TROUBLE.get(why, why)}。可以稍后再点，或点“换个模型”自己选。"
            else:
                topic = read_object(topic_file(ctx.state_dir, record["topic_id"]))
                went, said = go_on(self.topics, ctx.state_dir, record, target, automatic=False,
                                   reason=failure.failure_code(record), trees=pool_rules.unsaved(topic),
                                   operator_id=operator)
                if went is not None:
                    return
        except Exception as exc:  # noqa: BLE001 - the click gets an answer, never silence
            self.runtime.log(f"worker failover click failed job=#{record.get('job_id')}: {type(exc).__name__}")
            said = FAILED
        self.messenger.reply(ctx, chat, said, self.voice.key("worker-backup", click), voice=self.voice)


def label_of(route: dict) -> str:
    """A binding of core/worker_failover.py FIELD ({harness, model, effort}) as cards and the page name it."""
    words = pool_rules.route_words(str(route.get("harness") or ""), str(route.get("model") or ""))
    return words + (f"（{route['effort']}）" if route.get("effort") else "")


def page_status(topic) -> dict | None:
    """The topic's ``worker_failover`` the web page's bar reads (data contract: docs/web.md 话题的 worker_failover): the move
    it is on (core/worker_failover.py status) with each side's ``label``; None when it is on none."""
    move = pool_rules.status(topic)
    if move is None:
        return None
    return {"from": {**move["from"], "label": label_of(move["from"])}, "to": {**move["to"], "label": label_of(move["to"])},
            "reason": str(move.get("reason") or ""), "reason_words": pool_rules.REASONS.get(str(move.get("reason") or ""), ""),
            "auto": bool(move.get("auto")), "at": move.get("at"), "job_id": move.get("job_id")}

