"""Close the records daily maintenance found waiting too long (core.stale.stale_records).

A launch card nobody started, a question nobody answered and a task that waited for an answer
are closed the way a click would close them, with STALE_NOTE on the original card, once: the
record moves first, under its lock and only from the waiting state it was found in; the card is
changed after that, outside any record lock. A job registered with this Bridge or with a live
task runner is never closed.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from covey.app.form_cards import LAUNCH_FORM_LOCK, replace_form_card
from covey.app.launch import close_launch_form
from covey.app.questions import question_card_lock
from covey.app.topics import topic_target
from covey.cards.elements import notice_card
from covey.core.jobs import job_path, jobs_dir, read_job_record, transition_job_record
from covey.core.locks import resource_lock, topic_lock
from covey.core.metrics import run_start, timings_of
from covey.core.stale import STALE_QUESTION_STATES, STALE_NOTE, UNDELIVERED_LAUNCH_NOTE
from covey.core.statuses import OPEN_FORMS, RUNNING, WORKTREE_STATUS
from covey.core.run_dir import run_dir, runner_alive
from covey.core.state import epoch_seconds, read_json, utc_now_iso, write_private_text
from covey.core.store import directory_store, transition_question
from covey.core.topics import load_topic


def close_stale_records(gateway, ctx, plan):
    """Close the plan's stale questions, then its stale jobs; what was closed, one line each."""
    closed = []

    def isolated(what, close, *args):
        try:
            closed.extend(close(gateway, ctx, *args))
        except Exception as exc:  # noqa: BLE001 - one record never stops the others
            gateway.runtime.log(f"stale record not closed {what}: {type(exc).__name__}")

    for token in plan["stale_questions"]:
        isolated("question", _close_question, token)
    launches = {}
    for key in plan["stale_jobs"]:
        record = read_job_record(job_path(ctx.state_dir, key)) or {}
        if record.get("status") == "waiting_workspace":
            launches.setdefault((record.get("topic_id"), record.get("chat_id")), []).append(key)
        elif record.get("status") == "waiting_user":
            isolated("job", _close_waiting_user, key)
    undelivered = set(plan.get("stale_undelivered", ()))
    for (topic_id, chat_id), keys in launches.items():
        isolated("launch", _close_launch, topic_id, chat_id, keys, undelivered)
    return closed


def _running(gateway, ctx, key):
    """Registered with this Bridge (queued, running, being handed over) or alive in a task runner."""
    return gateway.runtime.jobs.has_key(key) or runner_alive(run_dir(ctx.state_dir, key))


def _topic_context(app, ctx, topic_id, chat_id):
    return topic_target(app, chat_id, load_topic(ctx.state_dir, topic_id))


def _close_question(gateway, ctx, token):
    path = ctx.state_dir / "questions" / (token + ".json")
    record = read_json(path)
    if record.get("job_key") and _running(gateway, ctx, record["job_key"]):
        return []
    job = read_job_record(job_path(ctx.state_dir, record.get("job_key") or "")) or {}
    app = gateway.apps.get(record.get("harness_id") or job.get("backend") or "")
    # As an answer is submitted: the form's lock, then the record's for the change itself.
    with question_card_lock(path):
        updated = transition_question(path, STALE_QUESTION_STATES, status="cancelled", cancel_reason="stale",
                                      cancelled_at=time.time())
        if updated is None:
            return []
        painted = bool(app and updated.get("card_id"))
        if painted:
            app.questions.paint_question_state(_topic_context(app, ctx, updated["topic_id"], updated["chat_id"]), updated)
    gateway.runtime.log(f"stale question closed job=#{updated.get('job_id')} was={record.get('status')} "
                        f"card={'updated' if painted else 'none'}")
    return [f"question of job #{updated.get('job_id')}"]


def _close_waiting_user(gateway, ctx, key):
    """Its open questions were closed above, each with the note on its card. A job that asked
    in its reply alone gets the note in its task card's status line."""
    if _running(gateway, ctx, key):
        return []
    updated = transition_job_record(ctx.state_dir, key, {"waiting_user"}, status="cancelled",
                                    status_message=STALE_NOTE, stale_closed_at=utc_now_iso(),
                                    process_alive=False, command_since=None)
    if updated is None:
        return []
    noted = directory_store(ctx.state_dir / "questions").query(
        where=lambda q: q.get("job_key") == key and q.get("cancel_reason") == "stale")
    card = "question" if noted else "none"
    app = gateway.apps.get(updated.get("harness_id") or updated.get("backend") or "")
    if not noted and app is not None and updated.get("card_id"):
        try:
            target = _topic_context(app, ctx, updated["topic_id"], updated["chat_id"])
            card = "updated" if app.cards.set_record_activity(target, updated, STALE_NOTE) else "unconfirmed"
        except Exception as exc:  # noqa: BLE001 - the record already says it; the card is best effort
            card = type(exc).__name__
    gateway.runtime.log(f"stale job closed job=#{updated.get('job_id')} was=waiting_user card={card}")
    return [f"job #{updated.get('job_id')} waiting_user"]


def _close_launch(gateway, ctx, topic_id, chat_id, keys, undelivered=frozenset()):
    """A topic whose messages all waited a week for 开始任务: close its launch form, as the
    workspace manager's 结束 does, and replace the card with the note."""
    def waiting():
        return {r["key"] for _, r in directory_store(ctx.state_dir / "jobs").query(topic_id=topic_id, chat_id=chat_id)
                if r.get("status") == "waiting_workspace"}

    if not waiting() <= set(keys):
        return []  # A newer message waits on the same card: the topic is in use.
    forms = []
    for path in sorted((ctx.state_dir / "launch-forms").glob("*.json")):
        try:
            form = read_json(path)
        except (OSError, ValueError):
            continue
        if form.get("topic_id") == topic_id and form.get("chat_id") == chat_id:
            if form.get("status") == WORKTREE_STATUS:
                return []  # 开始任务 was clicked and its worktree is being created.
            if form.get("status") in OPEN_FORMS:
                forms.append((path, form))
    closed = []
    for path, form in forms:
        app = gateway.apps.get(form.get("harness_id") or "")
        if app is None:
            continue
        target = _topic_context(app, ctx, topic_id, chat_id)
        # The order a 开始任务 click takes, so the two never interleave.
        with resource_lock(LAUNCH_FORM_LOCK, path), topic_lock(target):
            record = read_json(path)
            jobs = waiting()
            if record.get("status") not in OPEN_FORMS or not jobs <= set(keys):
                continue  # Started meanwhile, or a newer message waits on this card.
            close_launch_form(target, path, record, STALE_NOTE, STALE_NOTE)
            updated = bool(record.get("card_id")) and replace_form_card(
                target, path, record, record, notice_card(STALE_NOTE, "已自动关闭"), gateway.topics.messenger, "stale-launch")
        gateway.runtime.log(f"stale launch closed jobs={len(jobs)} card={'updated' if updated else 'unchanged'}")
        closed.append(f"launch card of {len(jobs)} waiting job(s)")
    if forms:
        return closed
    # No open form (never delivered, or 开始任务 marked it done and is submitting these messages):
    # the records alone, under the topic's lock as that click submits them, so none it queues closes.
    history = ctx.state_dir / "topics" / str(topic_id or "") / "history.jsonl"
    with topic_lock(SimpleNamespace(history_path=history)):
        if not waiting() <= set(keys):
            return closed  # A newer message waits meanwhile.
        for key in keys:
            # Picked by the 1-day rule (stale_records), or marked by publish_launch_cards.
            note = UNDELIVERED_LAUNCH_NOTE if key in undelivered or (read_job_record(
                job_path(ctx.state_dir, key)) or {}).get("launch_delivery_error") else STALE_NOTE
            record = None if _running(gateway, ctx, key) else transition_job_record(
                ctx.state_dir, key, {"waiting_workspace"}, status="cancelled",
                status_message=note, stale_closed_at=utc_now_iso(), never_started=True)
            if record is not None:
                gateway.runtime.log(f"stale job closed job=#{record.get('job_id')} was=waiting_workspace card=none")
                closed.append(f"job #{record.get('job_id')} waiting_workspace")
    return closed


ZOMBIE_SETTLED_STATUSES = frozenset({"waiting_user", "cancelled", "done", "failed", "interrupted"})
ZOMBIE_DEFAULT_OLDER_THAN_HOURS = 18.0


def _zombie_age_hours(record: dict, now: float) -> float:
    begun = run_start(timings_of(record))
    if begun is None:
        begun = epoch_seconds(record.get("created_at"))
    if begun is None:
        return 0.0
    return max(0.0, (now - begun) / 3600.0)


def _is_waiting_settlement(record: dict) -> bool:
    if str(record.get("execution_status") or "") == "waiting_user":
        return True
    return bool(record.get("delivery_ok")) and bool(record.get("question_delivery_ok"))


def scan_zombie_jobs(
    state_dir: Path,
    *,
    now: float | None = None,
    older_than_hours: float = ZOMBIE_DEFAULT_OLDER_THAN_HOURS,
    job_ids: set[int] | None = None,
    check_runner: bool = True,
) -> list[dict]:
    """Read-only scan for historical stranded waiting-user running zombies and settled records with dirty runtime fields.
    Used by the one-off cleanup CLI ``scripts/cleanup_w50_zombie_jobs.py`` (dry-run by default)."""
    now = time.time() if now is None else float(now)
    root = jobs_dir(Path(state_dir))
    if not root.is_dir():
        return []
    found = []
    for path in sorted(root.glob("*.json")):
        record = read_job_record(path)
        if not isinstance(record, dict):
            continue
        raw_id = record.get("job_id")
        try:
            jid = int(raw_id) if raw_id is not None else None
        except (TypeError, ValueError):
            jid = None
        if job_ids is not None and jid not in job_ids:
            continue
        key = str(record.get("key") or path.stem)
        status = str(record.get("status") or "")
        age_h = round(_zombie_age_hours(record, now), 2)
        if status in RUNNING:
            if not _is_waiting_settlement(record) or age_h < float(older_than_hours):
                continue
            alive = bool(runner_alive(run_dir(Path(state_dir), key))) if check_runner else False
            if alive:
                continue  # Never touch a genuinely live runner process.
            target_status = "waiting_user" if status == "running" else ("done" if record.get("delivery_ok") else "cancelled")
            found.append({
                "kind": "stranded_running",
                "key": key,
                "job_id": jid,
                "topic_id": str(record.get("topic_id") or ""),
                "status": status,
                "target_status": target_status,
                "execution_status": str(record.get("execution_status") or ""),
                "age_hours": age_h,
                "process_alive": record.get("process_alive"),
                "command_since": record.get("command_since"),
                "runner_alive": False,
            })
        elif status in ZOMBIE_SETTLED_STATUSES:
            if record.get("process_alive") is not True and record.get("command_since") is None:
                continue
            found.append({
                "kind": "dirty_settled",
                "key": key,
                "job_id": jid,
                "topic_id": str(record.get("topic_id") or ""),
                "status": status,
                "target_status": status,
                "execution_status": str(record.get("execution_status") or ""),
                "age_hours": age_h,
                "process_alive": record.get("process_alive"),
                "command_since": record.get("command_since"),
                "runner_alive": False,
            })
    found.sort(key=lambda row: (0 if row["kind"] == "stranded_running" else 1, -row["age_hours"], row["job_id"] or 0))
    return found


def _clear_dirty_settled_in_place(state_dir: Path, key: str, expected_status: str, now_iso: str) -> dict | None:
    """Clear stale process_alive/command_since on a settled record without bumping updated_at."""
    path = job_path(Path(state_dir), key)
    with resource_lock("record", path.absolute()):
        current = read_job_record(path)
        if not isinstance(current, dict) or str(current.get("status") or "") != expected_status:
            return None
        if current.get("process_alive") is not True and current.get("command_since") is None:
            return None
        updated = {
            **current,
            "process_alive": False,
            "command_since": None,
            "zombie_cleaned_at": now_iso,
            "revision": int(current.get("revision") or 0) + 1,
        }
        write_private_text(path, json.dumps(updated, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        return updated


def apply_zombie_cleanup(
    state_dir: Path,
    candidates: list[dict],
    *,
    now_iso: str | None = None,
    check_runner: bool = True,
) -> dict:
    """Apply one-off cleanup to ``candidates`` safely under per-record locks along legal JOB_TRANSITIONS."""
    stamp = now_iso or utc_now_iso()
    cleaned_running, cleaned_dirty, skipped = [], [], []
    root = Path(state_dir)
    for item in candidates:
        key, kind = str(item["key"]), str(item["kind"])
        if kind == "stranded_running":
            if check_runner and runner_alive(run_dir(root, key)):
                skipped.append({"key": key, "reason": "runner_became_alive"})
                continue
            target = str(item["target_status"])
            note = (
                "历史滞留等待态已由 W50 一次性清理脚本收敛"
                if target == "waiting_user"
                else "历史取消竞态滞留记录已由 W50 一次性清理脚本收敛"
            )
            updated = transition_job_record(
                root, key, {str(item["status"])},
                status=target, status_message=note,
                process_alive=False, command_since=None, zombie_cleaned_at=stamp,
            )
            if updated is not None:
                cleaned_running.append(key)
            else:
                skipped.append({"key": key, "reason": "state_changed"})
        elif kind == "dirty_settled":
            if _clear_dirty_settled_in_place(root, key, str(item["status"]), stamp) is not None:
                cleaned_dirty.append(key)
            else:
                skipped.append({"key": key, "reason": "already_clean_or_changed"})
    return {
        "applied": True,
        "cleaned_stranded_running": cleaned_running,
        "cleaned_dirty_settled": cleaned_dirty,
        "skipped": skipped,
        "cleaned_at": stamp,
    }


def reap_orphan_running(
    state_dir: Path,
    *,
    active_keys: set[str] | frozenset[str] = frozenset(),
    min_age_seconds: float = 120.0,
    now: float | None = None,
) -> list[str]:
    """Runtime self-heal for orphaned RUNNING jobs whose runner process exited without watcher settlement.
    Only touches jobs absent from ``active_keys``, with no live runner, no ``done.json``, and stale beyond
    ``min_age_seconds``. Safe under per-record locks along legal JOB_TRANSITIONS."""
    now_ts = time.time() if now is None else float(now)
    root = Path(state_dir)
    jdir = jobs_dir(root)
    if not jdir.is_dir():
        return []
    reaped: list[str] = []
    for path in sorted(jdir.glob("*.json")):
        record = read_job_record(path)
        if not isinstance(record, dict):
            continue
        status = str(record.get("status") or "")
        if status not in RUNNING:
            continue
        key = str(record.get("key") or path.stem)
        if not key or key in active_keys:
            continue
        rdir = run_dir(root, key)
        if runner_alive(rdir) or (rdir / "done.json").exists():
            continue
        updated = epoch_seconds(record.get("updated_at")) or epoch_seconds(record.get("created_at")) or now_ts
        if (now_ts - updated) < float(min_age_seconds):
            continue
        updated_row = transition_job_record(
            root,
            key,
            {status},
            status="interrupted",
            interrupted_at=utc_now_iso(),
            status_message="任务执行进程已退出且未回写终态，系统已自动收敛为中断，可直接点「检查并继续」。",
            process_alive=False,
            command_since=None,
        )
        if updated_row is not None:
            reaped.append(key)
    return reaped
