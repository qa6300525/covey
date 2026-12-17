"""A topic's binding (Harness, model, budget, work mode, place and 敏感词脱敏) and what may change it.

switch_topic rebinds a topic under topic_lock, then LOCK: 🔁 换配置 (app/harness_switch.py) and 代答's
model setting (app/proxy.py) call it. busy_reason says why a topic cannot change now (also for ↩️ 回退),
retire_open_questions voids the questions and waits of the old binding, and stale_job_card and
current_binding_card tell a card of an earlier binding, which may be viewed but never start a job.
"""
from __future__ import annotations

import time
from pathlib import Path

from covey.app.launch_submit import launch_in_progress
from covey.cards.switch_form import UNCHANGED
from covey.cards.topic_actions import SWITCH_OPEN
from covey.core import model_council as core_council, projects
from covey.core.checkpoint import release_user_wait
from covey.core.harness import backend_capabilities
from covey.core.jobs import upsert_job_record
from covey.core.statuses import RUNNING
from covey.core.redaction import TOPIC_KEY as REDACTION_KEY
from covey.core.state import read_json, write_json
from covey.core.session_state import capture_session_state, compare_and_set_session
from covey.core.store import directory_store, transition_question
from covey.core.locks import LOCK, resource_lock, topic_lock
from covey.core.topics import read_topic
from covey.core.workspaces import touch_workspace, worktree_root

BUSY = frozenset(RUNNING | {"waiting_workspace"})
# Card actions that start a job; refused on cards from before the latest switch.
JOB_STARTING = frozenset({"bridge_job_retry", "bridge_steer_requeue", SWITCH_OPEN})
REDACTION_ONLY = "敏感词脱敏开着时只能换到能脱敏的模型（Claude）；要换别的 Harness，先在卡上把脱敏关掉"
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


def busy_reason(topics, ctx, chat, action="确认更换"):
    """Why this topic cannot change its binding (or ``action`` it) now, or ''. A project's lead has no task card to stop
    its turn on (its turns are short, and its wake-ups come by themselves): it is waited for."""
    if launch_in_progress(ctx):
        return "本话题正在创建独立 worktree，完成后再" + action
    if active_task(topics, ctx.state_dir, ctx.topic_id):
        if projects.is_lead_topic(Path(ctx.state_dir), ctx.topic_id, chat or None):
            return "负责人还有一轮在排队或在做，等它做完再" + action
        return "本话题还有任务在排队或执行，请先在任务卡上停止，停止完成后再" + action
    if core_council.topic_council_running(ctx.state_dir, ctx.topic_id):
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


REWIND = "rewind-next.json"  # In the topic's folder: the entry its next turn resumes at (↩️ 回退, app/rewind.py).


def marker_path(ctx):
    return ctx.history_path.parent / REWIND


def read_marker(ctx):
    """The topic's pending ↩️ 回退 (app/rewind.py), or None; here because a switch reads it too."""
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


def switch_topic(topics, ctx, chat, form, name, model, effort, work_mode="", *, place=None, redaction=None,
                 reason=""):
    """Rebind the topic to `name`/`model`/`effort` in `work_mode` ("" the default) and, with ``place``
    ({workspace, workdir, run_mode, branch}), in another directory; returns (outgoing, incoming) bindings.
    A new work mode or place alone is a switch too: like any, it starts a fresh session. ``redaction``
    (True/False, None to keep it) alone only sets the topic's 敏感词脱敏, the session going on: returns None."""
    topic = read_topic(ctx)
    from covey.app.launch import check_execution_target
    location = place if place is not None else topic
    check_execution_target(location.get("workdir"), name, location.get("run_mode") or "direct")
    old_app, new_app = topics.apps[topic["harness_id"]], topics.apps[name]
    topic_dir = ctx.history_path.parent
    old_sid = old_app.sessions.read_session_id(topic_dir / old_app.spec.session_filename) or ""
    # A glob on the NAS: outside LOCK. A device's transcript is on the device: none here.
    transcript = None if getattr(ctx, "device", "") else native_transcript(old_app, ctx.workdir, old_sid)
    legacy_tokens = set()
    legacy_job_keys = set()
    with topic_lock(ctx):  # The topic lock waits out a submission or retry still sending its card.
        topic = read_topic(ctx)
        if (topic.get("harness_id") != form["harness_id"]
                or topic.get("binding_revision", 1) != form["binding_revision"]):
            raise ValueError("话题配置已变化，请在最新的任务卡上重新打开换配置")
        redacting = topic.get(REDACTION_KEY) is True
        redaction = redacting if redaction is None else redaction
        rebind = (place is not None or (name, model, effort, work_mode) != (
            topic["harness_id"], topic.get("model", ""), topic.get("effort", ""), topic.get("work_mode", "")))
        if not rebind and redaction == redacting:
            raise ValueError(UNCHANGED)
        # A Harness that cannot redact would send the terms out.
        if redaction and not backend_capabilities(new_app.backend, new_app.harness.context).redaction:
            raise ValueError(REDACTION_ONLY)
        # Slow per-topic directory queries stay under topic_lock only, never holding global LOCK.
        busy = busy_reason(topics, ctx, chat)
        if busy:
            raise ValueError(busy)
        open_question_paths = []
        if rebind:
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
        with LOCK:  # Only atomic version, registration check and topic.json write hold global LOCK.
            topic = read_topic(ctx)
            if (topic.get("harness_id") != form["harness_id"]
                    or topic.get("binding_revision", 1) != form["binding_revision"]):
                raise ValueError("话题配置已变化，请在最新的任务卡上重新打开换配置")
            if launch_in_progress(ctx):
                raise ValueError("本话题正在创建独立 worktree，完成后再确认更换")
            in_mem = _active_in_memory_reason(topics, ctx.state_dir, ctx.topic_id, chat)
            if in_mem:
                raise ValueError(in_mem)
            if not rebind:
                # Only 敏感词脱敏: each request of a turn goes through the relay whole, the earlier rounds too, so
                # the session goes on; turned on, it covers the turns from here (the earlier ones went out as they were).
                set_redaction(topic, redaction)
                write_json(topic_dir / "topic.json", topic, ensure_ascii=False, indent=2)
                topics.runtime.log(f"redaction {'on' if redaction else 'off'} topic={ctx.topic_id[:12]} by a switch")
                return None
            if (old_app.sessions.read_session_id(topic_dir / old_app.spec.session_filename) or "") != old_sid:
                raise ValueError("会话状态正在变化，请稍后重试")
            here = {"workspace": topic.get("workspace_name", ""), "workdir": str(topic.get("workdir") or ""),
                    "run_mode": run_mode_of(topic.get("workdir") or "")}
            outgoing = {"harness_id": topic["harness_id"], "title": old_app.spec.title, "model": topic.get("model", ""),
                        "effort": topic.get("effort", ""), "work_mode": topic.get("work_mode", ""), "session_id": old_sid,
                        "transcript": str(transcript) if transcript else "",
                        # Whether its turns went through the term relay: so does the handoff summary (app/switch_handoff.py).
                        "redaction": redacting, **here}
            marker = read_marker(ctx)
            if old_sid and marker is not None and marker.get("session_id") == old_sid:
                # A ↩️ 回退 the next turn was to take: the session's tip still has the dropped round, so no summary
                # is made from it (app/switch_handoff.py); the entry kept is noted.
                outgoing["rewind_keep"] = str(marker.get("keep") or "")
            incoming = {"harness_id": name, "title": new_app.spec.title, "model": model, "effort": effort,
                        "work_mode": work_mode, "redaction": bool(redaction), **(place or here)}
            # A pointer the new Harness kept from an earlier binding (or this one) would
            # resume a session that missed the turns in between: it always starts fresh.
            _clear_pointer(new_app, topic_dir / new_app.spec.session_filename)
            # Drop any pending compaction or rollover from the old binding so it never fires on the new one.
            (topic_dir / "compact-next.json").unlink(missing_ok=True)
            (topic_dir / "handoff" / "rollover.json").unlink(missing_ok=True)
            revision = int(topic.get("binding_revision", 1)) + 1
            topic.update(harness_id=name, model=model, effort=effort, model_settings_snapshot=True,
                         binding_revision=revision, harness_locked=True, workspace_locked=True)
            if place:
                topic.update(workspace_name=place["workspace"], workdir=place["workdir"])
            if work_mode:
                topic["work_mode"] = work_mode
            else:
                topic.pop("work_mode", None)
            set_redaction(topic, redaction)
            topic.setdefault("switches", []).append({"at": time.time(), "revision": revision, "job_id": form.get("job_id"),
                                                     "from": outgoing, "to": incoming,
                                                     **({"reason": reason} if reason else {})})
            write_json(topic_dir / "topic.json", topic, ensure_ascii=False, indent=2)
    if place:
        touch_workspace(ctx.state_dir, ctx.default_workdir, place["workspace"])
    topics.runtime.log(f"switched topic={ctx.topic_id[:12]} {outgoing['harness_id']} -> {name} revision={revision}"
                       + (f" run_mode={place['run_mode']}" if place else ""))
    retire_open_questions(topics, old_app, ctx, chat, before_revision=revision,
                          legacy_tokens=legacy_tokens, legacy_job_keys=legacy_job_keys)
    return outgoing, incoming


def set_redaction(topic, on):
    if on:
        topic[REDACTION_KEY] = True
    else:
        topic.pop(REDACTION_KEY, None)


# The questions retire_open_questions cancels: the open ones, and those the owner set aside (不处理, T604 #15), which the next
# turn would otherwise take as answers to questions no model of the new binding asked.
OPEN_FOR_THE_OWNER = frozenset({"pending", "set_aside"})


def _belongs_to_retired_revision(record, before_revision, legacy_ids, id_field):
    if before_revision is None:
        return True
    rev = int(record.get("binding_revision") or 0)
    if rev:
        return rev < before_revision
    return record.get(id_field) in legacy_ids


def retire_open_questions(topics, old_app, ctx, chat, *, reason="switched", message="话题已更换配置，由新模型接着处理",
                          job_status="continued", by="", tokens=None, note="",
                          before_revision=None, legacy_tokens=None, legacy_job_keys=None):
    """Questions of the old binding (or of a turn ↩️ 回退 dropped, ``reason`` "rewound"; of an ended project's lead,
    app/project_end.py) are void: cancel them (OPEN_FOR_THE_OWNER) and end the jobs waiting on them (``job_status``:
    "continued", the turn goes on elsewhere; "cancelled" when it is stopped, as a project's lead does for the owner). ``by``:
    who stopped them (core/jobs.py STOP_SOURCES), the cancelled jobs' ``cancel_requested_by``: core/look.py says 已停止 for
    the owner's own stop, 停住了 for any other. ``tokens``: only those questions (a lead's project_ask_close), and only the
    jobs that wait on no other question then; ``note``: a line kept as the record's ``cancel_note`` (its card says it after
    the reason). ``before_revision``: when set (by ``switch_topic``), only retire records strictly older than this revision
    (plus pre-switch records missing ``binding_revision`` in ``legacy_tokens`` / ``legacy_job_keys``), leaving newly created
    questions and waits of the new binding intact. Each record moves and its card is redrawn under the card's lock;
    ``old_app`` None: the records alone."""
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
        with resource_lock("question-card", str(Path(path).absolute())):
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
        upsert_job_record(ctx.state_dir, record["key"], status=job_status, status_message=message, **stopper)
        if record.get("checkpoint_path"):
            try:
                release_user_wait(Path(record["checkpoint_path"]))
            except (OSError, ValueError):
                pass
    return retired


# -- Project lead running two-mode switch (UI-B4′: next_turn / stop_and_switch) -------------------------------------------
PENDING_SWITCH_KEY = "pending_switch"
PENDING_SWITCH_TTL = 1800.0  # Seconds before an unapplied pending lead switch expires.
LEAD_SWITCH_MODES = frozenset({"next_turn", "stop_and_switch"})
_TRANSIENT_SWITCH_ERRORS = ("运行", "排队", "worktree", "会话状态正在变化", "正在提交", "送达未确认")


def resume_lead_wakes_if_paused(state_dir, project_id: str) -> None:
    """Clear ``lead_wakes_paused`` on a project record using the exact same lock as ``project_loop.wake_lock``."""
    pid = str(project_id or "")
    if not pid or not projects.valid_id(pid):
        return
    with resource_lock("project-wake", projects.record_path(state_dir, pid)):
        projects.update(state_dir, pid, lambda record: record.pop("lead_wakes_paused", None))


def pending_switch_view(topic: dict | None, *, now: float | None = None) -> dict | None:
    """Read-only projection of an unexpired ``pending_switch`` on a lead's ``topic.json``, else None."""
    if not isinstance(topic, dict):
        return None
    raw = topic.get(PENDING_SWITCH_KEY)
    if not isinstance(raw, dict):
        return None
    at = raw.get("at")
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return None
    now = time.time() if now is None else now
    if now - float(at) > PENDING_SWITCH_TTL:
        return None
    mode = "stop_and_switch" if raw.get("force") is True or raw.get("mode") == "stop_and_switch" else "next_turn"
    model_key = str(raw.get("key") or "").strip()
    if not model_key:
        harness = str(raw.get("harness_id") or "").strip()
        model = str(raw.get("model") or "").strip()
        model_key = f"{harness}:{model}" if harness else model
    if not model_key:
        return None
    return {
        "mode": mode,
        "force": mode == "stop_and_switch",
        "model": model_key,
        "effort": str(raw.get("budget") or raw.get("effort") or ""),
        "label": str(raw.get("label") or model_key),
        "at": float(at),
    }


def _rewrite_topic_pending(ctx, mutator) -> bool:
    """Atomically mutate ``topic.json`` under ``topic_lock`` + ``LOCK``."""
    from covey.core.topics import topic_file

    path = topic_file(ctx.state_dir, ctx.topic_id)
    with topic_lock(ctx):
        with LOCK:
            try:
                data = read_json(path)
            except (OSError, ValueError):
                return False
            if not isinstance(data, dict):
                return False
            if mutator(data) is False:
                return False
            write_json(path, data, ensure_ascii=False, indent=2)
            return True


def save_pending_lead_switch(ctx, entry: dict) -> bool:
    """Persist ``pending_switch`` onto a lead's ``topic.json`` without disturbing the running turn."""
    def _put(data: dict) -> bool:
        data[PENDING_SWITCH_KEY] = dict(entry)
        return True
    return _rewrite_topic_pending(ctx, _put)


def clear_pending_lead_switch(ctx, *, expected_op_id: str = "") -> bool:
    """Remove ``pending_switch`` from ``topic.json`` (only when ``expected_op_id`` matches if provided)."""
    def _drop(data: dict) -> bool:
        raw = data.get(PENDING_SWITCH_KEY)
        if not isinstance(raw, dict):
            return False
        if expected_op_id and str(raw.get("op_id") or "") != str(expected_op_id):
            return False
        data.pop(PENDING_SWITCH_KEY, None)
        return True
    return _rewrite_topic_pending(ctx, _drop)


def consume_pending_lead_switch(env_or_topics, state_dir, topic_id: str, chat: str, *,
                                runtime=None, expected_op_id: str = ""):
    """Apply a lead's persisted ``pending_switch`` once no task is active, strictly via ``switch_topic``.

    Accepts either a ButlerEnv-like object (with ``.topics`` and ``.runtime``) or a ``Topics`` instance directly
    (with optional ``runtime``). Returns ``(outgoing, incoming)`` when switched, ``"redaction"`` when only
    redaction toggled, ``"already"`` when already on target, or ``None`` when not ready / no pending switch /
    expired / refused. On expiry or permanent refusal, clears the stale pending switch and restores
    ``lead_wakes_paused`` so auto-wakes are never left stranded."""
    from covey.app import lead_harness, model_usage

    topics = getattr(env_or_topics, "topics", env_or_topics)
    rt = runtime if runtime is not None else getattr(env_or_topics, "runtime", getattr(topics, "runtime", None))
    log = getattr(rt, "log", lambda _msg: None)
    state = Path(state_dir)
    lead = lead_harness.target(topics, state, str(topic_id or ""), chat, allow_alias=True)
    if lead is None:
        return None
    _, target, topic, project = lead
    pid = str(project.get("id") or "")
    raw = topic.get(PENDING_SWITCH_KEY)
    if not isinstance(raw, dict):
        return None
    at = raw.get("at")
    if not isinstance(at, (int, float)) or isinstance(at, bool) or time.time() - float(at) > PENDING_SWITCH_TTL:
        clear_pending_lead_switch(target)
        resume_lead_wakes_if_paused(state, pid)
        return None
    op_id = str(raw.get("op_id") or "")
    if expected_op_id and op_id != str(expected_op_id):
        return None
    harness = str(raw.get("harness_id") or "")
    if not lead_harness.runs_lead(topics.apps.get(harness)):
        clear_pending_lead_switch(target, expected_op_id=op_id)
        resume_lead_wakes_if_paused(state, pid)
        return None
    if active_task(topics, state, target.topic_id):
        return None
    force = raw.get("force") is True or raw.get("mode") == "stop_and_switch"
    # Non-force next_turn switch waits for any open owner question on the lead so it never voids a live question card.
    if not force:
        has_open_q = any(
            row.get("status") in OPEN_FOR_THE_OWNER
            for _, row in directory_store(state / "questions").query(topic_id=target.topic_id, chat_id=chat)
        )
        if has_open_q:
            return None
    form = {"harness_id": topic["harness_id"], "binding_revision": topic.get("binding_revision", 1), "job_id": None}
    try:
        switched = switch_topic(
            topics, target, chat, form, harness,
            str(raw.get("model") or ""), str(raw.get("effort") or ""), str(raw.get("work_mode") or ""),
            place=None, redaction=bool(raw.get("redaction")),
        )
    except ValueError as exc:
        msg = str(exc)
        if msg == UNCHANGED:
            clear_pending_lead_switch(target, expected_op_id=op_id)
            resume_lead_wakes_if_paused(state, pid)
            return "already"
        if any(tok in msg for tok in _TRANSIENT_SWITCH_ERRORS):
            log(f"pending lead switch deferred topic={target.topic_id[:12]}: {msg}")
            return None
        # Permanent refusal (e.g. redaction mismatch, stale revision, invalid config): drop pending & restore wakes.
        clear_pending_lead_switch(target, expected_op_id=op_id)
        resume_lead_wakes_if_paused(state, pid)
        log(f"pending lead switch dropped topic={target.topic_id[:12]}: {msg}")
        return None
    clear_pending_lead_switch(target, expected_op_id=op_id)
    resume_lead_wakes_if_paused(state, pid)
    if switched is None:
        return "redaction"
    key = str(raw.get("key") or "")
    if key:
        try:
            model_usage.record(state, chat, key, str(raw.get("budget") or ""), str(raw.get("work_mode") or ""),
                               "switch", form="web-" + op_id)
        except OSError as exc:
            log(f"model usage save failed: {type(exc).__name__}; the switch is done")
    return switched
