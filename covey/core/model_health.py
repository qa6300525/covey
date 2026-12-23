"""Per-model runtime health observations and circuit-breaker cooldowns under <state>/backend-health/."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from covey.core.result import ERROR_CODES
from covey.core.roster import HARNESSES
from covey.core import gateways
from covey.core.state import read_json, write_json

# Cooldown durations (seconds) by canonical failure code.
COOLDOWN_SECONDS = {
    "rate_limited": 300,
    "server_fault": 180,
    "workspace_routing_timeout": 180,
    "timeout": 120,
    "model_unavailable": 300,
    "quota_exhausted": 1800,
    "model_blocked": 3600,
    "authentication_error": 1800,
    "region_blocked": 3600,
}

# Failure codes that indicate the model/route itself is currently unavailable and justify failover.
FAILOVER_CODES = frozenset(COOLDOWN_SECONDS)

# Live retry observations that trigger cooldown even before the backend exits.
DEGRADED_COOLDOWN_RETRIES = 2
DEGRADED_RECENT_SECONDS = 120
HEALTHY_RECENT_SECONDS = 900
MAX_RESET_COOLDOWN = 7 * 86400  # Honor weekly/multi-day upstream quota resets (up to 7 days).

ERROR_LABELS = {
    "rate_limited": "上游限流",
    "server_fault": "服务故障",
    "workspace_routing_timeout": "路由超时",
    "timeout": "执行超时",
    "model_unavailable": "模型不可用",
    "quota_exhausted": "额度耗尽",
    "model_blocked": "账号受限",
    "authentication_error": "登录失效",
    "region_blocked": "地区不支持",
}

_AGY_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})


def normalize_model_key(backend: str, model: str) -> str:
    """Normalize backend-specific effort suffixes (e.g. agy ``gemini-4-neon-high`` -> ``gemini-4-neon``)."""
    text = str(model or "").strip()
    if backend == "agy" and text:
        base, sep, suffix = text.rpartition("-")
        if sep and base and suffix.lower() in _AGY_EFFORTS:
            return base
    return text


def _raw_health_path(state_dir, backend: str, model: str) -> Path:
    digest = hashlib.sha256(str(model or "").encode("utf-8")).hexdigest()[:16]
    return Path(state_dir) / "backend-health" / f"{backend}-{digest}.json"


def health_path(state_dir, backend: str, model: str) -> Path:
    """Path of the health observation file for ``(backend, model)`` under ``<state>/backend-health/``."""
    return _raw_health_path(state_dir, backend, normalize_model_key(backend, model))


def _read_existing(path: Path) -> dict:
    try:
        row = read_json(path)
        return row if isinstance(row, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def cooldown_duration(error: str, *, reset_at: float | None = None, now: float | None = None) -> float:
    """Cooldown duration in seconds for ``error``, honoring a bounded ``reset_at`` when given."""
    base = float(COOLDOWN_SECONDS.get(error, 0))
    if not base:
        return 0.0
    now = time.time() if now is None else now
    if isinstance(reset_at, (int, float)) and not isinstance(reset_at, bool):
        delta = float(reset_at) - now
        if 0 < delta <= MAX_RESET_COOLDOWN:
            return delta
    return base


def observe(
    state_dir,
    backend: str,
    model: str,
    *,
    status: str,
    error: str = "",
    cooldown: bool | None = None,
    reset_at: float | None = None,
    retries: int = 0,
    preserve_cooldown: bool = False,
    now: float | None = None,
) -> dict:
    """Record a runtime health observation for ``(backend, model)``.

    - ``status == "responded"`` clears any active cooldown.
    - ``status == "failed"`` with an availability error sets ``cooldown_until`` unless ``cooldown is False``.
    - ``status == "degraded"`` records in-flight retries and enters cooldown once ``retries >= DEGRADED_COOLDOWN_RETRIES``.
    - When ``preserve_cooldown`` is True (e.g. owner cancelled a job that was stuck retrying), an existing active
      cooldown or recent degraded error is preserved instead of being overwritten by ``cancelled``.
    """
    now = time.time() if now is None else now
    model_str = normalize_model_key(backend, str(model or ""))
    canonical_error = error if error in ERROR_CODES else ("process_exit" if error else "")
    path = health_path(state_dir, backend, model_str)
    existing = _read_existing(path)

    if preserve_cooldown and canonical_error == "cancelled":
        prev_until = float(existing.get("cooldown_until") or 0)
        prev_checked = float(existing.get("checked_at") or 0)
        prev_error = str(existing.get("error") or "")
        if prev_until > now and prev_error in FAILOVER_CODES:
            return existing
        if existing.get("status") == "degraded" and prev_error in FAILOVER_CODES and 0 <= now - prev_checked <= DEGRADED_RECENT_SECONDS:
            # The user cancelled a task that was actively stuck retrying a failing model: promote to cooldown.
            until = now + cooldown_duration(prev_error, now=now)
            row = {
                "backend": backend,
                "model": model_str,
                "checked_at": now,
                "status": "failed",
                "error": prev_error,
                "cooldown_until": until,
                "retries": int(existing.get("retries") or 1),
                "scope": "cancelled_while_retrying; circuit_breaker",
            }
            write_json(path, row)
            return row

    if status == "responded":
        row = {
            "backend": backend,
            "model": model_str,
            "checked_at": now,
            "status": "responded",
            "error": "",
            "cooldown_until": 0.0,
            "retries": 0,
            "scope": "last_task_observation; not an active availability probe",
        }
        write_json(path, row)
        return row

    should_cool = cooldown
    if should_cool is None:
        if status == "failed":
            should_cool = canonical_error in FAILOVER_CODES
        elif status == "degraded":
            should_cool = canonical_error in FAILOVER_CODES and int(retries or 0) >= DEGRADED_COOLDOWN_RETRIES
        else:
            should_cool = False

    until = 0.0
    if should_cool and canonical_error in FAILOVER_CODES:
        dur = cooldown_duration(canonical_error, reset_at=reset_at, now=now)
        # First transient authentication_error right after a healthy response (e.g. proxy OAuth timeout)
        # uses a short 120s cooldown instead of poisoning the entire backend for 1800s.
        if (
            canonical_error == "authentication_error"
            and existing.get("status") == "responded"
            and 0 <= (now - float(existing.get("checked_at") or 0)) <= HEALTHY_RECENT_SECONDS
        ):
            dur = min(dur, 120.0)
        until = now + dur
    elif status == "degraded":
        prev_until = float(existing.get("cooldown_until") or 0)
        if prev_until > now:
            until = prev_until

    row = {
        "backend": backend,
        "model": model_str,
        "checked_at": now,
        "status": status,
        "error": canonical_error,
        "cooldown_until": until,
        "retries": int(retries or 0),
        "scope": "live_retry_observation" if status == "degraded" else "last_task_observation; not an active availability probe",
    }
    write_json(path, row)
    return row


def evaluate(row: dict, now: float | None = None) -> dict:
    """Enrich a raw observation row with derived ``age_seconds``, ``stale``, ``cooldown_remaining`` and ``health_state``."""
    now = time.time() if now is None else now
    checked = float(row.get("checked_at") or 0)
    age = max(0, round(now - checked))
    error = str(row.get("error") or "")
    status = str(row.get("status") or "")
    until = float(row.get("cooldown_until") or 0)
    # Backwards compatibility for legacy files written before cooldown_until existed.
    if until <= 0 and status == "failed" and error in FAILOVER_CODES:
        until = checked + cooldown_duration(error, now=checked)
    remaining = max(0, int(round(until - now))) if until > now else 0
    if remaining > 0:
        health_state = "cooldown"
    elif status == "degraded" and age <= DEGRADED_RECENT_SECONDS:
        health_state = "degraded"
    elif status == "responded":
        health_state = "healthy"
    elif status == "failed" and error in FAILOVER_CODES:
        health_state = "half_open"
    else:
        health_state = "unknown"
    return {
        **row,
        "age_seconds": age,
        "stale": age > HEALTHY_RECENT_SECONDS,
        "cooldown_remaining": remaining,
        "health_state": health_state,
    }


BACKEND_WIDE_ERRORS = frozenset({"region_blocked", "authentication_error"})


def _provider_scope(backend: str, model: str) -> str:
    """Isolate gateway/provider auth & region cooldowns from the Harness's native account."""
    gw = gateways.for_model(backend, model)
    if gw is not None:
        return "gateway:" + gw.name
    return "native"


def _backend_wide_cooldown(state_dir, backend: str, now: float, *, scope: str | None = None) -> dict | None:
    """Latest active provider-scoped backend-wide cooldown (``region_blocked`` / ``authentication_error``)
    when no newer healthy observation in the same scope supersedes it."""
    rows = [
        r for r in snapshot(state_dir, now=now)
        if r.get("backend") == backend and (scope is None or _provider_scope(backend, str(r.get("model") or "")) == scope)
    ]
    if not rows:
        return None
    latest_ok = max((float(r.get("checked_at") or 0) for r in rows if r.get("status") == "responded"), default=0.0)
    blocked = [
        r for r in rows
        if r.get("health_state") == "cooldown"
        and r.get("error") in BACKEND_WIDE_ERRORS
        and float(r.get("checked_at") or 0) > latest_ok
    ]
    if not blocked:
        return None
    return max(blocked, key=lambda r: float(r.get("cooldown_until") or 0))


_backend_region_cooldown = _backend_wide_cooldown


def model_state(state_dir, backend: str, model: str, now: float | None = None) -> dict:
    """Current evaluated health state for ``(backend, model)``."""
    now = time.time() if now is None else now
    raw_model = str(model or "")
    norm_model = normalize_model_key(backend, raw_model)
    scope = _provider_scope(backend, raw_model)
    row = _read_existing(health_path(state_dir, backend, norm_model))
    if not (row and "checked_at" in row) and norm_model != raw_model:
        row = _read_existing(_raw_health_path(state_dir, backend, raw_model))
    if row and "checked_at" in row:
        info = evaluate(row, now=now)
        if info.get("health_state") == "cooldown":
            if info.get("error") in BACKEND_WIDE_ERRORS:
                wide = _backend_wide_cooldown(state_dir, backend, now, scope=scope)
                if wide is None:
                    return {**info, "cooldown_remaining": 0, "health_state": "half_open"}
                if float(wide.get("cooldown_until") or 0) > float(info.get("cooldown_until") or 0):
                    return {**wide, "model": str(model or "")}
            return info
        # A newer healthy observation on this model itself supersedes an older backend-wide cooldown.
        if info.get("status") == "responded":
            wide = _backend_wide_cooldown(state_dir, backend, now, scope=scope)
            if wide and float(wide.get("checked_at") or 0) > float(info.get("checked_at") or 0):
                return {**wide, "model": str(model or "")}
            return info
        wide = _backend_wide_cooldown(state_dir, backend, now, scope=scope)
        if wide is not None:
            return {**wide, "model": str(model or "")}
        return info
    wide = _backend_wide_cooldown(state_dir, backend, now, scope=scope)
    if wide is not None:
        return {**wide, "model": str(model or "")}
    return {"backend": backend, "model": str(model or ""), "health_state": "unknown", "cooldown_remaining": 0, "error": ""}


def is_cooling_down(state_dir, backend: str, model: str, now: float | None = None) -> tuple[bool, dict]:
    """Return ``(True, state)`` when ``(backend, model)`` is in active circuit-breaker cooldown."""
    info = model_state(state_dir, backend, model, now=now)
    return info.get("health_state") == "cooldown", info


def clear_unavailable_if_listed(state_dir, backend: str, listed_models, now: float | None = None) -> int:
    """Clear active ``model_unavailable`` cooldowns for ``backend`` models that reappeared in the refreshed catalog."""
    now = time.time() if now is None else now
    folder = Path(state_dir) / "backend-health"
    if not folder.is_dir():
        return 0
    listed_norm = {normalize_model_key(backend, str(m or "")) for m in (listed_models or ()) if str(m or "").strip()}
    if not listed_norm:
        return 0
    cleared = 0
    for path in folder.glob(f"{backend}-*.json"):
        row = _read_existing(path)
        if not row or row.get("backend") != backend or row.get("error") != "model_unavailable":
            continue
        if float(row.get("cooldown_until") or 0) <= now:
            continue
        if normalize_model_key(backend, str(row.get("model") or "")) not in listed_norm:
            continue
        updated = {**row, "cooldown_until": float(now), "checked_at": float(now), "scope": "catalog_refreshed; cooldown_cleared"}
        try:
            write_json(path, updated)
            cleared += 1
        except OSError:
            continue
    return cleared


def snapshot(state_dir, now: float | None = None) -> list[dict]:
    """All valid per-model health rows under ``<state>/backend-health/``."""
    now = time.time() if now is None else now
    values = []
    folder = Path(state_dir) / "backend-health"
    if not folder.is_dir():
        return values
    for path in folder.glob("*.json"):
        try:
            row = read_json(path)
            if not isinstance(row, dict) or row.get("backend") not in HARNESSES or "checked_at" not in row:
                continue
            values.append(evaluate(row, now=now))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return values


def error_label(error: str) -> str:
    """Short Chinese label for an availability failure code."""
    return ERROR_LABELS.get(str(error or ""), str(error or "不可用"))


def _duration_words(seconds: int) -> str:
    if seconds >= 3600:
        return f"{max(1, round(seconds / 3600))} 小时"
    if seconds >= 60:
        return f"{max(1, round(seconds / 60))} 分钟"
    return f"{max(1, int(seconds))} 秒"


def _compact_duration(seconds: int) -> str:
    if seconds >= 3600:
        return f"{max(1, round(seconds / 3600))}小时"
    if seconds >= 60:
        return f"{max(1, round(seconds / 60))}分"
    return f"{max(1, int(seconds))}秒"


HARD_UNAVAILABLE_ERRORS = frozenset({"region_blocked", "authentication_error", "quota_exhausted", "model_blocked", "model_unavailable"})


def badge_from_state(info: dict) -> dict:
    """Compact UI health badge payload derived from an evaluated ``model_state`` dict."""
    state = str(info.get("health_state") or "unknown")
    error = str(info.get("error") or "")
    rem = int(info.get("cooldown_remaining") or 0)
    age = info.get("age_seconds")
    checked = info.get("checked_at")
    why = error_label(error) if error else ""
    if state == "healthy":
        when = "刚刚正常" if not isinstance(age, int) or age < 60 else f"{_duration_words(age)}前正常"
        return {
            "state": "healthy",
            "label": "可用",
            "detail": when,
            "error": "",
            "cooldown_remaining": 0,
            "age_seconds": age,
            "checked_at": checked,
        }
    if state == "degraded":
        retries = int(info.get("retries") or 1)
        return {
            "state": "degraded",
            "label": "重试中",
            "detail": f"{why or '模型异常'}，正在重试（第 {retries} 次）",
            "error": error,
            "cooldown_remaining": rem,
            "age_seconds": age,
            "checked_at": checked,
        }
    if state == "cooldown":
        if error in HARD_UNAVAILABLE_ERRORS:
            label = why or "不可用"
        else:
            label = f"冷却 {_compact_duration(rem)}"
        return {
            "state": "cooldown",
            "label": label,
            "detail": f"{why or '暂不可用'} · 冷却剩 {_duration_words(rem)}（到期自动复测）",
            "error": error,
            "cooldown_remaining": rem,
            "age_seconds": age,
            "checked_at": checked,
        }
    if state == "half_open":
        return {
            "state": "half_open",
            "label": "待复测",
            "detail": f"上次{why or '异常'}，冷却已过，下次将重新尝试",
            "error": error,
            "cooldown_remaining": 0,
            "age_seconds": age,
            "checked_at": checked,
        }
    return {
        "state": "unknown",
        "label": "",
        "detail": "尚未检测",
        "error": error,
        "cooldown_remaining": 0,
        "age_seconds": age,
        "checked_at": checked,
    }


def badge(state_dir, backend: str, model: str, now: float | None = None) -> dict:
    """Compact UI health badge for ``(backend, model)``."""
    return badge_from_state(model_state(state_dir, backend, model, now=now))


def tag_suffix(info: dict | None) -> str:
    """Short plain-text health suffix for Feishu card model options; ``''`` when unknown."""
    if not isinstance(info, dict):
        return ""
    label = str(info.get("label") or "").strip()
    return f" · {label}" if label else ""


def summary_block(state_dir, now: float | None = None, *, limit: int = 8) -> str:
    """Compact Chinese model-availability block for Butler/Lead snapshots when any model is degraded or cooling down.

    Returns ``""`` when no model has an active cooldown or degraded retry state so healthy snapshots stay concise.
    """
    now = time.time() if now is None else now
    rows = [r for r in snapshot(state_dir, now=now) if str(r.get("model") or "").strip()]
    unhealthy = [r for r in rows if r["health_state"] in ("cooldown", "degraded")]
    if not unhealthy:
        return ""
    unhealthy.sort(key=lambda r: (-int(r.get("cooldown_remaining") or 0), r.get("age_seconds", 0)))
    healthy = [r for r in rows if r["health_state"] == "healthy" and r["age_seconds"] <= 3600]
    healthy.sort(key=lambda r: r.get("age_seconds", 0))
    lines = ["模型可用性（派活避开冷却/异常中的模型）："]
    for row in unhealthy[:limit]:
        route = f"{row['backend']}:{row['model']}"
        why = error_label(row.get("error", ""))
        if row["health_state"] == "cooldown":
            lines.append(f"- ⚠️ {route}：{why}，冷却中（剩约 {_duration_words(row['cooldown_remaining'])}）")
        else:
            lines.append(f"- ⚠️ {route}：{why}，正在重试（第 {row.get('retries') or 1} 次）")
    if healthy:
        ok_items = [f"{r['backend']}:{r['model']}（{_duration_words(r['age_seconds'])}前正常）" for r in healthy[:4]]
        lines.append("- ✅ 近期可用参考：" + "、".join(ok_items))
    return "\n".join(lines)


def _normalize_candidate(item: str, default_harness: str) -> tuple[str, str]:
    text = str(item or "").strip()
    if not text:
        return "", ""
    if ":" in text:
        harness, _, model = text.partition(":")
        return harness.strip(), model.strip()
    return default_harness, text


def ordered_fallbacks(
    state_dir,
    current_harness: str,
    current_model: str,
    choices: dict,
    *,
    models_first: dict[str, tuple[str, ...]] | None = None,
    fallback_list: tuple[str, ...] | list[str] = (),
    same_harness_only: bool = False,
    configured_only: bool = False,
    exclude: set[tuple[str, str]] | None = None,
    require_bridge_tools: bool = False,
    require_redaction: bool = False,
    now: float | None = None,
) -> list[tuple[str, str, str, dict]]:
    """Return ordered healthy fallback candidates as ``[(harness, model, menu_key, entry), ...]``.

    Skips ``(current_harness, current_model)``, anything in ``exclude``, models currently in cooldown, and
    models lacking required capabilities. Recently confirmed healthy models are preferred ahead of unknown ones
    within the same priority tier when ``fallback_list`` does not dictate an explicit order.
    """
    now = time.time() if now is None else now
    blocked = {(current_harness, current_model), *(exclude or set())}
    seen: set[tuple[str, str]] = set()
    ordered: list[tuple[str, str, str, dict]] = []

    def try_add(harness: str, model: str) -> None:
        if not harness or not model:
            return
        if same_harness_only and harness != current_harness:
            return
        pair = (harness, model)
        if pair in blocked or pair in seen:
            return
        key = f"{harness}:{model}"
        entry = choices.get(key)
        if not isinstance(entry, dict):
            return
        if require_bridge_tools and not entry.get("bridge_tools"):
            return
        if require_redaction and not entry.get("redaction"):
            return
        cooling, _ = is_cooling_down(state_dir, harness, model, now=now)
        if cooling:
            return
        seen.add(pair)
        ordered.append((harness, model, key, entry))

    # 1. Explicit fallback list (highest priority).
    for item in fallback_list or ():
        h, m = _normalize_candidate(item, current_harness)
        try_add(h, m)

    # 2. Same-harness models_first order.
    first_map = models_first or {}
    for m in first_map.get(current_harness, ()):
        try_add(current_harness, m)

    if configured_only:
        if not same_harness_only:
            for h, items in first_map.items():
                if h != current_harness:
                    for m in items:
                        try_add(h, m)
        return ordered

    # 3. Recently healthy models on the same harness.
    healthy_rows = sorted(
        (r for r in snapshot(state_dir, now=now) if r["health_state"] == "healthy" and r.get("model")),
        key=lambda r: r.get("age_seconds", 0),
    )
    for row in healthy_rows:
        if row["backend"] == current_harness:
            try_add(row["backend"], row["model"])

    # 4. Remaining same-harness entries in catalog order.
    for key, entry in choices.items():
        h = str(entry.get("harness") or key.partition(":")[0])
        m = str(entry.get("model") or key.partition(":")[2])
        if h == current_harness:
            try_add(h, m)

    if same_harness_only:
        return ordered

    # 5. Cross-harness models_first, then recently healthy, then remaining catalog order.
    for h, items in first_map.items():
        if h != current_harness:
            for m in items:
                try_add(h, m)
    for row in healthy_rows:
        if row["backend"] != current_harness:
            try_add(row["backend"], row["model"])
    for key, entry in choices.items():
        h = str(entry.get("harness") or key.partition(":")[0])
        m = str(entry.get("model") or key.partition(":")[2])
        if h != current_harness:
            try_add(h, m)

    return ordered
