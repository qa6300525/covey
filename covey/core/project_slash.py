"""Feishu slash shortcuts to reach project leads directly (docs/usage.md, docs/feishu-app.md):

1. Fixed entry ``/p`` (aliases ``/lead``, ``/负责人``, ``/专项``):
   - ``/p`` alone opens a minimal picker card (recent activity quick buttons + dropdown inline send).
   - ``/p <keyword> <message>`` fuzzy-matches the chat's usable projects (active, paused, folded, and recently
     finished within ``projects.DONE_SHOWN``) with active/paused projects always ahead of recently finished and
     strictly ordered by latest real activity descending within each group, delivering straight to the matched
     lead (auto-reopening paused/folded/done), or opens a lightweight pick card on ambiguity / miss while
     preserving the owner's text, quote and attachments.
2. Dynamic Top-10 project commands:
   - Registered on Feishu's official ``/`` panel under compact 5-char ASCII names ``p<id4>`` (auto-expanding to
     5–6+ hex chars when 4-char prefixes collide in the same list) with clean Chinese project names in
     ``description`` (and concise state tags for non-active projects; verified server limits: up to 100 commands
     per app, command ``^[a-z][a-z0-9_-]{0,31}$``, description ``<= 100`` chars, icon ``chat_outlined``).
   - Embedding the project's short hex id makes routing immune to Feishu's ~5-minute client menu cache and
     guarantees stale clicks (including legacy ``/p_<slug>_<id4>`` and ``/p_<id6>`` commands during upgrades)
     never misdeliver to a different project.

Standard library and core only."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any

from covey.core import app_manifest, jobs, projects
from covey.core.state import epoch_seconds
from covey.core.text import cut

DEFAULT_TOP = 10
MAX_TOP = 10
SHORT_ID_MIN = 4
ICON_KEY = "chat_outlined"
FIXED_KEY = "project_talk_picker"
FIXED_COMMAND = "p"
ALIASES = ("p", "lead", "负责人", "专项")
ALIASES_LOWER = frozenset(a.lower() for a in ALIASES)
MANAGED_FILE = "project-slash.json"

VALID_CMD_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# Matches compact ``p<id4..12>`` plus legacy ``p_<slug>_<id4>`` / ``p_<id6>`` cached on Feishu clients.
DYNAMIC_RE = re.compile(r"^p(?:_(?:[a-z0-9_]+_)?)?([0-9a-f]{4,12})$")
DESC_MAX = 100
SLUG_MAX = 14

_SPACE = " \t\r\n" + app_manifest.SLASH_INVISIBLE
_SEP = ":："
_LEAD_TOKEN = re.compile(r"^[" + _SPACE + r"]*/([^\s/" + _SEP + app_manifest.SLASH_INVISIBLE + r"]+)")
_ARG_TOKEN = re.compile(r"^([^\s" + _SEP + app_manifest.SLASH_INVISIBLE + r"]+)")
_ASCII_WORDS = re.compile(r"[A-Za-z0-9]+")
_COMPACT_STRIP = re.compile(r"[\s\-_·•/\\:：,，。！？!?()（）【】\[\]「」《》]+")
_HEX_RE = re.compile(r"^[0-9a-f]{4,32}$")
_EN_STATE = {"停住": "Paused", "收起": "Folded", "已收尾": "Done"}


def top_limit(environ=None) -> int:
    """How many recently active projects to mirror onto Feishu's ``/`` command panel (0 when projects are off)."""
    return DEFAULT_TOP if projects.enabled(environ) else 0


def topic_activity_map(state_dir, records: list[dict[str, Any]]) -> dict[str, float]:
    """Latest job ``updated_at`` per topic referenced by non-cancelled ``records`` (lead + member topics).

    Uses ``jobs.directory_store`` indexed/carried fields (and ``file_cache`` when called inside
    ``file_cache.reading()``) so warm lookups take milliseconds without reading or copying job JSON files."""
    tids = {
        tid
        for record in records
        if projects.state_of(record) != projects.CANCELLED
        for tid in (record.get("lead_topic_id"), *(record.get("threads") or ()))
        if isinstance(tid, str) and tid
    }
    if not tids:
        return {}
    latest: dict[str, float] = {}

    def note(tid: str, raw_ts) -> None:
        ts = epoch_seconds(raw_ts) or 0.0
        if ts > latest.get(tid, 0.0):
            latest[tid] = ts

    def narrow(fields) -> bool:
        tid = str(fields.get("topic_id") or "")
        if tid not in tids:
            return False
        raw_ts = fields.get("updated_at")
        if raw_ts is None:
            return True  # Legacy .index without CARRIED updated_at: inspect full record in where().
        note(tid, raw_ts)
        return False

    def where(record) -> bool:
        tid = str(record.get("topic_id") or "")
        if tid in tids:
            raw_ts = record.get("updated_at")
            if raw_ts is None:
                raw_ts = record.get("created_at")
            note(tid, raw_ts)
        return False

    store = jobs.directory_store(jobs.records_dir(Path(state_dir)))
    store.query(where, narrow=narrow, topic_id=frozenset(tids))
    return latest


def activity_at(record: dict[str, Any], topic_activity: dict[str, float] | None = None) -> float:
    """Latest real activity timestamp of ``record``: project timestamps plus lead/member topics' latest jobs."""
    best = 0.0
    for key in ("updated_at", "owner_lead_at", "owner_at", "created_at"):
        val = record.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > best:
            best = float(val)
    if topic_activity:
        for tid in (record.get("lead_topic_id"), *(record.get("threads") or ())):
            if isinstance(tid, str) and tid:
                ts = topic_activity.get(tid, 0.0)
                if ts > best:
                    best = ts
    return best


def is_recent_done(record: dict[str, Any], now: float | None = None,
                   topic_activity: dict[str, float] | None = None) -> bool:
    """Whether ``record`` is a finished (``DONE``) project within the ``projects.DONE_SHOWN`` (14-day) window."""
    if projects.state_of(record) != projects.DONE:
        return False
    ref = time.time() if now is None else float(now)
    last = activity_at(record, topic_activity)
    return last > 0 and (ref - last) <= projects.DONE_SHOWN


def usable_projects(records: list[dict[str, Any]], now: float | None = None,
                    topic_activity: dict[str, float] | None = None) -> list[dict[str, Any]]:
    """Projects the owner can target via ``/p``: active, paused, folded, and recently finished (within 14 days).

    Active and paused/folded projects always rank ahead of recently finished projects; within each group,
    records are strictly ordered by latest real activity descending (excluding cancelled and older finished)."""
    ref = time.time() if now is None else float(now)
    kept = []
    for record in records:
        state = projects.state_of(record)
        if state in (projects.ACTIVE, projects.PAUSED):
            kept.append(record)
        elif state == projects.DONE and is_recent_done(record, now=ref, topic_activity=topic_activity):
            kept.append(record)
    kept.sort(key=lambda r: (
        1 if projects.state_of(r) == projects.DONE else 0,
        -activity_at(r, topic_activity),
        str(r.get("id") or ""),
    ))
    return kept


def top_projects(records: list[dict[str, Any]], limit: int | None = None, *, now: float | None = None,
                 topic_activity: dict[str, float] | None = None) -> list[dict[str, Any]]:
    """Top-N projects for Feishu's ``/`` command panel: active first, then recently finished within 14 days,
    strictly ordered by latest real activity descending within each group. Paused and folded projects are excluded
    from dynamic slash sync by default while staying reachable via ``/p`` (``usable_projects``)."""
    cap = top_limit() if limit is None else max(0, min(MAX_TOP, int(limit)))
    if cap <= 0:
        return []
    eligible = [r for r in usable_projects(records, now=now, topic_activity=topic_activity)
                if projects.state_of(r) != projects.PAUSED]
    return eligible[:cap]


def command_name(record: dict[str, Any], id_len: int = SHORT_ID_MIN) -> str:
    """Compact deterministic ASCII Feishu slash command name for ``record`` (``p<id4>`` by default).

    Uses ``id_len`` leading chars of the project hex id (minimum 4) so mobile ``/`` rows leave width for
    Chinese titles while staying immune to Feishu's ~5-minute client menu cache."""
    pid = str(record.get("id") or "").strip().lower()
    if not pid:
        return ""
    length = max(SHORT_ID_MIN, int(id_len))
    cmd = f"p{pid[:length]}"
    return cmd if VALID_CMD_RE.fullmatch(cmd) else ""


def legacy_command_name(record: dict[str, Any]) -> str:
    """Previous ``p_<slug>_<id4>`` / ``p_<id6>`` name, kept for managed cleanup and cache-window fallback."""
    # compat: feishu-slash-client-cache until v0.4
    pid = str(record.get("id") or "").strip().lower()
    if not pid:
        return ""
    words = [w.lower() for w in _ASCII_WORDS.findall(str(record.get("name") or ""))]
    slug_parts: list[str] = []
    total = 0
    for word in words:
        piece = word[:SLUG_MAX]
        add = len(piece) + (1 if slug_parts else 0)
        if slug_parts and total + add > SLUG_MAX:
            break
        slug_parts.append(piece)
        total += add
    slug = "_".join(slug_parts).strip("_")
    cmd = f"p_{slug}_{pid[:4]}" if slug else f"p_{pid[:6]}"
    if not VALID_CMD_RE.fullmatch(cmd):
        cmd = f"p_{pid[:6]}"
    return cmd if VALID_CMD_RE.fullmatch(cmd) else ""


def command_names(records: list[dict[str, Any]]) -> dict[str, str]:
    """Map each distinct project id in ``records`` to ``p<id4>``, expanding colliding prefixes to 5–6+ chars."""
    pids: list[str] = []
    seen: set[str] = set()
    for record in records:
        pid = str(record.get("id") or "").strip().lower()
        if pid and pid not in seen:
            seen.add(pid)
            pids.append(pid)
    names: dict[str, str] = {}
    for pid in pids:
        length = SHORT_ID_MIN
        while length < len(pid) and any(other != pid and other.startswith(pid[:length]) for other in pids):
            length += 1
        cmd = f"p{pid[:length]}"
        if VALID_CMD_RE.fullmatch(cmd):
            names[pid] = cmd
    return names


def command_spec(record: dict[str, Any], command: str = "") -> app_manifest.SlashCommand:
    """``SlashCommand`` spec to register ``record`` on Feishu's ``/`` panel (clean name, concise non-active tag)."""
    pid = str(record.get("id") or "")
    name = cut(record.get("name"), 36) or "专项"
    state = projects.state_of(record)
    if state == projects.ACTIVE:
        desc = cut(name, DESC_MAX)
        en_desc = cut(name, DESC_MAX)
    else:
        tag = state_word(record)
        en_tag = _EN_STATE.get(tag, "Ended")
        desc = cut(f"{name} · {tag}", DESC_MAX)
        en_desc = cut(f"{name} · {en_tag}", DESC_MAX)
    return app_manifest.SlashCommand(
        key=f"project:{pid}",
        command=command or command_name(record),
        label=name,
        description=desc,
        en_description=en_desc,
        icon_key=ICON_KEY,
    )


def command_specs(records: list[dict[str, Any]]) -> list[app_manifest.SlashCommand]:
    """Build ``SlashCommand`` specs for ``records`` in order with automatic short-id collision expansion."""
    names = command_names(records)
    specs: list[app_manifest.SlashCommand] = []
    seen_cmds: set[str] = set()
    for record in records:
        pid = str(record.get("id") or "").strip().lower()
        cmd = names.get(pid, "")
        if not cmd or cmd in seen_cmds:
            continue
        seen_cmds.add(cmd)
        specs.append(command_spec(record, command=cmd))
    return specs


def spec_fingerprint(spec: app_manifest.SlashCommand) -> str:
    """Content fingerprint of one slash spec so permanent-error blocks auto-clear when the project is renamed."""
    payload = [spec.command, spec.description, spec.en_description, spec.icon_key]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:16]


def specs_digest(specs: list[app_manifest.SlashCommand]) -> str:
    """Order-sensitive fingerprint of dynamic slash specs so membership, rename, state, or rank changes sync."""
    payload = [[s.command, s.description, s.en_description, s.icon_key] for s in specs]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:16]


def specs_content_digest(specs: list[app_manifest.SlashCommand]) -> str:
    """Order-insensitive fingerprint of dynamic slash specs to distinguish pure rank swaps from content changes."""
    payload = sorted([s.command, s.description, s.en_description, s.icon_key] for s in specs)
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:16]


def parse_slash(text: str) -> tuple[str, str, str] | None:
    """Parse a leading project slash command in ``text``.

    Returns ``("fixed", raw_cmd, rest)`` for ``/p`` / ``/lead`` / ``/负责人`` / ``/专项``,
    ``("dynamic", low_cmd, rest)`` for ``/p<id4..12>`` or legacy ``/p_<...>``, or ``None`` for any other text
    (including paths like ``/p/foo`` or unrelated commands like ``/projects`` or ``/proxy``)."""
    if not isinstance(text, str):
        return None
    m = _LEAD_TOKEN.match(text)
    if m is None:
        return None
    raw_cmd = m.group(1)
    after = text[m.end():]
    if after.startswith("/"):
        return None
    rest = after.lstrip(" \t" + app_manifest.SLASH_INVISIBLE)
    if rest and rest[0] in _SEP:
        rest = rest[1:]
    rest = rest.lstrip(_SPACE)
    low = raw_cmd.lower()
    if low in ALIASES_LOWER:
        return ("fixed", raw_cmd, rest)
    if DYNAMIC_RE.fullmatch(low):
        return ("dynamic", low, rest)
    return None


def _compact(text: str) -> str:
    return _COMPACT_STRIP.sub("", str(text or "").lower())


def match_query(records: list[dict[str, Any]], query: str, *, now: float | None = None,
                topic_activity: dict[str, float] | None = None) -> tuple[str, list[dict[str, Any]]]:
    """Match ``query`` against usable projects (active, paused, folded, and recently finished within 14 days),
    ordered strictly by latest real activity descending.

    Tiers (stops at first non-empty tier):
    1. Exact project id or hex id prefix (>= 4 chars)
    2. Exact normalized project name
    3. Case- and separator-insensitive substring of project name
    4. All whitespace-separated query tokens contained in project name

    Falls back to older ``done`` projects (> 14 days) only on exact id or exact full name, so archived projects
    never pollute everyday fuzzy matches. Returns ``("unique"|"ambiguous"|"none", matches)``."""
    cleaned = " ".join(str(query or "").split())
    if not cleaned:
        return ("none", [])
    ref = time.time() if now is None else float(now)
    pool = usable_projects(records, now=ref, topic_activity=topic_activity)
    low = cleaned.lower()
    compact_q = _compact(cleaned)
    tokens = [_compact(tok) for tok in cleaned.split() if _compact(tok)]

    def _finish(hits: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
        return ("unique" if len(hits) == 1 else "ambiguous", hits)

    if _HEX_RE.fullmatch(low):
        exact_id = [r for r in pool if str(r.get("id") or "").lower() == low]
        if exact_id:
            return _finish(exact_id)
        pref_id = [r for r in pool if str(r.get("id") or "").lower().startswith(low)]
        if pref_id:
            return _finish(pref_id)

    if compact_q:
        exact_name = [r for r in pool if _compact(r.get("name")) == compact_q]
        if exact_name:
            return _finish(exact_name)
        substr = [r for r in pool if compact_q in _compact(r.get("name"))]
        if substr:
            return _finish(substr)

    if len(tokens) >= 2:
        token_hits = [r for r in pool if all(tok in _compact(r.get("name")) for tok in tokens)]
        if token_hits:
            return _finish(token_hits)

    # Exact fallback onto older DONE projects (> 14 days) only.
    old_done = [r for r in records if projects.state_of(r) == projects.DONE
                and not is_recent_done(r, now=ref, topic_activity=topic_activity)]
    old_done.sort(key=lambda r: (-activity_at(r, topic_activity), str(r.get("id") or "")))
    if _HEX_RE.fullmatch(low):
        exact_done_id = [r for r in old_done if str(r.get("id") or "").lower() == low]
        if exact_done_id:
            return _finish(exact_done_id)
    if compact_q:
        exact_done_name = [r for r in old_done if _compact(r.get("name")) == compact_q]
        if exact_done_name:
            return _finish(exact_done_name)

    return ("none", [])


def _pop_token(text: str) -> tuple[str, str, str]:
    """Split ``text`` into ``(token, consumed_raw, remaining)`` around whitespace or ``:``/``：``."""
    m = _ARG_TOKEN.match(text)
    if m is None:
        return ("", "", text)
    tok = m.group(1)
    after = text[m.end():]
    sep_after = after.lstrip(" \t" + app_manifest.SLASH_INVISIBLE)
    if sep_after and sep_after[0] in _SEP:
        cut_idx = len(after) - len(sep_after) + 1
        rem = after[cut_idx:].lstrip(_SPACE)
        return (tok, text[:m.end() + cut_idx], rem)
    rem = after.lstrip(_SPACE)
    return (tok, text[:m.end()], rem)


def split_fixed_args(records: list[dict[str, Any]], rest: str, *, now: float | None = None,
                     topic_activity: dict[str, float] | None = None) -> tuple[str, str, list[dict[str, Any]], str, int]:
    """Split arguments after ``/p`` into ``(status, keyword, matches, body_text, kw_tokens_used)``.

    Starts with the first token as the project keyword. When the first token is ambiguous (or misses)
    and combining with the second token narrows to a smaller non-empty set of matches, consumes both
    tokens as the keyword; otherwise keeps the rest untouched as the message body."""
    cleaned = str(rest or "").lstrip(_SPACE)
    if not cleaned:
        return ("none", "", [], "", 0)
    kw1, _, body1 = _pop_token(cleaned)
    if not kw1:
        return ("none", "", [], cleaned, 0)
    status1, hits1 = match_query(records, kw1, now=now, topic_activity=topic_activity)
    if status1 != "unique" and body1:
        kw2, _, body2 = _pop_token(body1)
        if kw2:
            combined = f"{kw1} {kw2}"
            status2, hits2 = match_query(records, combined, now=now, topic_activity=topic_activity)
            if hits2 and (not hits1 or len(hits2) < len(hits1)):
                return (status2, combined, hits2, body2, 2)
    return (status1, kw1, hits1, body1, 1)


def _strip_lead_text(text: str, kw_tokens: int = 0) -> str | None:
    """Strip ``/<cmd>`` and ``kw_tokens`` leading keyword tokens from ``text``; None if ``text`` has no command."""
    parsed = parse_slash(text)
    if parsed is None:
        return None
    _, _, rest = parsed
    rem = rest
    for _ in range(kw_tokens):
        _, _, rem = _pop_token(rem)
    return rem


def strip_command_content(content: str, kw_tokens: int = 0) -> str:
    """Strip the leading project slash command (and ``kw_tokens`` matched keyword tokens) from raw Feishu
    event ``content`` (plain text, ``<p>…</p>``, JSON text or post) while preserving images, files and lines."""
    if not isinstance(content, str):
        return content
    try:
        parsed = json.loads(content)
    except ValueError:
        parsed = None
    if isinstance(parsed, (dict, list)):
        done: list[bool] = []

        def walk(node):
            if done:
                return node
            if isinstance(node, dict):
                text = node.get("text")
                if isinstance(text, str):
                    stripped = _strip_lead_text(text, kw_tokens=kw_tokens)
                    if stripped is not None:
                        done.append(True)
                        return {**node, "text": stripped}
                return {k: walk(v) for k, v in node.items()}
            if isinstance(node, list):
                return [walk(v) for v in node]
            return node

        changed = walk(parsed)
        return json.dumps(changed, ensure_ascii=False) if done else content

    # Plain string or lark-cli "<p>/p kw body</p>".
    lead_tag = ""
    work = content
    m_tag = re.match(r"^(\s*<p>)", work)
    if m_tag:
        lead_tag = m_tag.group(1)
        work = work[m_tag.end():]
    stripped = _strip_lead_text(work, kw_tokens=kw_tokens)
    if stripped is None:
        return content
    return f"{lead_tag}{stripped}" if lead_tag else stripped


def resolve_dynamic(records: list[dict[str, Any]], managed: dict[str, Any], cmd: str) -> dict[str, Any] | None:
    """Resolve a dynamic ``/p<id>`` (or legacy ``/p_<...>``) command to a project record in ``records`` (same chat).

    Checks the managed map first, then current collision-aware short names, then the embedded hex id suffix
    (with legacy slug tie-breaking) so clicks made during Feishu's 5-minute client menu cache still route right."""
    low = str(cmd or "").strip().lower()
    m = DYNAMIC_RE.fullmatch(low)
    if m is None:
        return None
    by_id = {str(r.get("id") or "").lower(): r for r in records if r.get("id")}
    entry = managed.get(low) if isinstance(managed, dict) else None
    if isinstance(entry, dict):
        pid = str(entry.get("project_id") or "").lower()
        if pid in by_id:
            return by_id[pid]
    for pid, name in command_names(records).items():
        if name == low and pid in by_id:
            return by_id[pid]
    suffix = m.group(1)
    if suffix:
        hits = [r for pid, r in by_id.items() if pid.startswith(suffix)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            legacy_hits = [r for r in hits if legacy_command_name(r) == low]
            if len(legacy_hits) == 1:
                return legacy_hits[0]
    return None


def state_word(record: dict[str, Any]) -> str:
    """Short user-facing state label for a project row in slash picker/disambiguation cards."""
    state = projects.state_of(record)
    if state == projects.ACTIVE:
        return "在做"
    if state == projects.PAUSED:
        return "收起" if projects.folded(record) else "停住"
    if state == projects.DONE:
        return "已收尾"
    return "已结束"
