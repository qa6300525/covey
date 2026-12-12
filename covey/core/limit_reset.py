"""When a model limit resets, and what a passing server fault looks like, read off Claude Code's own output
(app/turns/auto_retry.py plans a retry from it; backends/claude/completion.py reads the rows). Standard library and
core/failure_rules.py only.

- ``row_reset``: the reset of a limit a row says: an assistant row's ``quotaLimits.resetsAt`` (epoch seconds, a
  rejected subscription limit) or a ``rate_limit_event``'s ``rate_limit_info.resetsAt`` when its ``status`` is
  ``rejected`` (a warning's time is the window's end, not a stop).
- ``text_reset``: the same from its words, "resets 4:20pm (Area/City)" or "resets Sep 28, 4pm (UTC)". A time without
  a time zone is never read: it is the local time of a machine this one may not be on. A time of day alone is the
  next one, except on a 5-hour limit's line when tomorrow's is more than five hours off: then the limit has just
  reset and the time is returned as it is (past).
- ``evidence``: the few fields of a row worth keeping to see the real format, no more than ``EVIDENCE_CHARS``.
- ``fault_in``: whether an API error's status or words name a passing server fault: 529/overloaded, 500, 502, 503,
  504, a connection reset, a stream idle timeout.
- ``account_fault``: what such an error is when its words are about the account, not the server (``ACCOUNT``, a table of
  core/failure_rules.py): a gateway in front of the model can answer a lost sign-in or a spent quota with a 5xx, which
  Claude Code calls "a server-side issue, usually temporary"; no retry helps until someone signs in again or the quota
  is back.
- ``quota_spent``: whether a 429's words say a spent quota, not a passing limit: a gateway in front of the model whose
  accounts are all spent says so on a 429 ("upstream account quota usage limit has been reached; an account becomes
  available again at 17:02 UTC (in 9h50m)", T831); ``relative_reset`` reads such a "(in 9h50m)" off it.
- ``reset_after``: when a quota is back after a while, as Antigravity words it ("Resets in 157h33m41s", "reset after
  4h12m"; backends/agy/errors.py).
- ``remaining_words`` / ``cooldown_words``: how long remains until a reset time, for quota and failure notices.
- ``is_region_400``: proxy-drift HTTP 400 region/location rejections eligible for one short silent fast retry.
- ``is_session_unresumable``: high-confidence errors meaning a resumed native session no longer exists or cannot be loaded.
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import re
from zoneinfo import ZoneInfo

from covey.core.failure_rules import Rules, rule

FAULT_STATUSES = frozenset({500, 502, 503, 504, 529})
FAULT_WORDS = re.compile(r"overloaded_error|\bECONNRESET\b|stream idle timeout|connection reset"
                         r"|API Error: (?:500|502|503|504|529)\b", re.I)
# Proxy-drift regional HTTP 400 rejection (never 401/403/429/5xx, never safety refusal).
REGION_400_DELAY = 2.5
REGION_400_STATUS = re.compile(
    r"(?:\bHTTP\s*400\b|\bcode\s*400\b|API Error:\s*400\b|status[=:\s]+400\b|\"status\"\s*:\s*400\b|"
    r"\"httpStatusCode\"\s*:\s*400\b|\binvalid_request_error\b|\bINVALID_ARGUMENT\b)",
    re.I,
)
REGION_400_NON_400 = re.compile(r"(?:\bHTTP\s*|code\s*|API Error:\s*|status[=:\s]+)(?:401|403|404|429|5\d\d)\b", re.I)
REGION_400_WORDS = re.compile(
    r"unsupported_country_region_territory|country,\s*region,\s*or\s*territory\s+not\s+supported|"
    r"user\s+location\s+is\s+not\s+supported|location\s+is\s+not\s+(?:supported|eligible)|"
    r"region\s+is\s+not\s+(?:supported|allowed|available)|not\s+available\s+in\s+your\s+(?:country|region|location)|"
    r"request\s+not\s+allowed\b[^.\n]{0,60}(?:region|country|location|territory|geo)",
    re.I,
)
# High-confidence errors saying a native session cannot be resumed and must reopen fresh with a summary.
# Strictly excludes auth/login session-expiry/token errors and transient AGY model-map misses.
SESSION_UNRESUMABLE_RE = re.compile(
    r"no conversation found(?: with session id)?|"
    r"(?:session|conversation|thread)\s+(?:id\s+)?(?:[\w.:-]{1,80}\s+)?(?:not found|does not exist|missing|corrupt(?:ed)?)|"
    r"(?:unknown|invalid|corrupt(?:ed)?)\s+(?:session|conversation|thread)(?!\s*(?:token|cookie|key|credential|secret|auth|header))\b|"
    r"no such (?:session|conversation|thread)|"
    r"failed to (?:load|open|resume)\s+(?:session|conversation|thread)|"
    r"cannot resume\s+(?:session|conversation|thread)",
    re.I,
)
SESSION_AUTH_EXCLUSION_RE = re.compile(
    r"\b(?:session|auth(?:entication)?|access|refresh|id|bearer)\s+(?:token|cookie|key|credential|secret)s?\b|"
    r"\b(?:sign|log)\s*in\s+again\b|"
    r"\b(?:re-?authenticat\w*|authentication_error|unauthori[sz]ed|invalid[ _-]?credentials?)\b|"
    r"\b(?:http\s*|status[=:\s]+|code\s*)?(?:401|403)\b",
    re.I,
)
# The account's words in a server fault (``account_fault``): a sign-in the upstream no longer takes, then a spent quota.
SIGN_IN_WORDS = re.compile(r"could not authenticate|sign in again|log ?in again|re-?authenticate|authentication_error"
                           r"|invalid (?:x-)?api[ _-]?key|unauthori[sz]ed", re.I)
SPENT_WORDS = re.compile(r"insufficient_quota|quota (?:exceeded|exhausted|used up)|exceeded your (?:current )?quota"
                         r"|credit balance is too low|out of credits|额度(?:已)?用(?:完|尽)|余额不足", re.I)
# A 429 that is a spent quota (``quota_spent``): a gateway's own words for its accounts all spent, and the generic ones.
QUOTA_SPENT_WORDS = re.compile(r"\bquota_exhausted\b|quota usage limit (?:has been |was )?reached|wait for (?:the )?quota"
                               r" to reset|account with available quota|becomes available again", re.I)
# "(in 9h50m)", "in 2d 3h": how long until the quota is back, after the words that say when.
RELATIVE_WORDS = re.compile(r"(?:available again|reset\w*|back)\b[^()\n]{0,60}?\(?\bin\s+((?:\d+\s*[dhms]\s*){1,4})\)?",
                            re.I)
# "Resets in 157h33m41s", "reset after 4h12m": Antigravity's words of when a quota is back (``reset_after``).
AFTER_WORDS = re.compile(r"\b(?:reset|refresh)\w*\s+(?:after|in)\s+((?:\d+\s*[dhms]\s*)+)", re.I)
UNITS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
# What an account's words in a server fault make of it (``account_fault``): a sign-in the upstream no longer takes, then
# a spent quota.
ACCOUNT = Rules((rule("authentication_error", SIGN_IN_WORDS), rule("quota_exhausted", SPENT_WORDS)))
EVIDENCE_KEYS = ("type", "subtype", "error", "isApiErrorMessage", "quotaLimits", "rate_limit_info", "api_error_status",
                 "terminal_reason", "is_error")
EVIDENCE_CHARS = 2000
TEXT_CHARS = 400
FIVE_HOURS = 5 * 3600
MONTHS = {name: number for number, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
RESET_WORDS = re.compile(
    r"\bresets (?:at )?(?:(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* (\d{1,2})(?:, (\d{4}))?(?:,| at) )?"
    r"(\d{1,2})(?::(\d{2}))?\s?([ap]m) \(([A-Za-z]+(?:/[A-Za-z0-9_+\-]+)*)\)", re.I)
FIVE_HOUR_WORDS = re.compile(r"\b(?:5-hour|session) limit\b", re.I)


def _epoch(value):
    """Epoch seconds of a number (milliseconds past 1e12) or an ISO time; None otherwise."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value == value and value > 0:
        return float(value) / 1000 if value > 1e12 else float(value)
    if isinstance(value, str) and value.strip():
        try:
            when = _dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return when.timestamp() if when.tzinfo else None
    return None


def row_reset(row):
    """The reset of the limit ``row`` (a stream row) says, in epoch seconds; None when it names none."""
    if not isinstance(row, dict):
        return None
    if row.get("type") == "rate_limit_event":
        info = row.get("rate_limit_info")
        return _epoch(info.get("resetsAt")) if isinstance(info, dict) and info.get("status") == "rejected" else None
    quota = row.get("quotaLimits")
    return _epoch(quota.get("resetsAt")) if isinstance(quota, dict) and quota.get("status") in (None, "rejected") else None


def row_text(row):
    """The words of an assistant row (its text blocks) or a result row, at most TEXT_CHARS."""
    message = row.get("message") if isinstance(row.get("message"), dict) else {}
    content = message.get("content")
    parts = [b.get("text") for b in content if isinstance(b, dict) and isinstance(b.get("text"), str)] \
        if isinstance(content, list) else []
    text = "\n".join(parts) or (row.get("result") if isinstance(row.get("result"), str) else "")
    return text[:TEXT_CHARS * 4]


def text_reset(text, now):
    """The reset ``text`` speaks of (see the module docstring), in epoch seconds after ``now`` (the time the text was
    written); None when the words name no time with a zone."""
    found = RESET_WORDS.search(text or "")
    if found is None:
        return None
    month, day, year, hour, minute, meridiem, name = found.groups()
    if name == "Local":
        return None
    try:
        zone = ZoneInfo(name)
    except (ValueError, OSError, LookupError):
        return None
    hour, minute = int(hour), int(minute or 0)
    if not 1 <= hour <= 12 or minute > 59:
        return None
    hour = hour % 12 + (12 if meridiem.lower() == "pm" else 0)
    here = _dt.datetime.fromtimestamp(now, zone)
    try:
        if not month:
            at = here.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if at.timestamp() <= now - 60:
                tomorrow = (here + _dt.timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
                before = text[:found.start()].rsplit("\n", 1)[-1]
                if tomorrow.timestamp() <= now + FIVE_HOURS or not FIVE_HOUR_WORDS.search(before):
                    at = tomorrow
            return at.timestamp()
        at = _dt.datetime(int(year or here.year), MONTHS[month.lower()], int(day), hour, minute, tzinfo=zone)
        if not year and at.timestamp() < now - 3600:
            at = at.replace(year=at.year + 1)
        return at.timestamp()
    except ValueError:
        return None


def evidence(row):
    """The fields of ``row`` worth keeping to see the real format of a limit or a fault, with its words cut short;
    {} for no dict. Never the whole row: it can carry the model's text and tool results."""
    if not isinstance(row, dict):
        return {}
    kept = {key: row[key] for key in EVIDENCE_KEYS if key in row}
    text = row_text(row)
    if text:
        kept["text"] = text[:TEXT_CHARS]
    if len(json.dumps(kept, ensure_ascii=False, default=str)) > EVIDENCE_CHARS:
        kept = {key: kept[key] for key in ("type", "error", "api_error_status") if key in kept}
    return kept


def fault_in(status, text):
    """Whether an API error with this HTTP ``status`` (or None) and these words is a passing server fault."""
    return status in FAULT_STATUSES or bool(FAULT_WORDS.search(str(text or "")))


def account_fault(text):
    """``authentication_error`` or ``quota_exhausted`` when an API error that came as a server fault says in ``text`` that
    it is the account's (a sign-in the upstream no longer takes, a spent quota: ``ACCOUNT``); "" otherwise."""
    return ACCOUNT.first(text)


def quota_spent(text) -> bool:
    """Whether a rate limit's words say a spent quota (QUOTA_SPENT_WORDS, SPENT_WORDS), not a passing limit."""
    text = str(text or "")
    return bool(QUOTA_SPENT_WORDS.search(text) or SPENT_WORDS.search(text))


def relative_reset(text, now):
    """``now`` plus the "(in 9h50m)" ``text`` says the quota is back in, in epoch seconds; None when it says none."""
    found = RELATIVE_WORDS.search(str(text or ""))
    if found is None:
        return None
    seconds = _seconds(found.group(1))
    return float(now) + seconds if seconds > 0 else None


def reset_after(words, now):
    """``now`` plus the while the quota ``words`` say is back after ("Resets in 157h33m41s", "reset after 4h12m":
    AFTER_WORDS), in epoch seconds; None when they say none."""
    found = AFTER_WORDS.search(str(words or ""))
    seconds = _seconds(found.group(1)) if found else 0
    return now + seconds if seconds > 0 else None


def _seconds(span) -> int:
    """The seconds of a span of days, hours, minutes and seconds ("9h50m", "2d 3h")."""
    return sum(int(n) * UNITS[u.lower()] for n, u in re.findall(r"(\d+)\s*([dhms])", span, re.I))


def remaining_words(reset_at, now) -> str:
    """Concise remaining cooldown duration until ``reset_at`` ("约 18 分钟", "约 2 小时 15 分", "约 1 天 3 小时"); '' if past."""
    try:
        delta = float(reset_at) - float(now)
    except (TypeError, ValueError):
        return ""
    if delta <= 0 or delta != delta:
        return ""
    total_minutes = max(1, math.ceil(delta / 60))
    if total_minutes < 60:
        return f"约 {total_minutes} 分钟"
    hours, minutes = divmod(total_minutes, 60)
    if hours < 24:
        return f"约 {hours} 小时 {minutes} 分" if minutes else f"约 {hours} 小时"
    days, rem_hours = divmod(hours, 24)
    return f"约 {days} 天 {rem_hours} 小时" if rem_hours else f"约 {days} 天"


def reset_clock(reset_at, now, tz=None) -> str:
    """Absolute recovery time in ``tz`` (or local timezone): "16:20" today, "12月1日 03:02" on another day."""
    try:
        moment = _dt.datetime.fromtimestamp(float(reset_at), tz).astimezone() if tz is None else _dt.datetime.fromtimestamp(float(reset_at), tz)
        base = _dt.datetime.fromtimestamp(float(now), tz).astimezone() if tz is None else _dt.datetime.fromtimestamp(float(now), tz)
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    return f"{moment:%H:%M}" if moment.date() == base.date() else f"{moment.month}月{moment.day}日 {moment:%H:%M}"


def cooldown_words(reset_at, now, tz=None) -> str:
    """Remaining duration plus recovery clock ("剩约 18 分钟，16:20 恢复"); '' when ``reset_at`` is not in the future."""
    left = remaining_words(reset_at, now)
    if not left:
        return ""
    when = reset_clock(reset_at, now, tz=tz)
    return f"剩{left}（{when} 恢复）" if when else f"剩{left}"


def is_region_400(text, status=None) -> bool:
    """Whether an error is a proxy-drift regional HTTP 400 rejection (eligible for one short silent fast retry)."""
    raw = str(text or "")
    if not raw or not REGION_400_WORDS.search(raw):
        return False
    if status is not None:
        return status == 400
    if REGION_400_NON_400.search(raw) and not REGION_400_STATUS.search(raw):
        return False
    return bool(REGION_400_STATUS.search(raw)) or ("unsupported_country_region_territory" in raw.lower())


def is_session_unresumable(text) -> bool:
    """Whether ``text`` carries a high-confidence error that a resumed native session cannot be loaded."""
    raw = str(text or "")
    if not raw or SESSION_AUTH_EXCLUSION_RE.search(raw) or SIGN_IN_WORDS.search(raw):
        return False
    return bool(SESSION_UNRESUMABLE_RE.search(raw))
