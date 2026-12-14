"""Main / side lane definitions, weekday quiet-window rules, and optional per-state runtime quiet-window config.

Standard library and core only (safe for isolated extension interpreters and task processes).
Default off (``COVEY_SIDE_QUIET`` unset): when off, quiet-window checks always return False and existing
behaviour is unchanged.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from covey.core import env as cenv
from covey.core.locks import resource_lock
from covey.core.state import read_object, write_json

MAIN = "main"
SIDE = "side"
VALID = frozenset((MAIN, SIDE))
LABELS = {MAIN: "主线", SIDE: "副线"}

ENABLED_ENV = "COVEY_SIDE_QUIET"
HOURS_ENV = "COVEY_SIDE_QUIET_HOURS"
TZ_ENV = "COVEY_SIDE_QUIET_TZ"
DAYS_ENV = "COVEY_SIDE_QUIET_DAYS"

CONFIG_FILE = "lane-quiet.json"
SCHEMA_VERSION = 1

DEFAULT_HOURS = "09:30-18:30"
DEFAULT_TZ = "Asia/Shanghai"
DEFAULT_DAYS = frozenset((1, 2, 3, 4, 5))  # ISO weekdays: Monday..Friday

_DAY_NAMES = {
    "1": 1, "mon": 1, "monday": 1, "周一": 1,
    "2": 2, "tue": 2, "tuesday": 2, "周二": 2,
    "3": 3, "wed": 3, "wednesday": 3, "周三": 3,
    "4": 4, "thu": 4, "thursday": 4, "周四": 4,
    "5": 5, "fri": 5, "friday": 5, "周五": 5,
    "6": 6, "sat": 6, "saturday": 6, "周六": 6,
    "7": 7, "sun": 7, "sunday": 7, "周日": 7,
}
_DAY_LABELS = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}
_TRUTHY = frozenset(("1", "true", "yes", "on"))
_FALLBACK_TZ = timezone(timedelta(hours=8))
_state: Path | None = None
_cache: dict[str, tuple[tuple[int, int, int], dict]] = {}


def configure_state(state_dir) -> None:
    """Remember the process's state directory so ``in_quiet_window()`` can read ``lane-quiet.json``."""
    global _state
    _state = Path(state_dir) if state_dir is not None else None


def config_path(state_dir) -> Path:
    """Path to the runtime side-lane quiet-window config under ``state_dir``."""
    return Path(state_dir) / CONFIG_FILE


def stamp(state_dir) -> int:
    """mtime_ns of ``lane-quiet.json`` (0 when absent), for ``WebSettings.stamps``."""
    try:
        return config_path(state_dir).stat().st_mtime_ns
    except OSError:
        return 0


def normalize(value) -> str:
    """Return ``'main'`` or ``'side'`` for valid lane inputs (English or Chinese), else ``''``."""
    text = str(value or "").strip().lower()
    if text in (MAIN, "主线", "主"):
        return MAIN
    if text in (SIDE, "副线", "副"):
        return SIDE
    return ""


def label(lane) -> str:
    """Chinese display label for ``lane`` (``主线`` / ``副线``), or ``''`` when unknown."""
    return LABELS.get(normalize(lane), "")


def enabled(environ=None) -> bool:
    """Whether side-lane daytime DND feature is enabled by deployment env (default False when unset)."""
    return str(cenv.get(ENABLED_ENV, "", environ)).strip().lower() in _TRUTHY


def _parse_hhmm(raw: str) -> int | None:
    parts = str(raw or "").strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def _fmt_hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _parse_hours(raw: str) -> tuple[int, int] | None:
    text = str(raw or "").strip()
    if not text:
        return None
    normalized = text.replace("–", "-").replace("—", "-").replace("~", "-")
    if "-" not in normalized:
        return None
    left, right = normalized.split("-", 1)
    start, end = _parse_hhmm(left), _parse_hhmm(right)
    if start is not None and end is not None and start != end:
        return start, end
    return None


def _parse_days(raw) -> frozenset[int] | None:
    if isinstance(raw, (list, tuple, set, frozenset)):
        days = set()
        for item in raw:
            if isinstance(item, bool):
                continue
            if isinstance(item, int) and 1 <= item <= 7:
                days.add(item)
            elif isinstance(item, str):
                day = _DAY_NAMES.get(item.strip().lower())
                if day is not None:
                    days.add(day)
        return frozenset(days) if days else None
    text = str(raw or "").strip().lower()
    if not text:
        return None
    days = set()
    for token in text.replace("，", ",").split(","):
        part = token.strip()
        if not part:
            continue
        norm = part.replace("–", "-").replace("—", "-")
        if "-" in norm:
            left, right = norm.split("-", 1)
            a, b = _DAY_NAMES.get(left.strip()), _DAY_NAMES.get(right.strip())
            if a is not None and b is not None:
                if a <= b:
                    days.update(range(a, b + 1))
                else:
                    days.update(range(a, 8))
                    days.update(range(1, b + 1))
        else:
            day = _DAY_NAMES.get(norm)
            if day is not None:
                days.add(day)
    return frozenset(days) if days else None


def quiet_hours(environ=None) -> tuple[int, int]:
    """Parsed quiet window ``(start_minute, end_minute)`` from ``COVEY_SIDE_QUIET_HOURS``; default 09:30-18:30."""
    parsed = _parse_hours(str(cenv.get(HOURS_ENV, "", environ) or ""))
    return parsed if parsed is not None else (9 * 60 + 30, 18 * 60 + 30)


def quiet_tz_name(environ=None) -> str:
    """Configured timezone name (default ``Asia/Shanghai``)."""
    return str(cenv.get(TZ_ENV, "", environ) or "").strip() or DEFAULT_TZ


def _tz_obj(name: str):
    try:
        return ZoneInfo(name or DEFAULT_TZ)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return _FALLBACK_TZ


def quiet_tz(environ=None):
    """Timezone for quiet-window evaluation (default ``Asia/Shanghai``)."""
    return _tz_obj(quiet_tz_name(environ))


def quiet_days(environ=None) -> frozenset[int]:
    """ISO weekday set (1=Mon .. 7=Sun) for quiet window; default Monday..Friday."""
    parsed = _parse_days(str(cenv.get(DAYS_ENV, "", environ) or ""))
    return parsed if parsed is not None else DEFAULT_DAYS


def _read_override(state_dir) -> dict:
    if state_dir is None:
        return {}
    path = config_path(state_dir)
    key = str(path)
    try:
        st = path.stat()
        sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        _cache.pop(key, None)
        return {}
    cached = _cache.get(key)
    if cached is not None and cached[0] == sig:
        return cached[1]
    data = read_object(path)
    result = data if isinstance(data, dict) else {}
    _cache[key] = (sig, result)
    return result


def format_days(days) -> str:
    """Chinese readable label for ISO weekday collection."""
    ordered = sorted({int(d) for d in days if isinstance(d, int) and 1 <= d <= 7})
    if ordered == [1, 2, 3, 4, 5]:
        return "周一至周五"
    if ordered == [1, 2, 3, 4, 5, 6, 7]:
        return "每天"
    if ordered == [6, 7]:
        return "周末"
    return "、".join(_DAY_LABELS[d] for d in ordered) if ordered else "未选日期"


def feishu_response_only_override(state_dir=None) -> bool | None:
    """Explicit ``feishu_response_only`` boolean stored in ``lane-quiet.json``, or ``None`` when unset."""
    override = _read_override(state_dir if state_dir is not None else _state)
    val = override.get("feishu_response_only")
    return val if isinstance(val, bool) else None


def config_summary(cfg: dict) -> str:
    """Human-readable Chinese summary of when side-lane is quiet vs when it notifies."""
    fro = bool(cfg.get("feishu_response_only"))
    if not cfg.get("enabled"):
        if fro:
            return "已暂停副线按时段静默 · 全天仅需回应时弹飞书"
        return "已暂停副线静默：主线与副线全天均照常提醒"
    days_text = format_days(cfg.get("days") or ())
    start = str(cfg.get("start") or "09:30")
    end = str(cfg.get("end") or "18:30")
    base = f"{days_text} {start}–{end} 副线静默，其余时段照常提醒"
    if fro:
        return f"{base} · 飞书仅需回应时提醒"
    return base


def load_config(state_dir=None, environ=None, *, feishu_default: bool = False) -> dict:
    """Effective runtime quiet-window config (file override on top of env defaults)."""
    env_start, env_end = quiet_hours(environ)
    env_days = quiet_days(environ)
    env_tz = quiet_tz_name(environ)
    override = _read_override(state_dir if state_dir is not None else _state)

    on = override["enabled"] if isinstance(override.get("enabled"), bool) else True
    start_m, end_m = env_start, env_end
    if isinstance(override.get("start"), str) and isinstance(override.get("end"), str):
        s_m, e_m = _parse_hhmm(override["start"]), _parse_hhmm(override["end"])
        if s_m is not None and e_m is not None and s_m != e_m:
            start_m, end_m = s_m, e_m
    elif isinstance(override.get("hours"), str):
        parsed = _parse_hours(override["hours"])
        if parsed is not None:
            start_m, end_m = parsed
    days = _parse_days(override.get("days")) if "days" in override else None
    eff_days = sorted(days if days is not None else env_days)
    tz = str(override.get("tz") or "").strip() or env_tz
    fro = override["feishu_response_only"] if isinstance(override.get("feishu_response_only"), bool) else bool(feishu_default)
    cfg = {
        "enabled": on,
        "start": _fmt_hhmm(start_m),
        "end": _fmt_hhmm(end_m),
        "days": eff_days,
        "tz": tz,
        "feishu_response_only": fro,
    }
    cfg["summary"] = config_summary(cfg)
    return cfg


def save_config(
    state_dir,
    *,
    enabled: bool,
    start: str,
    end: str,
    days,
    tz: str | None = None,
    feishu_response_only: bool | None = None,
) -> dict:
    """Validate and atomically persist ``lane-quiet.json`` under ``state_dir``."""
    if not isinstance(enabled, bool):
        raise ValueError("静默开关必须是布尔值")
    if feishu_response_only is not None and not isinstance(feishu_response_only, bool):
        raise ValueError("仅需回应开关必须是布尔值")
    s_m = _parse_hhmm(start)
    e_m = _parse_hhmm(end)
    parsed_days = _parse_days(days)
    if not enabled:
        cur = load_config(state_dir)
        if s_m is None or e_m is None or s_m == e_m:
            s_m = _parse_hhmm(cur["start"]) or (9 * 60 + 30)
            e_m = _parse_hhmm(cur["end"]) or (18 * 60 + 30)
        if not parsed_days:
            parsed_days = _parse_days(cur["days"]) or DEFAULT_DAYS
    else:
        if s_m is None or e_m is None:
            raise ValueError("静默时间格式不对，请填写 HH:MM（如 09:30 和 18:30）")
        if s_m == e_m:
            raise ValueError("静默开始时间和结束时间不能相同")
        if not parsed_days:
            raise ValueError("请至少选择一天生效星期")
    tz_name = str(tz or "").strip() or quiet_tz_name()
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValueError(f"不认识的时区：{tz_name}") from exc

    path = config_path(state_dir)
    existing_fro = feishu_response_only_override(state_dir)
    eff_fro = existing_fro if feishu_response_only is None else feishu_response_only
    payload = {
        "schema_version": SCHEMA_VERSION,
        "enabled": enabled,
        "start": _fmt_hhmm(s_m),
        "end": _fmt_hhmm(e_m),
        "hours": f"{_fmt_hhmm(s_m)}-{_fmt_hhmm(e_m)}",
        "days": sorted(parsed_days),
        "tz": tz_name,
    }
    if eff_fro is not None:
        payload["feishu_response_only"] = eff_fro
    with resource_lock("lane-quiet", path):
        write_json(path, payload, ensure_ascii=False, indent=2)
    _cache.pop(str(path), None)
    return load_config(state_dir)


def quiet_hours_text(environ=None, state_dir=None) -> str:
    """Human-readable quiet window string, e.g. ``'09:30–18:30'``."""
    cfg = load_config(state_dir if state_dir is not None else _state, environ)
    return f"{cfg['start']}–{cfg['end']}"


def in_quiet_window(now=None, environ=None, state_dir=None) -> bool:
    """Whether ``now`` falls inside the configured side-lane quiet window. Always False when disabled."""
    if not enabled(environ):
        return False
    cfg = load_config(state_dir if state_dir is not None else _state, environ)
    if not cfg["enabled"]:
        return False
    tz = _tz_obj(cfg["tz"])
    if now is None:
        current = datetime.now(tz)
    elif isinstance(now, (int, float)):
        current = datetime.fromtimestamp(float(now), tz=tz)
    elif isinstance(now, datetime):
        current = now.astimezone(tz) if now.tzinfo is not None else now.replace(tzinfo=tz)
    else:
        current = datetime.now(tz)
    minute = current.hour * 60 + current.minute
    start = _parse_hhmm(cfg["start"])
    end = _parse_hhmm(cfg["end"])
    if start is None or end is None:
        return False
    days = cfg["days"]
    if start < end:
        return current.isoweekday() in days and start <= minute < end
    # Cross-midnight window (start > end): evening belongs to current day,
    # post-midnight belongs to previous day (handles Sun 7 <-> Mon 1 boundary).
    if minute >= start:
        return current.isoweekday() in days
    if minute < end:
        return (current - timedelta(days=1)).isoweekday() in days
    return False
