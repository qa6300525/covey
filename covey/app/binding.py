"""A topic's binding (Harness, model, budget, work mode and place) and what may change it.

switch_topic rebinds a topic under topic_lock, then LOCK: 🔁 换配置 (app/launch/harness_switch.py) and 代答's
model setting (app/proxy/proxy.py) call it. busy_reason says why a topic cannot change now (also for ↩️ 回退),
retire_open_questions voids the questions and waits of the old binding, and stale_job_card and
current_binding_card tell a card of an earlier binding, which may be viewed but never start a job.
"""
from __future__ import annotations

import time
from pathlib import Path

from covey.app import butler_harness
from covey.app.harnesses import title_of
from covey.app.launch.launch_submit import launch_in_progress
from covey.cards.switch_form import UNCHANGED
from covey.cards.recovery import BACKUP_KIND
from covey.cards.topic_actions import SWITCH_OPEN
from covey.core import projects, worker_failover
from covey.core.checkpoint import release_user_wait
from covey.core.jobs import find_job_record, housekeep_job_record, upsert_job_record
from covey.core.statuses import RUNNING
from covey.core.state import read_json, write_json
from covey.core.session_state import capture_session_state, compare_and_set_session
from covey.core.store import directory_store, transition_question
from covey.core.locks import LOCK, resource_lock, topic_lock
from covey.core.topics import load_topic, read_topic
from covey.core.workspaces import touch_workspace, worktree_root

BUSY = frozenset(RUNNING | {"waiting_workspace"})
PENDING_SWITCH = "pending_switch"
PENDING_SWITCH_TTL = 1800  # Seconds a deferred/forced switch intent stands before auto-expiring.
PENDING_MOVED = "换配置的安排刚刚变过，按最新的那次再换"  # A switch_topic of a pending switch that a newer one replaced.
# Card actions that start a job; refused on cards from before the latest switch.
JOB_STARTING = frozenset({"bridge_job_retry", "bridge_steer_requeue", SWITCH_OPEN, BACKUP_KIND})
STALE_CARD = "话题已换过配置，这张卡属于更换前的任务；请在最新的任务卡上操作，或直接在话题里发消息。"


def latest_switch_revision(topic):
    switches = topic.get("switches") or []
    return int(switches[-1].get("revision") or 0) if switches else 0


def stale_job_card(topic, record):
    """A job from before the latest switch may be viewed, never continued or forked."""
    latest = latest_switch_revision(topic)
    return bool(latest) and int(record.get("binding_revision") or 0) < latest


def current_binding_card(state_dir, topic, raw, chat):
    """Whether a 换配置 button belongs to the topic's current binding.

    Finished task cards drawn before the job context carried its revision say revision 1;
    the job record still names the binding the task ran under."""
    binding = (topic.get("harness_id"), topic.get("binding_revision", 1))
    if (raw.get("harness_id"), raw.get("binding_revision")) == binding:
        return True
    try:
        job_id = int(raw.get("job_id"))
    except (TypeError, ValueError):
        return False
    record = next((r for _, r in directory_store(state_dir / "jobs").query(
        topic_id=topic.get("topic_id"), chat_id=chat, job_id=job_id)), None)
    return record is not None and (record.get("harness_id"), record.get("binding_revision")) == binding


def native_transcript(app, workdir, session_id):
    """Where the Harness keeps one native session, or None; best effort, never raises."""
    locate = getattr(app.store, "transcript", None)
    if not session_id or not callable(locate):
        return None
    try:
        return locate(workdir, session_id)
    except (OSError, ValueError):
        return None


def active_task(topics, state_dir, topic_id):
    """A task of the topic is queued, running, stopping or waiting for its worktree."""
    if any(record.get("status") in BUSY for _, record in directory_store(state_dir / "jobs").query(topic_id=topic_id)):
        return True
    return topics.runtime.jobs.in_topic(topic_id)


def pending_in(topic, now=None) -> dict | None:
    """The switch ``topic`` (its topic.json) waits to make once its turn is over (``PENDING_SWITCH``: the target's
    ``harness_id``, ``model``, ``effort``, ``label``, ``force`` and when it was asked, ``at``, a number), or None: none,
    one that does not say when it was asked, or one asked PENDING_SWITCH_TTL ago or more, which nothing applies any more."""
    row = topic.get(PENDING_SWITCH) if isinstance(topic, dict) else None
    if not isinstance(row, dict) or not str(row.get("harness_id") or "").strip():
        return None
    at = row.get("at")
    now = time.time() if now is None else now
    if not isinstance(at, (int, float)) or isinstance(at, bool) or now - float(at) >= PENDING_SWITCH_TTL:
        return None
    return row


def pending_switch_of(state_dir, topic_id, now=None) -> dict | None:
    """``pending_in`` of ``topic_id``'s topic.json, read without a lock; None when it cannot be read."""
    if not topic_id or not state_dir:
        return None
    try:
        topic = load_topic(Path(state_dir), str(topic_id))
    except (OSError, ValueError):
        return None
    return pending_in(topic, now)


def save_pending_switch(ctx, pending: dict) -> dict:
    """Persist ``pending`` on ``ctx``'s topic.json under topic_lock -> LOCK so ProjectLoop holds wake-ups until applied."""
    topic_dir = ctx.history_path.parent
    saved = dict(pending)
    with topic_lock(ctx), LOCK:
        topic = read_topic(ctx)
        topic[PENDING_SWITCH] = saved
        write_json(topic_dir / "topic.json", topic, ensure_ascii=False, indent=2)
    return saved


def clear_pending_switch(ctx, at=None) -> bool:
    """Remove the pending switch intent from ``ctx``'s topic.json under topic_lock -> LOCK; with ``at``, only the one asked
    then (a newer one asked meanwhile stays). Whether one was removed."""
    topic_dir = ctx.history_path.parent
    with topic_lock(ctx), LOCK:
        topic = read_topic(ctx)
        row = topic.get(PENDING_SWITCH)
        if row is None or (at is not None and (not isinstance(row, dict) or row.get("at") != at)):
            return False
        topic.pop(PENDING_SWITCH, None)
        write_json(topic_dir / "topic.json", topic, ensure_ascii=False, indent=2)
    return True


def switch_receipt(apps, before, after, lead=False, repos="") -> str:
    """Short Chinese receipt describing a completed configuration switch."""
    from covey.app.harnesses import title_of
    from covey.core.model_names import model_name

    def named(side):
        app = apps.get(side["harness_id"])
        title = app.spec.title if app is not None else title_of(str(side["harness_id"] or ""))
        return " · ".join(part for part in (title, model_name(side.get("model")) or side.get("model") or "默认模型") if part)

    parts = []
    if [before[k] for k in ("harness_id", "model", "effort", "work_mode")] != [after[k] for k in ("harness_id", "model", "effort", "work_mode")]:
        parts.append(f"{named(before)} → {named(after)}" + (f" · 思考 {after['effort']}" if after.get("effort") else ""))
    if (before.get("workspace"), before.get("run_mode")) != (after.get("workspace"), after.get("run_mode")):
        parts.append(f"工作区 {before.get('workspace') or '?'} → {after.get('workspace') or '?'}")
    if repos:
        parts.append(repos)
    return "已换配置：" + "；".join(parts or ["已更新"]) + ("，负责人下一轮起由新会话接着做" if lead else "，下一句话起由新会话接着做")


def busy_reason(topics, ctx, chat, action="确认更换"):
    """Why this topic cannot change its binding (or ``action`` it) now, or ''. A project's lead has no task card to stop
    its turn on (its turns are short, and its wake-ups come by themselves): it is waited for."""
    if launch_in_progress(ctx):
        return "本话题正在创建独立 worktree，完成后再" + action
    if active_task(topics, ctx.state_dir, ctx.topic_id):
        if projects.is_lead_topic(Path(ctx.state_dir), ctx.topic_id, chat or None):
            return "负责人还有一轮在排队或在做，等它做完再" + action
        return "本话题还有任务在排队或执行，请先在任务卡上停止，停止完成后再" + action
    from covey.core import model_council as core_council
    if core_council.topic_council_active(ctx.state_dir, ctx.topic_id):
        return "本话题有多模型讨论正在进行，请先停止或等待结束后再" + action
    for _, record in directory_store(ctx.state_dir / "questions").query(topic_id=ctx.topic_id):
        if record.get("status") in {"submitting", "uncertain"}:
            return "本话题有回答正在提交或送达未确认，先在问题卡上查看提交状态"
    app = topics.apps.get(read_topic(ctx).get("harness_id"))
    if app is not None and app.questions.undelivered_checkpoint_jobs(ctx, chat):
        return "本话题的结果或问题还没送达，先在任务卡上重新投递"
    return ""


def _clear_pointer(app, path):
    with app.runtime.session_lock:
        revision, sid = capture_session_state(path, app.spec.session_pattern)
        if sid:
            compare_and_set_session(path, app.spec.session_pattern, revision, sid, None)


REWIND = "rewind-next.json"  # In the topic's folder: the entry its next turn resumes at (↩️ 回退, app/launch/rewind.py).


def marker_path(ctx):
    return ctx.history_path.parent / REWIND


def read_marker(ctx):
    """The topic's pending ↩️ 回退 (app/launch/rewind.py), or None; here because a switch reads it too."""
    try:
        value = read_json(marker_path(ctx))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("token") else None


def run_mode_of(workdir):
    """"worktree" for a topic in a Bridge worktree (core/workspaces.py worktree_root), else "direct"."""
    try:
        Path(workdir).resolve().relative_to(worktree_root().resolve())
        return "worktree"
    except (ValueError, OSError):
        return "direct"


def _active_in_memory_reason(topics, state_dir, topic_id, chat, action="确认更换"):
    """Fast in-memory busy check suitable for holding under LOCK without scanning disk stores."""
    if topics.runtime.jobs.in_topic(topic_id):
        if projects.is_lead_topic(Path(state_dir), topic_id, chat or None):
            return "负责人还有一轮在排队或在做，等它做完再" + action
        return "本话题还有任务在排队或执行，请先在任务卡上停止，停止完成后再" + action
    return ""


def _collect_preswitch_targets(state_dir, topic_id, chat):
    """Under topic_lock (outside LOCK), gather pre-switch open question paths and legacy records missing binding_revision."""
    open_question_paths = []
    legacy_tokens = set()
    for path, record in directory_store(state_dir / "questions").query(topic_id=topic_id, chat_id=chat):
        if record.get("status") in {"submitting", "uncertain"}:
            raise ValueError("本话题有回答正在提交或送达未确认，先在问题卡上查看提交状态")
        if record.get("status") in OPEN_FOR_THE_OWNER:
            open_question_paths.append(path)
            if not int(record.get("binding_revision") or 0) and record.get("token"):
                legacy_tokens.add(record["token"])
    legacy_job_keys = {
        record["key"]
        for _, record in directory_store(state_dir / "jobs").query(topic_id=topic_id, chat_id=chat)
        if record.get("status") == "waiting_user" and not int(record.get("binding_revision") or 0) and record.get("key")
    }
    return open_question_paths, legacy_tokens, legacy_job_keys


def switch_topic(topics, ctx, chat, form, name, model, effort, work_mode="", *, place=None, following=False):
    """Rebind the topic to `name`/`model`/`effort` in `work_mode` ("" the default) and, with ``place``
    ({workspace, workdir, run_mode, branch}), in another directory; returns (outgoing, incoming) bindings.
    A new work mode or place alone is a switch too: like any, it starts a fresh session. A project's lead switched by
    the owner (换配置) keeps its own while the butler's setting stays as it is now (app/project/lead_harness.py ``OWN``);
    ``following``: the lead brought to the butler's setting (app/project/lead_harness.py follow), which follows it on.
    ``form``'s ``failover``: a move to the 备用池's backup model (app/turns/worker_failover.py: {reason, auto, job_id, check}),
    which the topic then says it is on (core/worker_failover.py FIELD) and its handoff names; any other switch ends such a move."""
    failover = form.get("failover")
    topic = read_topic(ctx)
    from covey.app.launch.launch import check_execution_target
    location = place if place is not None else topic
    check_execution_target(location.get("workdir"), name, location.get("run_mode") or "direct")
    own = None
    if isinstance(topic.get("project"), dict) and topic["project"].get("role") == projects.LEAD and not following:
        own = butler_harness.configured(ctx.state_dir, topics.apps) or None
    old_app = topics.apps.get(topic["harness_id"])
    new_app = topics.apps[name]
    topic_dir = ctx.history_path.parent
    old_sid = old_app.sessions.read_session_id(topic_dir / old_app.spec.session_filename) or "" if old_app is not None else ""
    # A glob on the NAS: outside LOCK. A device's transcript is on the device: none here.
    transcript = None if (old_app is None or getattr(ctx, "device", "")) else native_transcript(old_app, ctx.workdir, old_sid)
    legacy_tokens = set()
    legacy_job_keys = set()
    with topic_lock(ctx):  # The topic lock waits out a submission or retry still sending its card.
        topic = read_topic(ctx)
        if (topic.get("harness_id") != form["harness_id"]
                or topic.get("binding_revision", 1) != form["binding_revision"]):
            raise ValueError("话题配置已变化，请在最新的任务卡上重新打开换配置")
        # A pending switch applied (app/project/lead_harness.py consume_pending) only while it is still the one asked for.
        if "pending_at" in form and (topic.get(PENDING_SWITCH) or {}).get("at") != form["pending_at"]:
            raise ValueError(PENDING_MOVED)
        retiring = topic.get("retired") in ("harness", "provider")
        if not (retiring or place is not None or (name, model, effort, work_mode) != (
                topic["harness_id"], topic.get("model", ""), topic.get("effort", ""), topic.get("work_mode", ""))):
            raise ValueError(UNCHANGED)
        # Slow per-topic directory queries stay under topic_lock only, never holding global LOCK.
        reason = busy_reason(topics, ctx, chat)
        if reason:
            raise ValueError(reason)
        open_question_paths, legacy_tokens, legacy_job_keys = _collect_preswitch_targets(
            ctx.state_dir, ctx.topic_id, chat)
        # Re-verify independent question state under each question's own lock before atomic rebind.
        for q_path in open_question_paths:
            with resource_lock("question", q_path):
                try:
                    current_q = read_json(q_path)
                except (OSError, ValueError):
                    continue
                if current_q.get("status") in {"submitting", "uncertain"}:
                    raise ValueError("本话题有回答正在提交或送达未确认，先在问题卡上查看提交状态")
        with LOCK:  # Only atomic version, in-memory registration check and topic.json write hold global LOCK.
            topic = read_topic(ctx)
            if (topic.get("harness_id") != form["harness_id"]
                    or topic.get("binding_revision", 1) != form["binding_revision"]):
                raise ValueError("话题配置已变化，请在最新的任务卡上重新打开换配置")
            if "pending_at" in form and (topic.get(PENDING_SWITCH) or {}).get("at") != form["pending_at"]:
                raise ValueError(PENDING_MOVED)
            if launch_in_progress(ctx):
                raise ValueError("本话题正在创建独立 worktree，完成后再确认更换")
            in_mem = _active_in_memory_reason(topics, ctx.state_dir, ctx.topic_id, chat)
            if in_mem:
                raise ValueError(in_mem)
            from covey.core import model_council as core_council
            if core_council.topic_council_active(ctx.state_dir, ctx.topic_id):
                raise ValueError("本话题有多模型讨论正在进行，请先停止或等待结束后再确认更换")
            if old_app is not None and (old_app.sessions.read_session_id(topic_dir / old_app.spec.session_filename) or "") != old_sid:
                raise ValueError("会话状态正在变化，请稍后重试")
            here = {"workspace": topic.get("workspace_name", ""), "workdir": str(topic.get("workdir") or ""),
                    "run_mode": run_mode_of(topic.get("workdir") or "")}
            old_title = old_app.spec.title if old_app is not None else title_of(str(topic.get("harness_id") or ""))
            outgoing = {"harness_id": topic["harness_id"], "title": old_title, "model": topic.get("model", ""),
                        "effort": topic.get("effort", ""), "work_mode": topic.get("work_mode", ""), "session_id": old_sid,
                        "transcript": str(transcript) if transcript else "",
                        **here}
            marker = read_marker(ctx)
            if old_sid and marker is not None and marker.get("session_id") == old_sid:
                # A ↩️ 回退 the next turn was to take: the session's tip still has the dropped round, so no summary
                # is made from it (app/launch/switch_handoff.py); the entry kept is noted.
                outgoing["rewind_keep"] = str(marker.get("keep") or "")
            incoming = {"harness_id": name, "title": new_app.spec.title, "model": model, "effort": effort,
                        "work_mode": work_mode, **(place or here)}
            # A pointer the new Harness kept from an earlier binding (or this one) would
            # resume a session that missed the turns in between: it always starts fresh.
            _clear_pointer(new_app, topic_dir / new_app.spec.session_filename)
            revision = int(topic.get("binding_revision", 1)) + 1
            topic.update(harness_id=name, model=model, effort=effort, model_settings_snapshot=True,
                         binding_revision=revision, harness_locked=True, workspace_locked=True)
            if retiring:
                topic.pop("retired", None)
            if place:
                topic.update(workspace_name=place["workspace"], workdir=place["workdir"])
            if work_mode:
                topic["work_mode"] = work_mode
            else:
                topic.pop("work_mode", None)
            if own:
                topic[projects.LEAD_OWN] = own
                topic.pop("failover_active", None)
            else:
                topic.pop(projects.LEAD_OWN, None)
                if not following or not butler_harness.effective(ctx.state_dir, topics.apps).get("backup"):
                    topic.pop("failover_active", None)
            if failover:
                topic[worker_failover.FIELD] = worker_failover.mark(outgoing, incoming, failover["reason"],
                                                                    automatic=failover["auto"], job_id=failover["job_id"])
            else:
                topic.pop(worker_failover.FIELD, None)
            topic.pop(PENDING_SWITCH, None)
            topic.setdefault("switches", []).append({"at": time.time(), "revision": revision, "job_id": form.get("job_id"),
                                                     "from": outgoing, "to": incoming,
                                                     **({"failover": {"reason": failover["reason"], "auto": failover["auto"],
                                                                      "check": list(failover.get("check") or ())}}
                                                        if failover else {})})
            write_json(topic_dir / "topic.json", topic, ensure_ascii=False, indent=2)
    if place:
        touch_workspace(ctx.state_dir, ctx.default_workdir, place["workspace"])
    topics.runtime.log(f"switched topic={ctx.topic_id[:12]} {outgoing['harness_id']} -> {name} revision={revision}"
                       + (f" run_mode={place['run_mode']}" if place else ""))
    retire_open_questions(topics, old_app, ctx, chat, before_revision=revision,
                          legacy_tokens=legacy_tokens, legacy_job_keys=legacy_job_keys)
    return outgoing, incoming


# The questions retire_open_questions cancels: the open ones, and those the owner set aside (不处理, T604 #15), which the next
# turn would otherwise take as answers to questions no model of the new binding asked.
OPEN_FOR_THE_OWNER = frozenset({"pending", "set_aside", "uncertain"})


def _belongs_to_retired_revision(record, before_revision, legacy_ids, id_field):
    if before_revision is None:
        return True
    rev = int(record.get("binding_revision") or 0)
    if rev:
        return rev < before_revision
    return record.get(id_field) in legacy_ids


def retire_open_questions(topics, old_app, ctx, chat, *, reason="switched", message="话题已更换配置，由新模型接着处理",
                          job_status="continued", by="", tokens=None, note="", housekeeping=False,
                          before_revision=None, legacy_tokens=None, legacy_job_keys=None):
    """Questions of the old binding (or of a turn ↩️ 回退 dropped, ``reason`` "rewound"; of an ended project's lead,
    app/project/project_end.py) are void: cancel them (OPEN_FOR_THE_OWNER) and end the jobs waiting on them (``job_status``:
    "continued", the turn goes on elsewhere; "cancelled" when it is stopped, as a project's lead does for the owner). ``by``:
    who stopped them (core/jobs.py STOP_SOURCES), the cancelled jobs' ``cancel_requested_by``: core/look.py says 已停止 for
    the owner's own stop, 停住了 for any other. ``tokens``: only those questions (a lead's project_ask_close), and only the
    jobs that wait on no other question then; ``note``: a line kept as the record's ``cancel_note`` (its card says it after
    the reason). ``before_revision``: when set (by ``switch_topic``), only retire records strictly older than this revision
    (plus pre-switch records missing ``binding_revision`` in ``legacy_tokens`` / ``legacy_job_keys``), leaving newly created
    questions and waits of the new binding intact. Each record moves and its card is redrawn under the card's lock (app/questions/question_display.py
    question_card_lock), as an answer's and the stale closer's are; ``old_app`` None: the records alone. ``housekeeping``:
    nobody acted (``put_away_frozen``), so the jobs keep their updated_at (core/jobs.py housekeep_job_record). The question
    records cancelled."""
    store = directory_store(ctx.state_dir / "questions")
    wanted = None if tokens is None else set(tokens)
    legacy_q = set(legacy_tokens or ())
    legacy_j = set(legacy_job_keys or ())
    extra = {"cancel_note": " ".join(str(note).split())[:120]} if note else {}
    retired = []
    for path, record in store.query(topic_id=ctx.topic_id, chat_id=chat):
        if record.get("status") not in OPEN_FOR_THE_OWNER or (wanted is not None and record.get("token") not in wanted):
            continue
        if not _belongs_to_retired_revision(record, before_revision, legacy_q, "token"):
            continue
        # question_card_lock's key, without importing app/questions/question_display.py here.
        with resource_lock("question-card", str(Path(path).absolute())):
            queued = (find_job_record(ctx.state_dir, "answer-" + str(record["token"]))
                      if record.get("status") == "uncertain" and record.get("token") else None)
            if queued:
                updated = transition_question(path, {"uncertain"}, status="answered", delivery_state="queued",
                                              continuation_job_id=queued.get("job_id"))
            else:
                updated = transition_question(path, OPEN_FOR_THE_OWNER, status="cancelled", cancel_reason=reason,
                                              cancelled_at=time.time(), **extra)
            if updated and old_app is not None:
                try:
                    old_app.questions.paint_question_state(ctx, updated)
                except Exception as exc:  # noqa: BLE001 - the switch already happened
                    topics.runtime.log(f"switch question repaint failed: {type(exc).__name__}")
        if updated:
            retired.append(updated)
    ended = {row.get("job_key") for row in retired}
    still = set() if wanted is None else {row.get("job_key") for _, row in store.query(topic_id=ctx.topic_id, chat_id=chat)
                                          if row.get("status") in OPEN_FOR_THE_OWNER}
    for _, record in directory_store(ctx.state_dir / "jobs").query(topic_id=ctx.topic_id, chat_id=chat):
        if record.get("status") != "waiting_user" or not record.get("key"):
            continue
        if not _belongs_to_retired_revision(record, before_revision, legacy_j, "key"):
            continue
        if wanted is not None and (record["key"] not in ended or record["key"] in still):
            continue
        stopper = {"cancel_requested_by": by} if by and job_status == "cancelled" else {}
        if job_status == "continued":
            stopper = {**stopper, "resumed_by": reason}
        if housekeeping:
            housekeep_job_record(ctx.state_dir, record["key"], when=lambda current: current.get("status") == "waiting_user",
                                 status=job_status, status_message=message, **stopper)
        else:
            upsert_job_record(ctx.state_dir, record["key"], status=job_status, status_message=message, **stopper)
        if record.get("checkpoint_path"):
            try:
                release_user_wait(Path(record["checkpoint_path"]))
            except (OSError, ValueError):
                pass
    return retired


FROZEN = "retired"  # The cancel_reason of a frozen topic's questions (cards/question_cards.py CANCEL_REASONS).
FROZEN_NOTE = "话题已停用，问题自动收起"


def put_away_frozen(state_dir, log=None) -> list:
    """The questions still open for the owner (OPEN_FOR_THE_OWNER) in a frozen topic (core/topics.py retired_topic: core/migrate.py
    froze it for a removed Harness or provider, or as a front-desk topic) cancelled with FROZEN and the turns waiting on them
    cancelled, the records alone: the freeze writes only topic.json, and from then on a click, the web page and the butler all
    refuse the topic, so its card stood in 等你 until the daily close of a week-old one. The 对账's sweep, beside
    app/project/project_end.py ``sweep`` (app/panels/owner_ledger.py Reconcile.tick); index queries until one is found. The
    questions put away; never raises."""
    from types import SimpleNamespace

    from covey.core.topics import retired_topic

    state, say = Path(state_dir), log or (lambda line: None)
    store = directory_store(state / "questions")
    seen, retired = set(), []
    for status in sorted(OPEN_FOR_THE_OWNER):
        for _, row in store.query(status=status):
            topic, chat = str(row.get("topic_id") or ""), str(row.get("chat_id") or "")
            if not topic or not chat or (topic, chat) in seen:
                continue
            seen.add((topic, chat))
            try:
                if not retired_topic(state, topic):
                    continue
                ctx = SimpleNamespace(state_dir=state, topic_id=topic)
                done = retire_open_questions(None, None, ctx, chat, reason=FROZEN, job_status="cancelled", message=FROZEN_NOTE,
                                             housekeeping=True)
            except Exception as exc:  # noqa: BLE001 - one topic never stops the others; the next 对账 tries again
                say(f"frozen topic questions not put away topic={topic[:12]}: {type(exc).__name__}")
                continue
            if done:
                say(f"frozen topic put away questions={len(done)} topic={topic[:12]}")
            retired.extend(done)
    return retired
