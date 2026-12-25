"""Compacting a resumed Claude Code session before a turn: ``/compact`` in a claude process of its own,
then the turn as usual (``backends/claude/runtime.py``).

A turn compacts first when the Bridge asks (``compact_first``: the butler's context passed its threshold) or
when the session's context at the end of its last turn reached ``compact_between_turns`` tokens. Claude
Code's own compaction near the model's window still happens within a turn; this one runs only between
turns, after the previous task ended. It never fails the turn: without a compaction the turn runs on the
session as it was. Claude Code 2.1.310 answers ``/compact`` over stream-json with ``status: compacting``,
a ``compact_boundary`` (``pre_tokens``, ``post_tokens``) and a result with ``local_command: compact``
and no text; the session keeps its ID. ``options["compact_instructions"]`` (the butler's, app/butler.py)
follows the command as Claude Code's ``/compact <instructions>``: what the summary keeps and how long it runs.
``compact_only`` (backends/claude/runtime.py) is the same compaction with no turn after it and nothing on a card: the
butler's while it is idle (app/idle_compaction.py, through the backend's ``compact_session``).

A compaction that failed (``RETRIED``: Claude Code reported it failed, as with 2.1.332's ``summarization produced
empty response``; it ended without a boundary; its process ended or broke) runs once more in a new process before the
turn goes on without it: the failure is occasional, and the next turn would ask again only after this one ran on the
whole context. One past ``COMPACT_SECONDS`` is not tried again.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import subprocess
import time
import uuid

from covey.backends.claude.events import compacted_sizes
from covey.core.harness import JobCancelled
from covey.core.state import write_private_text
from covey.backends.claude.sessions import ClaudeSessionStore, claude_projects_root
from covey.backends.claude.transcript import json_row
from covey.core.process import device_of
from covey.core.steps import Steps
from covey.core.text import short_count

COMMAND = "/compact"
STEP = "compact-before-turn"
# A 1M-token session's summary is one long model request; past this the turn runs on the session as it is.
COMPACT_SECONDS = 20 * 60
EXIT_SECONDS = 15  # For the CLI to write the session and exit once its input closed, before it is stopped.
ATTEMPTS = 2  # The first and one more when it failed in a way worth retrying (``RETRIED``).
TIMED_OUT = "超过 20 分钟仍未完成"
EXITED = "Claude Code 进程提前结束"
FAILED = "Claude Code 报告压缩失败"
BROKE = "Claude Code 进程出错"
NOT_COMPACTED = "Claude Code 没有压缩"
RETRIED = frozenset({EXITED, FAILED, BROKE, NOT_COMPACTED})
TAIL_BYTES = 1 << 20
TAIL_LIMIT = 64 << 20
USAGE_FIELDS = (("inputTokens", "input_tokens"), ("cacheReadInputTokens", "cache_read_input_tokens"),
                ("cacheCreationInputTokens", "cache_creation_input_tokens"), ("outputTokens", "output_tokens"))


def row_context(row):
    """The context a transcript row tells of, or None: a main-session request's input and output, or the
    summary a compaction left (Claude Code's ``postTokens``, without the system prompt and tools)."""
    if row.get("isSidechain"):
        return None
    if row.get("type") == "system" and row.get("subtype") == "compact_boundary":
        meta = row.get("compactMetadata") if isinstance(row.get("compactMetadata"), dict) else {}
        after = meta.get("postTokens")
        return after if type(after) is int and after >= 0 else 0
    message = row.get("message") if row.get("type") == "assistant" else None
    usage = message.get("usage") if isinstance(message, dict) else None
    if not isinstance(usage, dict):
        return None
    counts = [usage.get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
    if not all(type(value) is int and value >= 0 for value in counts):
        return None
    output = usage.get("output_tokens")
    return sum(counts) + (output if type(output) is int and output >= 0 else 0)


def session_context(path):
    """The session's context when its transcript ends: the last row that tells of one, read from the end
    (at most ``TAIL_LIMIT`` bytes); None when none does."""
    size = path.stat().st_size
    window = TAIL_BYTES
    with path.open("rb") as handle:
        while True:
            start = max(0, size - window)
            handle.seek(start)
            lines = handle.read(size - start).split(b"\n")
            if start:
                lines = lines[1:]  # Cut mid-row.
            for line in reversed(lines):
                if b'"assistant"' not in line and b'"compact_boundary"' not in line:
                    continue
                row = json_row(line)
                tokens = row_context(row) if row is not None else None
                if tokens is not None:
                    return tokens
            if not start or window >= TAIL_LIMIT:
                return None
            window *= 4


def reason(ctx, session_id, env):
    """(trigger, context tokens or None) when this turn compacts its session first: ``manual`` when the
    Bridge asked, ``threshold`` when the context reached ``compact_between_turns``; else None."""
    manual, threshold = ctx.options.get("compact_first"), ctx.options.get("compact_between_turns")
    # A turn after ↩️ 回退 resumes at the kept entry in its one process; the next turn compacts.
    if not session_id or not (manual or threshold) or ctx.options.get("resume_at"):
        return None
    try:
        path = ClaudeSessionStore(claude_projects_root(env)).locate(ctx.workdir, session_id)
        tokens = session_context(path) if path else None
    except (OSError, ValueError):
        tokens = None
    if manual:
        return "manual", tokens
    if tokens is not None and tokens >= threshold:
        return "threshold", tokens
    return None


def command(ctx):
    """``/compact``, followed by the instructions the Bridge gave for the summary, if any (on one line)."""
    instructions = ctx.options.get("compact_instructions")
    text = " ".join(instructions.split()) if isinstance(instructions, str) else ""
    return f"{COMMAND} {text}" if text else COMMAND


def lead(trigger, tokens, threshold):
    """Why the turn compacts, before the sizes."""
    if trigger == "manual":
        return "按任务卡上的安排"
    return f"上一轮结束时上下文 {short_count(tokens)} token，超过 {short_count(threshold)}"


def request_usage(row):
    """What the compaction's model request used, from its result row (its usage fields are zero)."""
    models = row.get("model_usage_since_last_result") or row.get("modelUsage")
    totals = {}
    for entry in (models.values() if isinstance(models, dict) else ()):
        for native, field in USAGE_FIELDS:
            value = entry.get(native) if isinstance(entry, dict) else None
            if type(value) is int and value >= 0:
                totals[field] = totals.get(field, 0) + value
    return totals if "output_tokens" in totals else None


def save_compaction(request, trigger, reason, started, *, meta=None, controls=(), attempt=None, timings=()):
    """Write only numeric measurements and locally assigned labels, never CLI text."""
    run_id = getattr(request.inputs, "run_id", "")
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", run_id):
        return
    model = request.context.model
    data = {"trigger": trigger, "reason": reason, "elapsed_ms": max(0, round((time.monotonic() - started) * 1000)),
            "route_hash": hashlib.sha256(model.encode()).hexdigest()[:16] if model else "",
            "control_types": sorted(set(controls) & {"can_use_tool", "hook_callback", "other"})}
    if attempt is not None:
        data["attempt"] = attempt
    samples = [
        {key: value for key, value in sample.items()
         if key in ("first_byte_ms", "cli_attempt", "http_status") and type(value) is int and 0 <= value <= 10**9}
        for sample in timings
    ]
    if any(samples):
        data["cli_timings"] = [sample for sample in samples if sample]
    if isinstance(meta, dict):
        cli_trigger = meta.get("trigger")
        if cli_trigger in ("manual", "auto"):
            data["cli_trigger"] = cli_trigger
        for key in ("pre_tokens", "post_tokens", "duration_ms"):
            value = meta.get(key)
            if type(value) is int and 0 <= value <= 10**9:
                data[key] = value
    path = request.context.state_dir / "claude-diagnostics" / (
        f"{run_id}.compact-{trigger}-{time.monotonic_ns()}.json")
    with contextlib.suppress(OSError):
        write_private_text(path, json.dumps(data))


def reply_to_compact_control(process, row):
    request_id = row.get("request_id")
    request = row.get("request")
    if not isinstance(request_id, str) or not request_id or not isinstance(request, dict):
        raise ValueError("Invalid Claude compaction control request")
    subtype = request.get("subtype")
    response = {"request_id": request_id, "subtype": "error", "error": "Unsupported during compaction"}
    if subtype == "can_use_tool":
        response = {"request_id": request_id, "subtype": "success", "response": {
            "behavior": "deny", "message": "Tools are unavailable during compaction."}}
    process.send({"type": "control_response", "response": response})
    return subtype if subtype in ("can_use_tool", "hook_callback") else "other"


def compact_once(request, spawn, usage, attempt=1):
    """One ``/compact`` of ``request.session_id`` in a claude process of its own: (``compact_boundary``
    metadata, None) when it compacted, else (None, why not). A stop or the task's deadline raises."""
    ctx, session_id = request.context, request.session_id
    meta = outcome = process = None
    started = time.monotonic()
    controls = set()
    try:
        process = spawn()
        process.initialize()
        input_id = str(uuid.uuid4())
        process.send({"type": "user", "uuid": input_id, "session_id": session_id, "parent_tool_use_id": None,
                      "message": {"role": "user", "content": [{"type": "text", "text": command(ctx)}]}})
        deadline = time.monotonic() + COMPACT_SECONDS
        while True:
            if time.monotonic() >= deadline:
                outcome = TIMED_OUT
                break
            row = process.receive()
            if row is None:
                continue
            if row.get("type") in {"bridge_error", "bridge_eof"}:
                outcome = EXITED
                break
            if row.get("type") == "control_request":
                controls.add(reply_to_compact_control(process, row))
                continue
            if row.get("session_id") not in (None, session_id) or row.get("parent_tool_use_id") is not None:
                continue
            if row.get("type") == "system" and row.get("subtype") == "compact_boundary":
                meta = row.get("compact_metadata") if isinstance(row.get("compact_metadata"), dict) else {}
            elif row.get("type") == "result":
                counts = request_usage(row)
                if counts:
                    usage.update("compact:" + input_id, counts, time.time(), context=False)
                if row.get("is_error") or row.get("subtype") != "success":
                    outcome = FAILED
                break
        if outcome is None:
            # The CLI ends once its input closes; the session file is complete only then, not at the result.
            process.end_input()
            settle = time.monotonic() + EXIT_SECONDS
            while time.monotonic() < settle:
                row = process.receive()
                if row is not None and row.get("type") in {"bridge_error", "bridge_eof"}:
                    break
    except JobCancelled:
        outcome = "cancelled"
        raise
    except subprocess.TimeoutExpired:
        outcome = "task_deadline"
        raise
    except (OSError, RuntimeError, ValueError):
        outcome = BROKE
    finally:
        if process is not None:
            process.close()
        request.observers.process(None)
        if outcome is None and meta is None:
            outcome = NOT_COMPACTED
        save_compaction(request, "before-turn", {
            None: "completed", TIMED_OUT: "timeout", EXITED: "exited", FAILED: "cli_failed",
            BROKE: "transport_error", NOT_COMPACTED: "missing_boundary",
            "cancelled": "cancelled", "task_deadline": "task_deadline",
        }[outcome], started, meta=meta, controls=controls, attempt=attempt,
                        timings=[sample for _, sample in getattr(process, "compact_timings", ())])
    return (meta, None) if outcome is None else (None, outcome)


def compact_before_turn(request, env, spawn, emit, flush, usage):
    """Compact ``request.session_id`` first when ``reason`` says so; whether it was compacted. ``spawn``
    starts the claude process (``ClaudeProcess`` over ``stream_argv`` for the session), once per attempt
    (``compact_once``; a failure in ``RETRIED`` is tried once more). Its step shows on the card; its model
    requests count in ``usage`` (the turn's). A stop or the task's deadline raises as in the turn itself."""
    ctx, session_id = request.context, request.session_id
    if device_of(ctx):
        return False  # The session file is on the device; ``reason`` would read this machine's and find none to compact.
    why = reason(ctx, session_id, env)
    if why is None:
        return False
    trigger, tokens = why
    said = ctx.options.get("compact_why")  # The Bridge's own words for why it asked (app/compaction.py turn_context).
    head = said if trigger == "manual" and isinstance(said, str) and said else lead(
        trigger, tokens, ctx.options.get("compact_between_turns"))
    steps = Steps(emit)
    steps.put({"public_progress": True, "id": STEP, "name": "context_compaction", "status": "running",
               "detail": head + (f" · 压缩前上下文 {short_count(tokens)} token" if trigger == "manual" and tokens else ""),
               "started_at": time.time()})
    flush()
    failures = []
    for attempt in range(1, ATTEMPTS + 1):
        meta, outcome = compact_once(request, spawn, usage, attempt)
        if outcome is None:
            break
        failures.append(outcome)
        if outcome not in RETRIED or attempt == ATTEMPTS:
            break
        steps.update(STEP, detail=f"{head} · 第一次没压成（{outcome}），再试一次")
        flush()
    done = meta is not None
    if done:
        tail = compacted_sizes(meta) + (f" · 第一次没压成（{failures[0]}），再试一次压成了" if failures else "")
    elif len(failures) > 1:
        tail = (f"{failures[0]}，再试一次也没压成" + ("" if failures[-1] == failures[0] else f"（{failures[-1]}）")
                + "，本轮按原上下文继续")
    else:
        tail = failures[0] + "，本轮按原上下文继续"
    steps.finish(STEP, done, time.time(), detail=head + " · " + tail)
    flush()
    return done
