"""Main / side lane definitions and weekday daytime quiet-window rules for side-lane DND.

Standard library only (safe for isolated extension interpreters and task processes).
Default off (``COVEY_SIDE_QUIET`` unset): when off, quiet-window checks always return False and existing
behaviour is unchanged.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from covey.core import env as cenv

MAIN = "main"
SIDE = "side"
VALID = frozenset((MAIN, SIDE))
LABELS = {MAIN: "主线", SIDE: "副线"}

ENABLED_ENV = "COVEY_SIDE_QUIET"
HOURS_ENV = "COVEY_SIDE_QUIET_HOURS"
TZ_ENV = "COVEY_SIDE_QUIET_TZ"
DAYS_ENV = "COVEY_SIDE_QUIET_DAYS"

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
_TRUTHY = frozenset(("1", "true", "yes", "on"))
_FALLBACK_TZ = timezone(timedelta(hours=8))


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
    """Whether side-lane daytime DND is enabled (default False when unset)."""
    return str(cenv.get(ENABLED_ENV, "", environ)).strip().lower() in _TRUTHY


def _parse_hhmm(raw: str) -> int | None:
    parts = raw.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def quiet_hours(environ=None) -> tuple[int, int]:
    """Parsed quiet window ``(start_minute, end_minute)`` from ``COVEY_SIDE_QUIET_HOURS``; default 09:30-18:30."""
    raw = str(cenv.get(HOURS_ENV, "", environ) or "").strip()
    if raw:
        normalized = raw.replace("–", "-").replace("—", "-").replace("~", "-")
        if "-" in normalized:
            left, right = normalized.split("-", 1)
            start, end = _parse_hhmm(left), _parse_hhmm(right)
            if start is not None and end is not None and start != end:
                return start, end
    return 9 * 60 + 30, 18 * 60 + 30


def quiet_hours_text(environ=None) -> str:
    """Human-readable quiet window string, e.g. ``'09:30–18:30'``."""
    start, end = quiet_hours(environ)
    return f"{start // 60:02d}:{start % 60:02d}–{end // 60:02d}:{end % 60:02d}"


def quiet_tz(environ=None):
    """Timezone for quiet-window evaluation (default ``Asia/Shanghai``)."""
    name = str(cenv.get(TZ_ENV, "", environ) or "").strip() or DEFAULT_TZ
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return _FALLBACK_TZ


def quiet_days(environ=None) -> frozenset[int]:
    """ISO weekday set (1=Mon .. 7=Sun) for quiet window; default Monday..Friday."""
    raw = str(cenv.get(DAYS_ENV, "", environ) or "").strip().lower()
    if not raw:
        return DEFAULT_DAYS
    days = set()
    for token in raw.replace("，", ",").split(","):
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
    return frozenset(days) if days else DEFAULT_DAYS


def in_quiet_window(now=None, environ=None) -> bool:
    """Whether ``now`` falls inside the configured side-lane quiet window. Always False when disabled."""
    if not enabled(environ):
        return False
    tz = quiet_tz(environ)
    if now is None:
        current = datetime.now(tz)
    elif isinstance(now, (int, float)):
        current = datetime.fromtimestamp(float(now), tz=tz)
    elif isinstance(now, datetime):
        current = now.astimezone(tz) if now.tzinfo is not None else now.replace(tzinfo=tz)
    else:
        current = datetime.now(tz)
    if current.isoweekday() not in quiet_days(environ):
        return False
    minute = current.hour * 60 + current.minute
    start, end = quiet_hours(environ)
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end
