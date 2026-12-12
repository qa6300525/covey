"""The quiet hours at night, when a message that can wait is held until they are over: a node alert that is not severe
(app/nodes/node_alerts.py), 账号与额度's notices (app/panels/quota_notice.py, app/panels/quota_return.py), the word of a 定时自动升级
(app/panels/auto_upgrade.py), and the 整理专项 proposal cards an older release held (app/project/tidy_proposals.py ``release``; a proposal
made now is sent at once, at 21:30 too). 夜里攒到早上, docs/usage.md 早晚汇总.

The hours live in main-thread.json (``quiet_hours`` and ``digest_times``, edited in web settings; migrated once from old
environment variables by core/migrate.py ``prefs_v1``): ``HH:MM-HH:MM`` (Asia/Shanghai); empty follows ``digest_times`` from
its last time of the day to its first (``09:30,21:30``: 21:30 to 09:30) when it lists two times or more; ``off``, none: every
card at once. The start is in them, the end is not.

Standard library only."""
from __future__ import annotations

import datetime

from covey.core import butler_settings

DIGEST_DEFAULT = butler_settings.DIGEST_DEFAULT
DIGEST_OFF = butler_settings.OFF_VALUES
ZONE = datetime.timezone(datetime.timedelta(hours=8))  # As app/panels/digest.py ZONE: Asia/Shanghai, no summer time.
TIME = butler_settings.TIME_RE
OFF = butler_settings.OFF_VALUES


def _settings(state_dir=None) -> butler_settings.Settings:
    return butler_settings.load(state_dir) if state_dir is not None else butler_settings.Settings()


def digest_times(state_dir=None, settings=None) -> str:
    """The configured digest schedule: '' when off, else comma-separated HH:MM (default 09:30,21:30). ``settings``: the
    butler settings already read (``state_dir`` is not read then)."""
    raw = (settings or _settings(state_dir)).digest_times.strip()
    if not raw:
        return DIGEST_DEFAULT
    return "" if raw.lower() in DIGEST_OFF else raw


def _minute(text):
    match = TIME.fullmatch(str(text or "").strip())
    return int(match.group(1)) * 60 + int(match.group(2)) if match else None


def window(state_dir=None, settings=None):
    """(start, end) of the quiet hours in minutes after midnight, or None when there are none. ``settings``: the butler
    settings already read (``state_dir`` is not read then)."""
    settings = settings or _settings(state_dir)
    raw = settings.quiet_hours.strip()
    if raw:
        if raw.lower() in OFF:
            return None
        start, dash, end = raw.replace("～", "-").replace("~", "-").replace("–", "-").partition("-")
        first, last = _minute(start), _minute(end) if dash else None
        return (first, last) if first is not None and last is not None and first != last else None
    times = sorted({minute for minute in (_minute(part) for part in digest_times(settings=settings).split(","))
                    if minute is not None})
    return (times[-1], times[0]) if len(times) >= 2 else None


def quiet(now, state_dir=None, settings=None) -> bool:
    """Whether ``now`` (epoch seconds) is in the quiet hours. ``settings`` as for ``window``."""
    hours = window(state_dir, settings=settings)
    if hours is None:
        return False
    local = datetime.datetime.fromtimestamp(now, ZONE)
    minute, (start, end) = local.hour * 60 + local.minute, hours
    return start <= minute < end if start < end else minute >= start or minute < end


def bounds(now, state_dir=None, settings=None) -> tuple[float, float] | None:
    """``(start, end)`` epoch seconds of the quiet hours ``now`` is inside, or None when outside or off."""
    settings = settings or _settings(state_dir)
    hours = window(settings=settings)
    if hours is None or not quiet(now, settings=settings):
        return None
    start_m, end_m = hours
    local = datetime.datetime.fromtimestamp(now, ZONE)
    start_dt = local.replace(hour=start_m // 60, minute=start_m % 60, second=0, microsecond=0)
    if start_dt > local:
        start_dt -= datetime.timedelta(days=1)
    end_dt = local.replace(hour=end_m // 60, minute=end_m % 60, second=0, microsecond=0)
    if end_dt <= local:
        end_dt += datetime.timedelta(days=1)
    return start_dt.timestamp(), end_dt.timestamp()


def ends(now, state_dir=None, settings=None):
    """When the quiet hours ``now`` is in end (epoch seconds), None when it is not in them. ``settings`` as for ``window``."""
    found = bounds(now, state_dir=state_dir, settings=settings)
    return None if found is None else found[1]


def words(now, state_dir=None) -> str:
    """"到 09:30" for a log line or a record: when the quiet hours ``now`` is in end; "" when it is not in them."""
    at = ends(now, state_dir)
    return "" if at is None else "到 " + datetime.datetime.fromtimestamp(at, ZONE).strftime("%H:%M")


def clock_words(at, now) -> str:
    """When ``at`` was (or will be), as the 看板 says it: "20:31" on ``now``'s day, "昨天 02:40" the day before, else
    "11-16 09:05" (Asia/Shanghai, ZONE): app/panels/digest.py's rows and Covey 定时回看, and a project's 进度一行 (app/project/project_facts.py)."""
    then, today = datetime.datetime.fromtimestamp(at, ZONE), datetime.datetime.fromtimestamp(now, ZONE).date()
    if then.date() == today:
        return then.strftime("%H:%M")
    if then.date() == today - datetime.timedelta(days=1):
        return "昨天 " + then.strftime("%H:%M")
    return then.strftime("%m-%d %H:%M")
