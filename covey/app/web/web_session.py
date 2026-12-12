"""会话状态 on the web page (docs/web.md 会话体检, data contract v47 / v74): how far the butler's, a lead's or an
ordinary topic's session is from its compaction, rebuild or model window, how often it was compacted, when it started
and why, plus measured turn efficiency metrics and optional context breakdown captured at turn end.

Reading only, from what its topic item is built from (app/web/web_collect.py topic_items): the topic's job records,
and for the butler its compaction files (app/butler/compaction.py ``compact-next.json``, app/butler/idle_compaction.py
``compacted.json`` and the compacting mark) and its settings' ``compact_tokens``. Codes and figures only: the page
words them (web ``sessionHealth.ts``).

- The session is the newest started turn's ``session_id`` and the turns before it in a row on the same one (a turn that never
  started has none and neither breaks nor adds to the run). A Harness keeps the session's ID through a compaction.
- A compaction is a turn whose record counts one (``compactions``, within the turn), took a request (``compaction_requested``,
  before it), or whose context fell by ``DROP`` from the turn before (between the two, as app/memory/rules_sent.py reads it),
  and an idle compaction after the last turn (``compacted.json`` of the same session).
- Why it started: the lead's turn records it (``session_rebuild_reason``, app/project/project_lead.py settle_session); else what
  the records show: another Harness or binding revision (``binding``), or a turn before that did not end well (``prev_failed``);
  '' when they show neither.
- What the next turn does: the butler's from its compaction files and threshold (app/butler/compaction.py,
  app/butler/idle_compaction.py); a lead's aligns with an ordinary topic's native window headroom
  (app/prompts.py ``context_high``) and manual pre-turn compaction flag, plus app/project/project_lead.py ``rebuild``
  for 24h idle or model change; an ordinary topic's from its native window headroom or any manual pre-turn compaction
  flag, never between-turn auto-compaction.
"""
from __future__ import annotations

from pathlib import Path

from covey.app.butler import compaction, idle_compaction
from covey.app.memory.rules_sent import DROP, GOOD_ENDS
from covey.app.project import project_lead
from covey.app.prompts import context_high
from covey.core import board_read, butler_settings
from covey.core.context_breakdown import KEYS as BREAKDOWN_KEYS
from covey.core.model_names import model_name
from covey.core.state import read_object
from covey.core.statuses import RUNNING
from covey.core.topics import topic_file

COMPACT, REBUILD, WINDOW = "compact", "rebuild", "window"  # ``mode``: butler compact line, lead rebuild line, topic window.
NONE = "none"
# ``next.code``, with what it does and when (``what``, ``when``).
NEXT = {
    "running": (NONE, "after_turn"),     # A turn runs: its end decides.
    "compacting": (COMPACT, "now"),      # The idle compaction runs now.
    "idle": (COMPACT, "idle"),           # A request waits: compacted once the topic stays idle.
    "failed": (COMPACT, "before_turn"),  # The idle compaction failed: the next turn compacts first.
    "fallback": (COMPACT, "before_turn"),  # Its context reached FALLBACK times the line: the next turn compacts first.
    "pending": (COMPACT, "before_turn"),   # A request not left to the idle compaction (or manual pre-turn compaction).
    "compacted": (NONE, ""),             # Compacted since the last turn: the next goes on from the summary.
    "off": (NONE, ""),                   # compact_tokens 0: never compacted between turns.
    "over": (NONE, ""),                  # Past the line with no request: its Harness does not compact between turns here.
    "below": (NONE, ""),                 # Under the line / window headroom healthy.
    "window_high": (NONE, ""),           # Topic or lead near native model window: context_high headroom warning.
    "tokens": (REBUILD, "before_turn"),  # Legacy rebuild code retained for historical records and older snapshots.
    "idle_day": (REBUILD, "before_turn"),  # A lead idle over RESET_IDLE.
    "model": (REBUILD, "before_turn"),   # A lead's model is not its last turn's.
}
LEAD_CODES = {"idle": "idle_day", "model": "model"}  # project_lead.rebuild's code -> ``next.code``.


def _int(value) -> int:
    return value if type(value) is int and value > 0 else 0


def _nonneg(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def run_of(records) -> tuple[list, dict | None]:
    """(the current session's turns, oldest first; the started turn before them, or None)."""
    started = sorted((record for record in records if record.get("session_id") and not board_read.unrun(record)),
                     key=board_read.job_number)
    if not started:
        return [], None
    session = started[-1]["session_id"]
    first = len(started)
    while first and started[first - 1].get("session_id") == session:
        first -= 1
    return started[first:], (started[first - 1] if first else None)


def started_why(first: dict, before: dict | None) -> str:
    """Why the session of ``first`` (its first turn) is new; '' for a topic's first or when the records do not say."""
    recorded = first.get("session_rebuild_reason")
    if recorded in project_lead.REBUILD_CODES and recorded:
        return recorded
    if before is None:
        return ""
    if (first.get("harness_id") and before.get("harness_id") and first["harness_id"] != before["harness_id"]) or (
            first.get("binding_revision") and before.get("binding_revision")
            and str(first["binding_revision"]) != str(before["binding_revision"])):
        return "binding"
    if before.get("status") not in GOOD_ENDS:
        return "prev_failed"
    return ""


def compactions(run: list, idle: dict) -> tuple[int, float | None]:
    """(how often the session of ``run`` was compacted, when last; None never) from its turns and ``idle``
    (``compacted.json``)."""
    session = run[-1].get("session_id") if run else ""
    idle_at = idle.get("at") if idle.get("session_id") == session and isinstance(idle.get("at"), (int, float)) else None
    count, at, before, previous = 0, None, 0, None
    for record in run:
        tokens = _int(record.get("context_tokens"))
        dropped = bool(before and tokens and tokens < before * (1 - DROP))
        found = max(_int(record.get("compactions")), 1 if dropped or record.get("compaction_requested") else 0)
        if found:
            count += found
            begun = board_read.started_at(record)
            # Between the turn before and this one: the idle compaction's own time, when it is that one.
            ended = board_read.ended_at(previous) if previous else None
            at = idle_at if idle_at is not None and ended is not None and ended <= idle_at <= (begun or idle_at) else begun
        before = tokens or before
        previous = record
    last_end = board_read.ended_at(run[-1]) if run else None
    if idle_at is not None and last_end is not None and idle_at > last_end:
        count, at = count + 1, idle_at
    return count, at


def butler_next(state, topic, threshold, tokens, idle_after) -> dict:
    """What the butler's next turn does to its session (``next``): see NEXT."""
    folder = topic_file(Path(state), topic).parent
    if read_object(idle_compaction.run_dir(state, topic) / idle_compaction.MARK).get("request_path"):
        return {"code": "compacting"}
    request = read_object(folder / compaction.FLAG)
    if request.get("at"):
        if request.get("failed"):
            return {"code": "failed"}
        if not request.get("idle"):
            return {"code": "pending"}
        return {"code": "idle" if compaction.left_for_idle(request) else "fallback"}
    if threshold <= 0:
        return {"code": "off"}
    if idle_after:
        return {"code": "compacted"}
    if tokens and tokens >= threshold:
        return {"code": "over"}
    return {"code": "below"}


def lead_next(state, topic, records, run, model, now) -> dict:
    """What a lead's next turn does to its session (``next``): rebuild on 24h idle or model change, else match an
    ordinary topic's manual compaction or native window headroom."""
    session = run[-1].get("session_id", "") if run else ""
    code, _ = project_lead.rebuild(state, topic, "", model, now, session, records=records)
    if code in LEAD_CODES:
        found = {"code": LEAD_CODES[code]}
        if code == "model":
            last = project_lead.previous_turn(state, topic, "", records=records) or {}
            found.update(before=model_name(str(last.get("model") or "")), after=model_name(model))
        return found
    ended = [record for record in run if record.get("status") not in RUNNING]
    return topic_next(state, topic, ended)


def topic_next(state, topic, ended: list) -> dict:
    """What an ordinary topic's next turn does: manual pre-turn compaction if requested, else window headroom status."""
    folder = topic_file(Path(state), topic).parent
    request = read_object(folder / compaction.FLAG)
    if request.get("at") and not request.get("idle"):
        return {"code": "pending"}
    if ended and context_high(ended[-1]):
        return {"code": "window_high"}
    return {"code": "below"}


def metrics_of(ended: list) -> dict:
    """Measured efficiency indicators from ``ended`` turns of the current session (v74): cache hit %, context delta,
    cumulative session tokens and carried memory count."""
    if not ended:
        return {}
    out = {}
    last = ended[-1]
    inp = _int(last.get("input_tokens"))
    cache = _nonneg(last.get("cache_read_tokens"))
    if inp > 0 and cache is not None:
        out["cache_hit"] = round(min(100.0, (cache / inp) * 100.0), 1)
    last_ctx = _int(last.get("context_tokens"))
    if last_ctx > 0:
        prev_ctx = next((_int(record.get("context_tokens")) for record in reversed(ended[:-1])
                         if _int(record.get("context_tokens")) > 0), 0)
        if prev_ctx > 0:
            out["delta"] = last_ctx - prev_ctx
    total = sum(_int(record.get("input_tokens")) + _int(record.get("output_tokens")) for record in ended)
    if total > 0:
        out["session_total"] = total
    mem_ids = last.get("memory_ids")
    if isinstance(mem_ids, list) and mem_ids:
        out["memory_count"] = len(mem_ids)
    return out


def breakdown_of(ended: list) -> dict | None:
    """Validate and pass through the latest ended turn's persisted ``context_breakdown`` summary (v74)."""
    if not ended:
        return None
    raw = ended[-1].get("context_breakdown")
    if not isinstance(raw, dict):
        return None
    total = _int(raw.get("total"))
    raw_items = raw.get("items")
    if total <= 0 or not isinstance(raw_items, list):
        return None
    items = []
    seen = set()
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        tok = _int(entry.get("tokens"))
        pct = _nonneg(entry.get("pct"))
        if key not in BREAKDOWN_KEYS or key in seen or tok <= 0 or pct is None or pct > 100:
            continue
        seen.add(key)
        row = {"key": key, "tokens": tok, "pct": pct}
        if entry.get("residual") is True:
            row["residual"] = True
        items.append(row)
    if not items:
        return None
    return {"estimated": True, "total": total, "items": items}


def health(state, topic, records, *, butler: bool, lead: bool | None = None, model: str = "", running: bool = False,
           now=None) -> dict:
    """The topic item's ``session`` (data contract v47 / v74) of the butler, a lead or an ordinary topic; {} before its
    first session."""
    is_lead = (not butler) if lead is None else bool(lead)
    run, before = run_of(records)
    if not run:
        return {}
    ended = [record for record in run if record.get("status") not in RUNNING]
    tokens = _int(ended[-1].get("context_tokens")) if ended else 0  # Where its next turn starts from (project_lead.rebuild reads it too).
    window = _int(ended[-1].get("context_window")) if ended else 0
    idle = read_object(topic_file(Path(state), topic).parent / idle_compaction.COMPACTED) if butler else {}
    count, at = compactions(run, idle)
    last_end = board_read.ended_at(run[-1])
    idle_after = bool(butler and idle.get("session_id") == run[-1].get("session_id") and isinstance(idle.get("at"), (int, float))
                      and last_end is not None and idle["at"] > last_end)
    if butler:
        mode = COMPACT
        threshold = butler_settings.load(state).compact_tokens
        found = {"code": "running"} if running else butler_next(state, topic, threshold, tokens, idle_after)
    elif is_lead:
        mode = WINDOW
        threshold = 0
        found = {"code": "running"} if running else lead_next(state, topic, records, run, model, now)
    else:
        mode = WINDOW
        threshold = 0
        found = {"code": "running"} if running else topic_next(state, topic, ended)
    what, when = NEXT[found["code"]]
    out = {"mode": mode, "threshold": threshold, "turns": len(run),
           "started_at": board_read.started_at(run[0]), "started_why": started_why(run[0], before),
           "compactions": count, "compacted_at": at, "tokens": tokens or None,
           "ended_at": None if running else last_end,
           "next": {**found, "what": what, "when": when}}
    if is_lead:
        out["idle_reset"] = project_lead.RESET_IDLE
    if window > 0:
        out["window"] = window
    metrics = metrics_of(ended)
    if metrics:
        out["metrics"] = metrics
    breakdown = breakdown_of(ended)
    if breakdown:
        out["breakdown"] = breakdown
    return out
