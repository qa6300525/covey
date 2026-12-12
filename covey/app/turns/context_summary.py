"""Capture a finished turn's estimated context breakdown into its job record (worker side).

Runs once at the end of a turn on the machine that holds the native transcript so ``web_collect`` never scans multi-MB
session JSONL logs inside its hot sync loop.
"""
from __future__ import annotations

import re
from pathlib import Path

from covey.core import context_breakdown
from covey.core.jobs import job_key, job_path, read_job_record, upsert_job_record

_SAFE_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def transcript_path(store, workdir: str | Path, session_id: str) -> Path | None:
    """Locate the native JSONL transcript of ``session_id`` through the Harness's session ``store``."""
    if store is None or not isinstance(session_id, str) or not _SAFE_SESSION_ID.fullmatch(session_id):
        return None
    for attr in ("log_transcript", "locate", "transcript"):
        finder = getattr(store, attr, None)
        if callable(finder):
            if attr == "locate" and not workdir:
                return None
            return finder(Path(workdir) if workdir else Path("."), session_id)
    return None


def settle(ctx, job, harness, log) -> None:
    """Persist ``context_breakdown`` onto ``job``'s record once its turn ends; logs and moves on if unreadable."""
    if getattr(ctx, "device", ""):
        return  # Remote device transcripts stay on the device; avoid reading wrong local paths.
    harness_id = str(getattr(job, "result_backend", "") or getattr(getattr(harness, "spec", None), "name", "") or "")
    if harness_id not in context_breakdown.PARSERS:
        return
    try:
        key = job_key(job.message_id, job.job_id)
        record = read_job_record(job_path(ctx.state_dir, key)) or {}
        total = getattr(getattr(job, "tool_trace", None), "context_tokens", None) or record.get("context_tokens")
        session_id = str(getattr(job, "session_id", "") or record.get("session_id") or "")
        if type(total) is not int or total <= 0 or not session_id:
            return
        path = transcript_path(getattr(harness, "store", None), getattr(ctx, "workdir", ""), session_id)
        if path is None:
            return
        rules_tokens = int(getattr(job, "covey_rules_tokens", 0) or 0)
        rules_in_chat = bool(getattr(job, "covey_rules_in_chat", False))
        found = context_breakdown.from_transcript(
            harness_id, path, total_tokens=total, rules_tokens=rules_tokens, rules_in_chat=rules_in_chat,
        )
        if found:
            upsert_job_record(ctx.state_dir, key, context_breakdown=found)
    except Exception as exc:  # noqa: BLE001 - breakdown is advisory telemetry and must never fail turn delivery
        log(f"context breakdown of job #{job.job_id} skipped: {type(exc).__name__}")
