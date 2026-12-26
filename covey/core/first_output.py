"""Pre-first-output silence tracking, anti-false-positive guards and early-warning diagnosis for a running turn."""
from __future__ import annotations

import time

from covey.core import env as cenv
from covey.core.failure import BROKE, OWN, clock as failure_clock
from covey.core.metrics import run_start, timings_of
from covey.core.progress import minutes_words
from covey.core.text import safe_text
from covey.core.trace import BRIDGE_NOTE

WAIT = "model_wait"  # Optional job record field: what the turn waits on before its first output (None once answered).
ALERT = "first_output_alert"  # Optional job record field: structured record once early-warning silence fires.
ALERT_ENV = "COVEY_FIRST_OUTPUT_ALERT_MINUTES"
ALERT_MINUTES = 15
ALERT_RANGE = (1, 1440)
SILENT_SECONDS = 180  # Diagnostic silence window (3 minutes) before first output.
LEAD_SECONDS = 60  # Advance margin so periodic persistence does not miss SILENT_SECONDS.
REASON_CHARS = 200
SEEN_SECONDS = 1800

# Pre-first-output wait stages: (short label, user-facing diagnostic sentence, whether a route switch could help).
# ``preparing`` and ``thinking`` are never switchable; ``thinking`` never triggers a silent-hang early alert.
WORDS = {
    "preparing": ("还在准备环境", "还在准备运行环境，没有把请求发给模型", False),
    "queued": ("在排队等空位", "在排队等这条线路的空位", True),
    "retrying": ("上游报错，重试中", "上游在报错，正在自动重试", True),
    "starting": ("后端还在启动", "后端程序还在启动，没有发出模型请求", True),
    "waiting": ("线路一直没返回", "请求已经发出，这条线路一直没有返回内容", True),
    "thinking": ("模型在思考，还没输出", "模型已经在思考，还没有输出文字", False),
}

# Stages eligible for a pre-first-output silent-hang early reminder: excludes ``thinking`` (model is actively
# reasoning) and ``retrying`` (the status line already displays explicit upstream retry progress).
ALERT_STAGES = frozenset({"preparing", "queued", "starting", "waiting"})

# Route-level errors from availability observations that help explain why a route is silent (never policy refusals
# or user cancellations).
ROUTE_ERRORS = frozenset({
    "rate_limited",
    "quota_exhausted",
    "server_fault",
    "model_unavailable",
    "authentication_error",
    "region_blocked",
    "remote_relay_transient",
    "remote_relay_rate_limited",
    "timeout",
    "transport_error",
})

_RETRY_STEP_ID = "backend-retry"


def alert_seconds(environ=None) -> int:
    """COVEY_FIRST_OUTPUT_ALERT_MINUTES (default 15, valid 1..1440) in seconds."""
    raw = str(cenv.get(ALERT_ENV, "", environ) or "").strip()
    try:
        minutes = int(raw)
    except ValueError:
        minutes = ALERT_MINUTES
    if not ALERT_RANGE[0] <= minutes <= ALERT_RANGE[1]:
        minutes = ALERT_MINUTES
    return minutes * 60


def is_retry_note(kind, data) -> bool:
    """Whether a structured backend event is an upstream retry progress_note rather than real first output."""
    return kind == "progress_note" and isinstance(data, dict) and isinstance(data.get("retry"), dict)


def _positive_number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value > 0 else None


def _seconds(value) -> int:
    """Convert epoch milliseconds (as backend_retry/backend_queue store) to positive int seconds."""
    num = _positive_number(value)
    return int(num / 1000) if num is not None else 0


def _trace_parts(trace):
    if trace is None:
        return {}, {}, {}, None, None
    if isinstance(trace, dict):
        return (
            trace.get("steps") or {},
            trace.get("agents") or {},
            trace.get("children") or {},
            trace.get("output_tokens"),
            trace.get("ttft_seconds"),
        )
    return (
        getattr(trace, "steps", None) or {},
        getattr(trace, "agents", None) or {},
        getattr(trace, "children", None) or {},
        getattr(trace, "output_tokens", None),
        getattr(trace, "ttft_seconds", None),
    )


def _has_real_trace_activity(trace) -> bool:
    """Whether ``trace`` shows real model output, tool calls or sub-tasks (ignoring BRIDGE_NOTE and retry notes)."""
    if trace is None:
        return False
    steps, agents, children, output_tokens, ttft_seconds = _trace_parts(trace)
    if isinstance(output_tokens, int) and not isinstance(output_tokens, bool) and output_tokens > 0:
        return True
    if _positive_number(ttft_seconds) is not None:
        return True
    if isinstance(agents, dict) and agents:
        return True
    if isinstance(children, dict) and children:
        return True
    if isinstance(steps, dict):
        for key, step in steps.items():
            if not isinstance(step, dict):
                continue
            if step.get("title") == BRIDGE_NOTE:
                continue
            if str(key or "") == _RETRY_STEP_ID or step.get("retry"):
                continue
            if step.get("status") == "note" and str(step.get("title") or "").endswith(("重试", "繁忙记录")):
                continue
            return True
    return False


def answered(job) -> bool:
    """Whether ``job`` has already produced any real first output, reasoning, tool call or native question."""
    timings = getattr(job, "timings", None) or {}
    if isinstance(timings, dict) and "first_output" in timings:
        return True
    if getattr(job, "native_question_active", False):
        return True
    monitor = getattr(job, "activity_monitor", None)
    if monitor is not None and (getattr(monitor, "output_at", None) is not None
                                or getattr(monitor, "reasoning_at", None) is not None):
        return True
    if _has_real_trace_activity(getattr(job, "tool_trace", None)):
        return True
    return False


def wait_of(
    job,
    *,
    output_at=None,
    reasoning_at=None,
    requested_at=None,
    starting: str = "",
    now=None,
    command_since=None,
) -> dict | None:
    """What ``job`` is waiting on before its first output, or None once output/tools/question/command appeared.

    Enforces all anti-false-positive boundaries:
    1. ``first_output`` in timings -> None
    2. streamed ``output_at`` -> None
    3. active native question or running command -> None
    4. real trace activity (tool steps, sub-agents, output tokens, TTFT) -> None
    5. ``reasoning_at`` -> ``thinking`` (never switchable, never early-hang alert)
    6. no ``backend_started`` yet -> ``preparing``
    7. active ``backend_retry`` -> ``retrying``
    8. active ``backend_queue`` -> ``queued``
    9. ``starting`` without ``requested_at`` -> ``starting``
    10. fallback -> ``waiting``
    """
    timings = getattr(job, "timings", None)
    timings = timings if isinstance(timings, dict) else {}
    if "first_output" in timings or output_at is not None:
        return None
    if getattr(job, "native_question_active", False) or command_since is not None:
        return None
    if _has_real_trace_activity(getattr(job, "tool_trace", None)):
        return None
    if reasoning_at is not None:
        return {"stage": "thinking", "since": int(reasoning_at)}
    started = run_start(timings)
    begun = int(started) if started is not None else (int(now) if _positive_number(now) is not None else 0)
    if "backend_started" not in timings:
        return {"stage": "preparing", "since": begun}
    retry = getattr(job, "backend_retry", None)
    if isinstance(retry, dict) and retry:
        out = {
            "stage": "retrying",
            "since": _seconds(retry.get("since")) or begun,
            "attempt": int(retry.get("attempt") or 0),
        }
        reason = safe_text(str(retry.get("reason") or ""), REASON_CHARS).strip()
        if reason:
            out["reason"] = reason
        return out
    queued = getattr(job, "backend_queue", None)
    if isinstance(queued, dict) and queued:
        out = {
            "stage": "queued",
            "since": _seconds(queued.get("since")) or begun,
        }
        ahead = queued.get("ahead")
        if type(ahead) is int and ahead > 0:
            out["ahead"] = ahead
        return out
    if starting and requested_at is None:
        return {"stage": "starting", "since": begun}
    return {"stage": "waiting", "since": int(requested_at or begun)}


def early_alert(
    wait,
    *,
    elapsed: float = 0.0,
    now: float | None = None,
    alert_after: int | None = None,
    finished: bool = False,
    waiting: bool = False,
    native_question_active: bool = False,
    has_command: bool = False,
    retry=None,
) -> dict | None:
    """Return a structured pre-first-output early-warning payload when silent past ``alert_after``, else None.

    Returns no per-second changing fields so persistence and status lines stay quiet between transitions.
    Never fires for ``thinking``, ``retrying``, finished turns, waiting-for-user turns, active native questions
    or running commands.
    """
    if (finished or waiting or native_question_active or has_command or bool(retry)
            or not isinstance(wait, dict)):
        return None
    stage = str(wait.get("stage") or "")
    if stage not in ALERT_STAGES or stage not in WORDS:
        return None
    threshold = alert_seconds() if alert_after is None else max(1, int(alert_after))
    now_val = time.time() if now is None else float(now)
    since = _positive_number(wait.get("since"))
    silent_for = max(0.0, now_val - since) if since is not None else max(0.0, float(elapsed or 0.0))
    if silent_for < threshold:
        return None
    label, words, switchable = WORDS[stage]
    return {
        "stage": stage,
        "since": int(since) if since is not None else int(max(0.0, now_val - silent_for)),
        "label": label,
        "words": words,
        "switchable": switchable,
        "threshold_seconds": threshold,
    }


def alert_words(alert) -> str:
    """One-line Chinese early reminder for a pre-first-output silent turn."""
    if not isinstance(alert, dict):
        return ""
    threshold = max(60, int(alert.get("threshold_seconds") or alert_seconds()))
    label = str(alert.get("label") or "")
    words = str(alert.get("words") or "")
    head = f"已超过 {minutes_words(threshold)}未收到首个输出"
    if label and words:
        return f"{head}（{label}）：{words}；如非预期可查看诊断或停止本轮。"
    if words:
        return f"{head}：{words}；如非预期可查看诊断或停止本轮。"
    return f"{head}；如非预期可查看诊断或停止本轮。"


def _error_words(code: str) -> str:
    own = OWN.get(code)
    if isinstance(own, tuple) and own:
        return str(own[0])
    return str(BROKE.get(code) or code)


def last_error(observations, backend: str, model: str, now: float) -> dict | None:
    """Latest route-level error for ``(backend, model)`` within SEEN_SECONDS, else None."""
    latest = None
    for row in observations or ():
        if not isinstance(row, dict):
            continue
        if str(row.get("backend") or "") != backend or str(row.get("model") or "") != model:
            continue
        checked = _positive_number(row.get("checked_at"))
        if checked is None:
            continue
        if latest is None or checked >= latest[0]:
            latest = (checked, row)
    if latest is None:
        return None
    checked, row = latest
    code = str(row.get("error") or "").strip()
    if code not in ROUTE_ERRORS or now - checked > SEEN_SECONDS:
        return None
    return {"code": code, "at": int(checked)}


def silence(
    record,
    *,
    answered: bool = False,
    activity_at=None,
    observations=(),
    now: float | None = None,
    threshold: int = SILENT_SECONDS,
    lead: int = LEAD_SECONDS,
) -> dict | None:
    """Read-side pre-first-output silence view from a job record, or None when not silent.

    Contains no per-second fields so callers never churn on wall-clock ticks.
    """
    if answered or not isinstance(record, dict) or record.get("status") != "running":
        return None
    if record.get("process_alive") is False or record.get("command_since") is not None:
        return None
    wait = record.get(WAIT)
    if not isinstance(wait, dict):
        return None
    stage = str(wait.get("stage") or "")
    if stage not in WORDS:
        return None
    timings = timings_of(record)
    if "first_output" in timings:
        return None
    wait_since = _positive_number(wait.get("since"))
    since = _positive_number(activity_at) or _positive_number(run_start(timings)) or wait_since
    if stage in ("retrying", "queued") and wait_since is not None:
        since = min(since, wait_since) if since is not None else wait_since
    if since is None:
        return None
    now_val = time.time() if now is None else float(now)
    if now_val - since < max(0, int(threshold) - int(lead)):
        return None
    label, words, switchable = WORDS[stage]
    out = {
        "job_id": record.get("job_id"),
        "since": int(since),
        "stage": stage,
        "label": label,
        "words": words,
        "switchable": switchable,
    }
    if stage == "retrying":
        attempt = int(wait.get("attempt") or 0)
        detail = f"已重试 {attempt} 次" if attempt > 0 else "正在重试"
        reason = str(wait.get("reason") or "").strip()
        if reason:
            detail += f"，上游返回：{safe_text(reason, REASON_CHARS)}"
        out["detail"] = detail
    elif stage == "queued":
        ahead = wait.get("ahead")
        if type(ahead) is int and ahead > 0:
            out["detail"] = f"前面还有 {ahead} 个"
    error = last_error(observations, str(record.get("harness_id") or ""), str(record.get("model") or ""), now_val)
    if error is not None:
        out["code"] = error["code"]
        out["code_words"] = _error_words(error["code"])
        out["code_at"] = failure_clock(error["at"])
    return out


def diagnostic_line(record) -> str:
    """Short Chinese line for diagnostic summaries (app/diag_summary.py), '' when not applicable."""
    if not isinstance(record, dict):
        return ""
    alert = record.get(ALERT)
    wait = record.get(WAIT)
    source = alert if isinstance(alert, dict) else (wait if isinstance(wait, dict) else None)
    if not isinstance(source, dict):
        return ""
    stage = str(source.get("stage") or "")
    info = WORDS.get(stage)
    if info is None:
        return ""
    label = str(source.get("label") or info[0])
    parts = [f"{label}（{stage}）"]
    if isinstance(alert, dict):
        mins = max(1, int(alert.get("threshold_seconds") or alert_seconds()) // 60)
        parts.append(f"已触发 {mins} 分钟首包前静默早提醒")
    elif stage == "retrying" and int(source.get("attempt") or 0) > 0:
        parts.append(f"已重试 {int(source['attempt'])} 次")
    return "首包等待：" + "，".join(parts)
