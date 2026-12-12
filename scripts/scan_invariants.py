#!/usr/bin/env python3
"""Read-only architectural invariant scanner for a Covey state directory.

Strictly read-only: opens state files in read mode without taking write locks,
never modifies any file, and never prints credentials, private chat content,
prompts, replies, or full local paths.

Usage:
    python3 -B scripts/scan_invariants.py --state-dir /path/to/state
    python3 -B scripts/scan_invariants.py --state-dir /path/to/state --include-archive --json out.json --markdown out.md
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from covey.core.state import epoch_seconds
from covey.core.statuses import (
    ENDED,
    NOT_ENDED,
    OPEN_QUESTIONS,
    RETRY_AHEAD_STATES,
    RETRY_PENDING_STATES,
    retry_pending,
)

RECEIPT_ENDS = frozenset({"done", "failed", "cancelled", "interrupted"})
PROJECT_ACTIVE_STATES = frozenset({"active", "paused"})
PROJECT_ENDED_STATES = frozenset({"done", "cancelled"})


def _safe_read_json(path: Path) -> tuple[dict | None, str]:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None, "not_dict"
        return data, ""
    except OSError as exc:
        return None, f"os_error:{type(exc).__name__}"
    except ValueError as exc:
        return None, f"json_error:{type(exc).__name__}"


def _short_id(value, size: int = 12) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= size:
        return text
    return text[:size] + "…"


def _file_age(path: Path, now: float) -> float:
    try:
        return max(0.0, now - path.stat().st_mtime)
    except OSError:
        return 0.0


def _timestamp(value) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    parsed = epoch_seconds(value)
    return float(parsed) if parsed is not None else 0.0


def _record_age(record: dict, fallback_path: Path, now: float) -> float:
    ts = _timestamp(record.get("updated_at"))
    if ts > 0:
        return max(0.0, now - ts)
    return _file_age(fallback_path, now)


def _iter_json_files(directory: Path):
    if not directory.is_dir():
        return
    with os.scandir(directory) as entries:
        for entry in entries:
            if entry.is_file() and entry.name.endswith(".json") and not entry.name.startswith("."):
                yield Path(entry.path)


def _load_jobs(state_dir: Path, include_archive: bool, parse_errors: Counter) -> tuple[dict[str, tuple[dict, Path, bool]], set[str]]:
    jobs: dict[str, tuple[dict, Path, bool]] = {}
    slugs: set[str] = set()
    jobs_dir = state_dir / "jobs"
    for path in _iter_json_files(jobs_dir):
        data, err = _safe_read_json(path)
        if err:
            parse_errors[f"jobs:{err}"] += 1
            continue
        key = str(data.get("key") or path.stem)
        jobs[key] = (data, path, False)
        slugs.add(path.stem)
    if include_archive:
        archive_dir = jobs_dir / "archive"
        if archive_dir.is_dir():
            with os.scandir(archive_dir) as months:
                for month in months:
                    if not month.is_dir():
                        continue
                    for path in _iter_json_files(Path(month.path)):
                        data, err = _safe_read_json(path)
                        if err:
                            parse_errors[f"jobs_archive:{err}"] += 1
                            continue
                        key = str(data.get("key") or path.stem)
                        if key not in jobs:
                            jobs[key] = (data, path, True)
    return jobs, slugs


def _load_questions(state_dir: Path, parse_errors: Counter) -> list[tuple[dict, Path]]:
    out = []
    for path in _iter_json_files(state_dir / "questions"):
        data, err = _safe_read_json(path)
        if err:
            parse_errors[f"questions:{err}"] += 1
            continue
        out.append((data, path))
    return out


def _load_projects(state_dir: Path, parse_errors: Counter) -> list[tuple[dict, Path]]:
    out = []
    for path in _iter_json_files(state_dir / "projects"):
        data, err = _safe_read_json(path)
        if err:
            parse_errors[f"projects:{err}"] += 1
            continue
        out.append((data, path))
    return out


def _load_inbox_matches(project_dir: Path, parse_errors: Counter) -> tuple[set[str], set[str], set[tuple[str, str]]]:
    """Return (receipt_ids, job_keys, (thread_id, '#job_id') pairs) found in a project's inbox."""
    receipt_ids: set[str] = set()
    job_keys: set[str] = set()
    thread_job_tags: set[tuple[str, str]] = set()
    inbox_dir = project_dir / "inbox"
    for path in _iter_json_files(inbox_dir):
        receipt_ids.add(path.stem)
        data, err = _safe_read_json(path)
        if err:
            parse_errors[f"project_inbox:{err}"] += 1
            continue
        rid = str(data.get("id") or "")
        if rid:
            receipt_ids.add(rid)
        job_val = str(data.get("job") or "")
        if job_val:
            job_keys.add(job_val)
        if data.get("kind") == "thread_end":
            thread = str(data.get("thread") or "")
            text = str(data.get("text") or "")
            if thread and "#" in text:
                for token in text.split():
                    if token.startswith("#") and token[1:].isdigit():
                        thread_job_tags.add((thread, token))
    return receipt_ids, job_keys, thread_job_tags


def _topic_meta(state_dir: Path, topic_id: str, cache: dict[str, dict | None]) -> dict:
    if topic_id not in cache:
        path = state_dir / "topics" / topic_id / "topic.json"
        if path.is_file():
            data, _ = _safe_read_json(path)
            cache[topic_id] = data
        else:
            cache[topic_id] = None
    return cache[topic_id] or {}


def _is_own_delivery(record: dict) -> bool:
    source = record.get("turn_source")
    if isinstance(source, dict) and str(source.get("kind") or "") == "ask":
        return False
    return True


def _is_quiet_revisit(record: dict) -> bool:
    cp_unchanged = record.get("revisit_unchanged")
    if cp_unchanged is True:
        return True
    msg = str(record.get("message_id") or "")
    source = record.get("turn_source")
    is_wake = (isinstance(source, dict) and source.get("kind") == "bridge_wake") or msg.startswith("revisit-")
    status_msg = str(record.get("status_message") or "")
    return is_wake and ("没有变化" in status_msg or "无变化" in status_msg)


def _member_joined_at(proj: dict, topic_id: str) -> float:
    joined = proj.get("joined")
    if isinstance(joined, dict) and topic_id in joined:
        return _timestamp(joined.get(topic_id))
    threads = proj.get("threads")
    if isinstance(threads, dict):
        meta = threads.get(topic_id)
        if isinstance(meta, dict):
            return _timestamp(meta.get("joined_at"))
    return _timestamp(proj.get("created_at"))


def scan_state_dir(
    state_dir: Path,
    include_archive: bool = False,
    now: float | None = None,
    stale_seconds: int = 300,
    sample_limit: int = 10,
) -> dict:
    """Scan ``state_dir`` read-only and return structured counts and redacted samples by category."""
    state_dir = Path(state_dir)
    clock = time.time() if now is None else float(now)
    parse_errors: Counter = Counter()

    jobs, live_slugs = _load_jobs(state_dir, include_archive, parse_errors)
    questions = _load_questions(state_dir, parse_errors)
    projects = _load_projects(state_dir, parse_errors)
    queued_files = list(_iter_json_files(state_dir / "queued"))
    turn_end_files = list(_iter_json_files(state_dir / "turn-ends"))

    jobs_by_slug = {path.stem: (data, path, archived) for data, path, archived in jobs.values()}
    jobs_by_topic: dict[str, list[tuple[str, dict, Path, bool]]] = {}
    for key, (data, path, archived) in jobs.items():
        tid = str(data.get("topic_id") or "")
        if tid:
            jobs_by_topic.setdefault(tid, []).append((key, data, path, archived))

    turn_end_slugs = {path.stem for path in turn_end_files}
    queued_slugs = {path.stem for path in queued_files}

    # Index questions by job_key for waiting_user checks.
    open_or_aside_by_job: dict[str, list[dict]] = {}
    for q, _ in questions:
        q_status = str(q.get("status") or "")
        q_job_key = str(q.get("job_key") or "")
        if q_job_key and q_status in (OPEN_QUESTIONS | {"set_aside"}):
            open_or_aside_by_job.setdefault(q_job_key, []).append(q)

    # Index projects by lead_topic_id for ended-project open-question checks.
    project_by_lead: dict[str, dict] = {}
    for proj, _ in projects:
        lead_tid = str(proj.get("lead_topic_id") or "")
        if lead_tid:
            project_by_lead[lead_tid] = proj

    categories = (
        "terminal_state_inconsistency",
        "retry_state_conflict",
        "missing_project_end_receipt",
        "ended_topic_open_question",
        "queue_job_mismatch",
        "waiting_user_without_question",
    )
    counts = {cat: Counter() for cat in categories}
    samples: dict[str, list[dict]] = {cat: [] for cat in categories}
    observations: Counter = Counter()

    def add(category: str, sub_kind: str, sample: dict) -> None:
        counts[category][sub_kind] += 1
        bucket = samples[category]
        if len(bucket) < sample_limit:
            bucket.append({"sub_kind": sub_kind, **sample})

    # 1 & 2 & 5(job side) & 6: scan jobs.
    status_dist: Counter = Counter()
    for key, (job, path, archived) in jobs.items():
        status = str(job.get("status") or "")
        status_dist[status] += 1
        job_id = job.get("job_id")
        topic_short = _short_id(job.get("topic_id"))
        key_short = _short_id(key, 18)
        slug = path.stem
        age = _record_age(job, path, clock)

        # Category 1: terminal state rewritten / field inconsistencies.
        if status == "continued" and not job.get("resumed_by"):
            add("terminal_state_inconsistency", "continued_missing_resumed_by",
                {"job_id": job_id, "key": key_short, "topic": topic_short, "archived": archived})

        if job.get("policy_guard_finalized"):
            broken = []
            if status != "cancelled":
                broken.append(f"status={status}")
            if job.get("execution_status") != "cancelled":
                broken.append(f"execution_status={job.get('execution_status')}")
            if job.get("native_resume_allowed") is not False:
                broken.append("native_resume_allowed!=False")
            if job.get("verified_reply_authorized") is not False:
                broken.append("verified_reply_authorized!=False")
            if job.get("verified_reply_state") != "revoked":
                broken.append(f"verified_reply_state={job.get('verified_reply_state')}")
            if job.get("auto_retry_state") in RETRY_AHEAD_STATES:
                broken.append(f"auto_retry_state={job.get('auto_retry_state')}")
            if broken:
                add("terminal_state_inconsistency", "policy_guard_invariant_broken",
                    {"job_id": job_id, "key": key_short, "topic": topic_short, "detail": ",".join(broken)})

        if status == "done" and job.get("delivery_ok") is False:
            add("terminal_state_inconsistency", "done_with_delivery_failed",
                {"job_id": job_id, "key": key_short, "topic": topic_short, "archived": archived})

        exec_status = str(job.get("execution_status") or "")
        if (
            status in ("failed", "interrupted")
            and exec_status == "done"
            and job.get("delivery_ok") is True
            and bool(job.get("final_text"))
        ):
            add("terminal_state_inconsistency", "failed_or_interrupted_with_done_delivery_ok",
                {"job_id": job_id, "key": key_short, "topic": topic_short,
                 "status": status, "execution_status": exec_status, "archived": archived})

        if (
            status == "cancelled"
            and exec_status not in ("", "cancelled")
            and job.get("delivery_ok") is True
        ):
            add("terminal_state_inconsistency", "cancelled_with_conflicting_delivery_ok",
                {"job_id": job_id, "key": key_short, "topic": topic_short,
                 "execution_status": exec_status, "archived": archived})

        if status == "interrupted" and (
            job.get("question_delivery_ok") is False or bool(job.get("checkpoint_question_error"))
        ):
            add("terminal_state_inconsistency", "interrupted_with_question_delivery_error",
                {"job_id": job_id, "key": key_short, "topic": topic_short, "archived": archived})

        if status == "done" and bool(job.get("interrupted_by")):
            add("terminal_state_inconsistency", "done_with_interrupted_by",
                {"job_id": job_id, "key": key_short, "topic": topic_short,
                 "detail": str(job.get("interrupted_by")), "archived": archived})

        # Category 2: auto_retry_state vs policy_retry_state conflicts.
        auto_state = job.get("auto_retry_state")
        policy_state = job.get("policy_retry_state")
        retried_by = job.get("retried_by")

        if auto_state in RETRY_AHEAD_STATES and policy_state in RETRY_AHEAD_STATES:
            add("retry_state_conflict", "dual_retry_active",
                {"job_id": job_id, "key": key_short, "topic": topic_short,
                 "auto_retry_state": auto_state, "policy_retry_state": policy_state})

        policy_locked = bool(job.get("policy_stop")) or bool(job.get("policy_guard_finalized"))
        if policy_locked and auto_state in RETRY_AHEAD_STATES:
            add("retry_state_conflict", "policy_stop_with_active_auto_retry",
                {"job_id": job_id, "key": key_short, "topic": topic_short, "auto_retry_state": auto_state})

        if retried_by and (auto_state in RETRY_PENDING_STATES or policy_state in RETRY_PENDING_STATES):
            add("retry_state_conflict", "retried_by_with_pending_retry",
                {"job_id": job_id, "key": key_short, "topic": topic_short,
                 "auto_retry_state": auto_state, "policy_retry_state": policy_state})

        if status in NOT_ENDED and (auto_state is not None or policy_state is not None):
            add("retry_state_conflict", "non_ended_with_retry_state",
                {"job_id": job_id, "key": key_short, "topic": topic_short, "status": status,
                 "auto_retry_state": auto_state, "policy_retry_state": policy_state})

        if (auto_state == "queued" or policy_state == "queued") and not retried_by:
            add("retry_state_conflict", "queued_retry_missing_target",
                {"job_id": job_id, "key": key_short, "topic": topic_short,
                 "auto_retry_state": auto_state, "policy_retry_state": policy_state})

        if (auto_state == "submitting" or policy_state == "submitting") and age > stale_seconds:
            add("retry_state_conflict", "stuck_submitting_retry",
                {"job_id": job_id, "key": key_short, "topic": topic_short,
                 "auto_retry_state": auto_state, "policy_retry_state": policy_state, "age_s": int(age)})

        # Category 5 (job side): live jobs vs queued/runs/turn-ends.
        if not archived:
            run_dir = state_dir / "runs" / slug
            if status == "queued" and age > stale_seconds and slug not in queued_slugs and not (run_dir / "runner.json").is_file():
                add("queue_job_mismatch", "queued_job_missing_file",
                    {"job_id": job_id, "key": key_short, "topic": topic_short, "age_s": int(age)})
            elif status in ("running", "cancel_requested"):
                exited = (run_dir / "done.json").is_file() or (run_dir / "exit.json").is_file()
                if exited and slug not in turn_end_slugs and age > stale_seconds:
                    add("queue_job_mismatch", "running_job_already_exited",
                        {"job_id": job_id, "key": key_short, "topic": topic_short, "status": status, "age_s": int(age)})
                elif not exited and not (run_dir / "runner.json").is_file() and age > stale_seconds:
                    add("queue_job_mismatch", "running_job_missing_runner",
                        {"job_id": job_id, "key": key_short, "topic": topic_short, "status": status, "age_s": int(age)})

            # Category 6: waiting_user without any open/set_aside question record.
            if status == "waiting_user" and key not in open_or_aside_by_job:
                if not job.get("checkpoint_question_registration_pending"):
                    sub = (
                        "waiting_user_deferred_no_question"
                        if job.get("checkpoint_question_deferred")
                        else "waiting_user_no_question_record"
                    )
                    add("waiting_user_without_question", sub,
                        {"job_id": job_id, "key": key_short, "topic": topic_short, "age_s": int(age)})

    # Category 5 (queue & turn-end files side).
    for qpath in queued_files:
        slug = qpath.stem
        found = jobs_by_slug.get(slug)
        if found is None:
            add("queue_job_mismatch", "queued_file_job_missing", {"slug": _short_id(slug, 24)})
        else:
            job, _, _ = found
            if job.get("status") != "queued":
                add("queue_job_mismatch", "queued_file_status_not_queued",
                    {"job_id": job.get("job_id"), "slug": _short_id(slug, 24), "status": job.get("status")})

    for tpath in turn_end_files:
        age = _file_age(tpath, clock)
        if age > stale_seconds:
            slug = tpath.stem
            found = jobs_by_slug.get(slug)
            rdir = state_dir / "runs" / slug
            still_running = (
                found is not None
                and str(found[0].get("status") or "") in NOT_ENDED - {"waiting_user", "waiting_workspace"}
                and (rdir / "runner.json").exists()
                and not (rdir / "exit.json").exists()
            )
            if not still_running:
                add("queue_job_mismatch", "stale_turn_end_file",
                    {"slug": _short_id(slug, 24), "age_s": int(age)})

    # Category 4: open questions under ended job / frozen topic / ended project lead.
    topic_cache: dict[str, dict | None] = {}
    q_status_dist: Counter = Counter()
    for q, qpath in questions:
        q_status = str(q.get("status") or "")
        q_status_dist[q_status] += 1
        token = _short_id(q.get("token") or qpath.stem, 16)
        q_job_key = str(q.get("job_key") or "")
        q_topic = str(q.get("topic_id") or "")
        found_job = jobs.get(q_job_key) if q_job_key else None

        if q_status == "set_aside":
            if found_job is not None and str(found_job[0].get("status") or "") in ENDED:
                observations["set_aside_on_ended_job"] += 1
            continue

        if q_status not in OPEN_QUESTIONS:
            continue

        if q_job_key and found_job is None:
            add("ended_topic_open_question", "open_question_orphan_job",
                {"token": token, "q_status": q_status, "topic": _short_id(q_topic), "job_key": _short_id(q_job_key, 18)})
        elif found_job is not None and str(found_job[0].get("status") or "") in ENDED:
            add("ended_topic_open_question", "open_question_on_ended_job",
                {"token": token, "q_status": q_status, "job_status": found_job[0].get("status"),
                 "job_id": found_job[0].get("job_id"), "topic": _short_id(q_topic)})

        if q_topic:
            tmeta = _topic_meta(state_dir, q_topic, topic_cache)
            topic_closed = bool(tmeta.get("frozen")) or bool(tmeta.get("archived"))
            if topic_closed:
                add("ended_topic_open_question", "open_question_on_frozen_topic",
                    {"token": token, "q_status": q_status, "topic": _short_id(q_topic)})
            lead_proj = project_by_lead.get(q_topic)
            if lead_proj is not None and str(lead_proj.get("state") or "") in PROJECT_ENDED_STATES:
                add("ended_topic_open_question", "open_question_on_ended_project_lead",
                    {"token": token, "q_status": q_status, "project": _short_id(lead_proj.get("id")),
                     "project_state": lead_proj.get("state")})

    # Category 3: ended member jobs missing project thread_end receipt.
    project_state_dist: Counter = Counter()
    for proj, proj_path in projects:
        pid = str(proj.get("id") or proj_path.stem)
        pstate = str(proj.get("state") or "")
        project_state_dist[pstate] += 1
        threads = proj.get("threads")
        if isinstance(threads, dict):
            thread_ids = [str(tid) for tid in threads.keys() if isinstance(tid, str)]
        elif isinstance(threads, list):
            thread_ids = [str(tid) for tid in threads if isinstance(tid, str)]
        else:
            thread_ids = []
        lead_tid = str(proj.get("lead_topic_id") or "")
        member_ids = [tid for tid in thread_ids if tid and tid != lead_tid]
        if not member_ids:
            continue

        token_jobs = set(str(k) for k in (proj.get("token_jobs") or ()) if k)
        raw_held = proj.get("retry_held")
        if isinstance(raw_held, dict):
            retry_held = set(str(k) for k in raw_held.keys() if k)
        elif isinstance(raw_held, list):
            retry_held = {str(item.get("key") or "") for item in raw_held if isinstance(item, dict) and item.get("key")}
        else:
            retry_held = set()
        receipt_ids, receipt_jobs, thread_tags = _load_inbox_matches(state_dir / "projects" / pid, parse_errors)

        for tid in member_ids:
            joined_at = _member_joined_at(proj, tid)
            for key, job, jpath, archived in jobs_by_topic.get(tid, ()):
                if archived:
                    continue
                status = str(job.get("status") or "")
                if status not in RECEIPT_ENDS:
                    continue
                if bool(job.get("never_started")) or bool(job.get("merged_into_job_id")):
                    continue
                if not _is_own_delivery(job) or _is_quiet_revisit(job):
                    continue
                if jpath.stem in turn_end_slugs:
                    continue
                ended_at = _timestamp(job.get("updated_at")) or _timestamp(job.get("created_at"))
                if joined_at > 0 and ended_at > 0 and ended_at < joined_at:
                    continue

                job_id = job.get("job_id")
                end_receipt_id = "end-" + hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16]
                has_receipt = (
                    end_receipt_id in receipt_ids
                    or key in receipt_jobs
                    or (job_id is not None and (tid, f"#{job_id}") in thread_tags)
                )
                if has_receipt:
                    continue

                if key in retry_held:
                    if retry_pending(job, include_queued=True):
                        observations["retry_held_active_ok"] += 1
                    else:
                        add("missing_project_end_receipt", "retry_held_orphaned",
                            {"project": _short_id(pid), "project_state": pstate, "topic": _short_id(tid),
                             "job_id": job_id, "status": status})
                    continue

                if pstate in PROJECT_ACTIVE_STATES:
                    sub = (
                        "counted_without_receipt_active_project"
                        if key in token_jobs
                        else "uncounted_without_receipt_active_project"
                    )
                    add("missing_project_end_receipt", sub,
                        {"project": _short_id(pid), "project_state": pstate, "topic": _short_id(tid),
                         "job_id": job_id, "status": status})
                else:
                    observations["ended_project_member_without_receipt"] += 1

    totals = {cat: sum(counts[cat].values()) for cat in categories}
    return {
        "scanned_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock)),
        "include_archive": include_archive,
        "stale_seconds": stale_seconds,
        "inventory": {
            "jobs_scanned": len(jobs),
            "live_jobs": len(live_slugs),
            "archived_jobs": len(jobs) - len(live_slugs),
            "questions_scanned": len(questions),
            "projects_scanned": len(projects),
            "queued_files": len(queued_files),
            "turn_end_files": len(turn_end_files),
            "job_statuses": dict(sorted(status_dist.items())),
            "question_statuses": dict(sorted(q_status_dist.items())),
            "project_states": dict(sorted(project_state_dist.items())),
            "parse_errors": dict(sorted(parse_errors.items())),
        },
        "total_violations": sum(totals.values()),
        "category_totals": totals,
        "counts": {cat: dict(sorted(counts[cat].items())) for cat in categories},
        "observations": dict(sorted(observations.items())),
        "samples": samples,
    }


CATEGORY_TITLES = {
    "terminal_state_inconsistency": "已结束状态被改写 / 终态字段冲突",
    "retry_state_conflict": "自动重试与策略重试状态冲突",
    "missing_project_end_receipt": "有终态却缺专项结束回执（活跃/暂停专项）",
    "ended_topic_open_question": "已结束话题 / 任务 / 专项下仍挂活跃问题卡",
    "queue_job_mismatch": "队列 / 运行态与任务状态错位",
    "waiting_user_without_question": "waiting_user 悬空（无对应活跃/暂置问题卡）",
}


def format_markdown(report: dict) -> str:
    inv = report["inventory"]
    lines = [
        "# Covey 状态盘只读不变量基线扫描报告",
        "",
        f"- 扫描时间（UTC）：`{report['scanned_at']}`",
        f"- 包含归档任务：`{report['include_archive']}`；滞留判定阈值：`{report['stale_seconds']}s`",
        f"- 实体规模：任务 `{inv['jobs_scanned']}`（热目录 `{inv['live_jobs']}`，归档 `{inv['archived_jobs']}`）、问题卡 `{inv['questions_scanned']}`、专项 `{inv['projects_scanned']}`、排队快照 `{inv['queued_files']}`、待收尾标记 `{inv['turn_end_files']}`",
        f"- **总计违规数：`{report['total_violations']}`**",
        "",
        "## 一、六大类不变量汇总",
        "",
        "| 类别 | 中文说明 | 违规总数 | 细分项 |",
        "| --- | --- | ---: | --- |",
    ]
    for cat, title in CATEGORY_TITLES.items():
        total = report["category_totals"][cat]
        sub = report["counts"][cat]
        detail = "；".join(f"`{k}`={v}" for k, v in sub.items()) if sub else "无"
        lines.append(f"| `{cat}` | {title} | {total} | {detail} |")

    lines.extend(["", "## 二、辅助观察项（不计入强违规）", ""])
    if report["observations"]:
        for k, v in report["observations"].items():
            lines.append(f"- `{k}`：`{v}`")
    else:
        lines.append("- 无")

    lines.extend(["", "## 三、实体状态分布", ""])
    lines.append("- 任务状态：" + "、".join(f"`{k}`={v}" for k, v in inv["job_statuses"].items()))
    lines.append("- 问题卡状态：" + "、".join(f"`{k}`={v}" for k, v in inv["question_statuses"].items()))
    lines.append("- 专项状态：" + "、".join(f"`{k}`={v}" for k, v in inv["project_states"].items()))
    if inv["parse_errors"]:
        lines.append("- 读取/解析异常：" + "、".join(f"`{k}`={v}" for k, v in inv["parse_errors"].items()))

    lines.extend(["", "## 四、脱敏样本抽样（每类最多若干条，不含任何正文或凭据）", ""])
    for cat, title in CATEGORY_TITLES.items():
        bucket = report["samples"].get(cat) or []
        if not bucket:
            continue
        lines.append(f"### {title}（`{cat}`，共 {report['category_totals'][cat]} 条，展示前 {len(bucket)} 条）")
        lines.append("")
        for item in bucket:
            pairs = ", ".join(f"{k}={v}" for k, v in item.items())
            lines.append(f"- `{pairs}`")
        lines.append("")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only architectural invariant scanner for a Covey state directory.")
    parser.add_argument("--state-dir", required=True, help="Path to the Covey state directory to scan read-only.")
    parser.add_argument("--include-archive", action="store_true", help="Also scan jobs/archive/<YYYY-MM>/*.json.")
    parser.add_argument("--stale-seconds", type=int, default=300, help="Threshold in seconds for stuck mid-states.")
    parser.add_argument("--sample", type=int, default=10, help="Max redacted samples kept per category.")
    parser.add_argument("--json", dest="json_out", default="", help="Optional path to write JSON report.")
    parser.add_argument("--markdown", dest="md_out", default="", help="Optional path to write Markdown report.")
    parser.add_argument("--fail-on-violations", action="store_true", help="Exit with code 1 if violations > 0.")
    args = parser.parse_args(argv)

    state_dir = Path(args.state_dir)
    if not state_dir.is_dir():
        print(f"error: state directory not found: {state_dir}", file=sys.stderr)
        return 2

    report = scan_state_dir(
        state_dir,
        include_archive=args.include_archive,
        stale_seconds=args.stale_seconds,
        sample_limit=args.sample,
    )
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md = format_markdown(report)
    if args.md_out:
        out = Path(args.md_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding="utf-8")
    if not args.json_out and not args.md_out:
        print(md)
    else:
        print(f"scanned jobs={report['inventory']['jobs_scanned']} questions={report['inventory']['questions_scanned']} "
              f"projects={report['inventory']['projects_scanned']} violations={report['total_violations']}")
    if args.fail_on_violations and report["total_violations"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
