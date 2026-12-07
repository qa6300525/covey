"""按星期定时自动开启新会话 (COVEY_SCHEDULED_TOPICS, default off): rules and ledger for opening a new topic
automatically on configured Asia/Shanghai weekdays and HH:MM times. Standard library only.

Off unless COVEY_SCHEDULED_TOPICS is enabled (``1`` / ``true`` / ``on`` / ``yes`` reads ``<state>/scheduled-topics.json``,
or a file path reads that JSON file): when off, no thread starts and nothing reads or writes these files.

Ledger (``<state>/scheduled-topics-state.json``, under ``resource_lock("scheduled-topics", ...)``): per rule id,
``last_slot`` (epoch seconds of the last settled slot), ``pending`` ({slot, status: submitting|uncertain, request_id,
started_at}), and the last outcome summary (``last_status``, ``last_topic_id``, ``last_label``, ``last_at``,
``last_error``). A slot is due when it is the latest past scheduled time, newer than ``last_slot``, and within
``catch_up`` seconds (default CATCH_UP = 3600).
"""
from __future__ import annotations

import datetime
import hashlib
import json
import re
from pathlib import Path

from covey.core import env as cenv
from covey.core.locks import resource_lock
from covey.core.state import read_object, write_json

SWITCH = "COVEY_SCHEDULED_TOPICS"
CONFIG_FILE = "scheduled-topics.json"
STATE_FILE = "scheduled-topics-state.json"
ZONE = datetime.timezone(datetime.timedelta(hours=8))  # Asia/Shanghai, no DST.
CATCH_UP = 3600
MIN_CATCH_UP = 60
MAX_CATCH_UP = 86400
OFF_VALUES = frozenset({"", "0", "off", "false", "no"})
ON_VALUES = frozenset({"1", "true", "on", "yes"})
RULE_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}")
TIME_RE = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
PLACEHOLDER_RE = re.compile(r"\{(yyyy|YYYY|mm|MM|dd|DD|date|weekday|HH|hh|MI)\}")


def enabled() -> bool:
    """Whether COVEY_SCHEDULED_TOPICS is turned on (default off)."""
    return str(cenv.get(SWITCH, "")).strip().lower() not in OFF_VALUES


def config_path(state_dir) -> Path | None:
    """Path to the scheduled-topics JSON config file, or None when the feature is off."""
    raw = str(cenv.get(SWITCH, "")).strip()
    if raw.lower() in OFF_VALUES:
        return None
    if raw.lower() in ON_VALUES:
        return Path(state_dir) / CONFIG_FILE
    target = Path(raw).expanduser()
    return target if target.is_absolute() else Path(state_dir) / target


def state_path(state_dir) -> Path:
    return Path(state_dir) / STATE_FILE


def parse_time(raw) -> int | None:
    """Minutes after midnight for ``HH:MM``, or None when invalid."""
    if not isinstance(raw, str):
        return None
    match = TIME_RE.fullmatch(raw.strip())
    if match is None:
        return None
    return int(match.group(1)) * 60 + int(match.group(2))


def parse_weekdays(raw) -> tuple[int, ...]:
    """Sorted unique ISO weekdays (1=Monday .. 7=Sunday) from ``raw``."""
    if not isinstance(raw, (list, tuple)):
        return ()
    days = set()
    for item in raw:
        if isinstance(item, bool):
            continue
        if isinstance(item, int) and 1 <= item <= 7:
            days.add(item)
        elif isinstance(item, str) and item.strip().isdigit():
            val = int(item.strip())
            if 1 <= val <= 7:
                days.add(val)
    return tuple(sorted(days))


def parse_rule(raw, log=lambda _: None) -> dict | None:
    """Validate and normalize one scheduled-topic rule dict; None if invalid."""
    if not isinstance(raw, dict):
        return None
    rule_id = str(raw.get("id") or "").strip()
    if not RULE_ID.fullmatch(rule_id):
        log(f"scheduled topic rule ignored: invalid id {rule_id!r}")
        return None
    weekdays = parse_weekdays(raw.get("weekdays"))
    if not weekdays:
        log(f"scheduled topic rule {rule_id!r} ignored: empty or invalid weekdays")
        return None
    minute = parse_time(raw.get("time"))
    if minute is None:
        log(f"scheduled topic rule {rule_id!r} ignored: invalid time {raw.get('time')!r}")
        return None
    title = str(raw.get("title") or "").strip()
    prompt = str(raw.get("prompt") or "").strip()
    if not title or not prompt:
        log(f"scheduled topic rule {rule_id!r} ignored: title and prompt are required")
        return None
    catch_up = CATCH_UP
    if "catch_up" in raw and not isinstance(raw["catch_up"], bool):
        try:
            catch_up = min(max(int(raw["catch_up"]), MIN_CATCH_UP), MAX_CATCH_UP)
        except (TypeError, ValueError):
            catch_up = CATCH_UP
    criteria = []
    if isinstance(raw.get("criteria"), list):
        criteria = [str(item).strip() for item in raw["criteria"] if isinstance(item, str) and item.strip()]
    redaction = raw.get("redaction") if isinstance(raw.get("redaction"), bool) else None
    return {
        "id": rule_id,
        "enabled": raw.get("enabled", True) is not False,
        "weekdays": weekdays,
        "time": f"{minute // 60:02d}:{minute % 60:02d}",
        "minute": minute,
        "title": title,
        "prompt": prompt,
        "workspace": str(raw.get("workspace") or "").strip(),
        "criteria": criteria,
        "project_id": str(raw.get("project_id") or "").strip(),
        "why": str(raw.get("why") or "按星期定时自动开启新会话").strip(),
        "harness": str(raw.get("harness") or "").strip(),
        "model": str(raw.get("model") or "").strip(),
        "effort": str(raw.get("effort") or "").strip(),
        "run_mode": str(raw.get("run_mode") or "direct").strip() or "direct",
        "redaction": redaction,
        "catch_up": catch_up,
    }


def load_rules(state_dir, log=lambda _: None) -> list[dict]:
    """Load and validate scheduled-topic rules from disk; [] when off or absent."""
    path = config_path(state_dir)
    if path is None or not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log(f"scheduled topics config unreadable ({path.name}): {type(exc).__name__}")
        return []
    raw_rules = data if isinstance(data, list) else (data.get("rules") if isinstance(data, dict) else None)
    if not isinstance(raw_rules, list):
        log(f"scheduled topics config invalid ({path.name}): expected list or object with 'rules'")
        return []
    rules, seen = [], set()
    for item in raw_rules:
        parsed = parse_rule(item, log=log)
        if parsed is None or parsed["id"] in seen:
            continue
        seen.add(parsed["id"])
        rules.append(parsed)
    return rules


def slots(weekdays, minute: int, now: float) -> list[float]:
    """Scheduled epoch seconds at or before ``now`` over the last 7 days, ascending."""
    today = datetime.datetime.fromtimestamp(now, ZONE).date()
    found = []
    for back in range(7, -1, -1):
        day = today - datetime.timedelta(days=back)
        if day.isoweekday() not in weekdays:
            continue
        at = datetime.datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=ZONE).timestamp()
        if at <= now:
            found.append(at)
    return found


def due(weekdays, minute: int, now: float, last_slot, catch_up: int = CATCH_UP) -> float | None:
    """The latest past slot to fire now, or None if already settled or outside ``catch_up``."""
    past = slots(weekdays, minute, now)
    if not past:
        return None
    slot = past[-1]
    if isinstance(last_slot, (int, float)) and last_slot >= slot:
        return None
    return slot if now - slot <= catch_up else None


def next_slot(weekdays, minute: int, now: float) -> float | None:
    """The next scheduled epoch seconds strictly after ``now``, within the next 8 days."""
    if not weekdays:
        return None
    today = datetime.datetime.fromtimestamp(now, ZONE).date()
    for ahead in range(0, 9):
        day = today + datetime.timedelta(days=ahead)
        if day.isoweekday() not in weekdays:
            continue
        at = datetime.datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=ZONE).timestamp()
        if at > now:
            return at
    return None


def render_template(text: str, slot: float) -> str:
    """Render date/time placeholders in ``text`` for ``slot`` in Asia/Shanghai; unknown braces stay untouched."""
    dt = datetime.datetime.fromtimestamp(slot, ZONE)
    values = {
        "yyyy": f"{dt.year:04d}",
        "YYYY": f"{dt.year:04d}",
        "mm": f"{dt.month:02d}",
        "MM": f"{dt.month:02d}",
        "dd": f"{dt.day:02d}",
        "DD": f"{dt.day:02d}",
        "date": f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}",
        "weekday": WEEKDAY_NAMES[dt.isoweekday() - 1],
        "HH": f"{dt.hour:02d}",
        "hh": f"{dt.hour:02d}",
        "MI": f"{dt.minute:02d}",
    }
    return PLACEHOLDER_RE.sub(lambda match: values[match.group(1)], str(text or ""))


def request_id_for(rule_id: str, slot: float) -> str:
    """Deterministic request id for one rule and slot (idempotency key across restarts)."""
    digest = hashlib.sha256(f"{rule_id}:{int(slot)}".encode("utf-8")).hexdigest()[:20]
    return f"sched-{digest}"


def read_state(state_dir) -> dict:
    """Read the ledger dict (never takes the lock; write paths use ``update_state``)."""
    data = read_object(state_path(state_dir))
    rules = data.get("rules") if isinstance(data.get("rules"), dict) else {}
    return {"schema_version": 1, "rules": rules}


def update_state(state_dir, edit):
    """Run ``edit(state)`` under the scheduled-topics lock and persist the returned dict."""
    target = state_path(state_dir)
    with resource_lock("scheduled-topics", str(target)):
        current = read_state(state_dir)
        updated = edit(current)
        if not isinstance(updated, dict):
            return current
        payload = {"schema_version": 1, **updated}
        write_json(target, payload, ensure_ascii=False)
        return payload
