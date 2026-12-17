"""话题内多模型讨论的数据与存储（<state>/topics/<topic>/councils/<id>.json）：记录一次多模型评审/互评的参与者、各轮发言与状态。

Pure data and atomic JSON persistence; no model invocation or network call lives here (app/model_council.py runs the models).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from covey.core.locks import resource_lock
from covey.core.state import ensure_private_dir, epoch_seconds, read_json, read_object, write_json

FOLDER = "councils"
MAX_PARTICIPANTS = 4
MAX_ROUNDS = 2
MAX_KEPT_PER_TOPIC = 8
ENTRY_BODY_CHARS = 16000
MESSAGE_BODY_CHARS = 12000
CONTEXT_FILE_CHARS = 48000
MAX_MESSAGES = 80
MODES = ("classic", "chatroom")
ACTIVE_STATUSES = ("running", "awaiting_owner", "synthesizing")
RUNNING_STATUSES = ("running", "synthesizing")
ANGLES = ("balanced", "critique", "architecture")
ANGLE_LABELS = {
    "balanced": "均等评审",
    "critique": "挑刺与风险",
    "architecture": "架构与落地",
}
DECIDE_POLICIES = ("always", "on_consensus", "never")
PRESETS: dict[str, dict[str, Any]] = {
    "quick": {
        "label": "快速把关",
        "rounds": 1,
        "skip_framing": True,
        "default_guests": 2,
        "decide_policy": "always",
        "role_split": False,
    },
    "debate": {
        "label": "方案辩论",
        "rounds": 2,
        "skip_framing": False,
        "default_guests": 3,
        "decide_policy": "on_consensus",
        "role_split": False,
    },
    "deep": {
        "label": "深度共创",
        "rounds": 2,
        "skip_framing": False,
        "default_guests": 3,
        "decide_policy": "on_consensus",
        "role_split": True,
    },
}


def resolve_decide_policy(
    *,
    decide_policy: str = "",
    auto_decide: bool | None = None,
    preset: str = "",
    mode: str = "classic",
) -> str:
    """Resolve three-state ``decide_policy`` (always|on_consensus|never) with backward-compatible bool ``auto_decide``."""
    raw = str(decide_policy or "").strip().lower()
    if raw in DECIDE_POLICIES:
        return raw
    if auto_decide is True:
        return "always"
    if auto_decide is False:
        return "never"
    p = PRESETS.get(str(preset or "").strip().lower())
    if p is not None:
        return str(p["decide_policy"])
    return "always" if mode != "chatroom" else "never"

_CACHE_LOCK = threading.Lock()
_LIST_CACHE: dict[str, tuple[tuple[int, int], tuple[tuple[str, int, int, int], ...], list[dict[str, Any]]]] = {}
_ACTIVE_RESCAN_SECONDS = 30.0
# state_key -> (root_stamp, scanned_at, council_topics, dir_sig, running_topics, synth_checks)
_ACTIVE_CACHE: dict[str, tuple[tuple[int, int], float, tuple[str, ...], tuple[tuple[str, int, int], ...], set[str], list[tuple[str, str]]]] = {}


def _invalidate_cache(state_dir: Path | str, topic_id: str | None = None) -> None:
    state_key = str(Path(state_dir).resolve())
    with _CACHE_LOCK:
        _ACTIVE_CACHE.pop(state_key, None)
        if topic_id is not None:
            _LIST_CACHE.pop(str(councils_dir(state_dir, topic_id)), None)


def councils_dir(state_dir: Path | str, topic_id: str) -> Path:
    return Path(state_dir) / "topics" / str(topic_id) / FOLDER


def council_path(state_dir: Path | str, topic_id: str, council_id: str) -> Path:
    safe_id = "".join(ch for ch in str(council_id) if ch.isalnum() or ch in ("-", "_"))[:96]
    if not safe_id:
        raise ValueError("council_id 不合法")
    return councils_dir(state_dir, topic_id) / f"{safe_id}.json"


def _clip(text: Any, limit: int = ENTRY_BODY_CHARS) -> str:
    raw = str(text or "")
    if len(raw) <= limit:
        return raw
    return raw[: limit - 16] + "\n\n（内容过长，已截断）"


def save_council(state_dir: Path | str, topic_id: str, record: dict[str, Any]) -> Path:
    path = council_path(state_dir, topic_id, str(record.get("id") or ""))
    ensure_private_dir(path.parent)
    with resource_lock('record', path.absolute()):
        current = read_json(path, {})
        # A late worker flush or an owner stop can race the Bridge settling the synthesis.
        if current.get('status') not in ('done', 'stopped', 'failed'):
            disk_card = current.get('card')
            if isinstance(disk_card, dict) and disk_card:
                mem_card = record.get('card') if isinstance(record.get('card'), dict) else {}
                merged_card = {**disk_card, **{k: v for k, v in mem_card.items() if v not in ("", None, 0)}}
                if int(disk_card.get("sequence") or 0) > int(merged_card.get("sequence") or 0):
                    merged_card["sequence"] = int(disk_card["sequence"])
                record = {**record, "card": merged_card}
            disk_seq = int(current.get("message_seq") or 0)
            mem_seq = int(record.get("message_seq") or 0)
            if disk_seq > mem_seq:
                record = {**record, "message_seq": disk_seq}
            write_json(path, record, ensure_ascii=False)
    _invalidate_cache(state_dir, topic_id)
    return path


def mutate_council(
    state_dir: Path | str,
    topic_id: str,
    council_id: str,
    mutator,
) -> tuple[bool, dict[str, Any] | None, Any]:
    """Atomically load, mutate under the council record lock, and persist when ``mutator`` requests a write."""
    path = council_path(state_dir, topic_id, str(council_id or ""))
    ensure_private_dir(path.parent)
    changed = False
    result: Any = None
    saved: dict[str, Any] | None = None
    with resource_lock("record", path.absolute()):
        current = read_json(path, {})
        if not isinstance(current, dict) or not current.get("id"):
            return False, None, None
        res = mutator(current)
        if isinstance(res, tuple) and len(res) == 2:
            should_write, result = bool(res[0]), res[1]
        else:
            should_write, result = bool(res), res
        if should_write:
            write_json(path, current, ensure_ascii=False)
            changed = True
        saved = dict(current)
    if changed:
        _invalidate_cache(state_dir, topic_id)
    return changed, saved, result


def load_council(state_dir: Path | str, topic_id: str, council_id: str) -> dict[str, Any] | None:
    path = council_path(state_dir, topic_id, council_id)
    if not path.is_file():
        return None
    data = read_object(path)
    return data if isinstance(data, dict) and data.get("id") else None


def list_councils(state_dir: Path | str, topic_id: str, *, limit: int = MAX_KEPT_PER_TOPIC) -> list[dict[str, Any]]:
    folder = councils_dir(state_dir, topic_id)
    try:
        dir_st = folder.stat()
    except OSError:
        return []
    dir_stamp = (dir_st.st_ino, dir_st.st_mtime_ns, dir_st.st_size)
    cache_key = str(folder)
    with _CACHE_LOCK:
        cached = _LIST_CACHE.get(cache_key)
        if cached is not None and cached[0] == dir_stamp:
            rows = cached[2]
            return [dict(r) for r in (rows[-limit:] if len(rows) > limit else rows)]
    try:
        file_entries: list[tuple[str, int, int, int]] = []
        with os.scandir(folder) as it:
            for entry in it:
                if not entry.name.endswith(".json") or entry.name.startswith("."):
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                file_entries.append((entry.name, st.st_ino, st.st_mtime_ns, st.st_size))
    except OSError:
        return []
    file_entries.sort(key=lambda item: item[2], reverse=True)
    sig = tuple(file_entries[: max(limit * 2, 16)])
    with _CACHE_LOCK:
        cached = _LIST_CACHE.get(cache_key)
        if cached is not None and cached[1] == sig:
            _LIST_CACHE[cache_key] = (dir_stamp, sig, cached[2])
            rows = cached[2]
            return [dict(r) for r in (rows[-limit:] if len(rows) > limit else rows)]
    rows = []
    for name, _, _, _ in sig:
        data = read_object(folder / name)
        if isinstance(data, dict) and data.get("id"):
            rows.append(data)
    rows.sort(key=lambda r: float(r.get("created_at") or 0.0))
    with _CACHE_LOCK:
        if len(_LIST_CACHE) > 256:
            _LIST_CACHE.clear()
        _LIST_CACHE[cache_key] = (dir_stamp, sig, rows)
    return [dict(r) for r in (rows[-limit:] if len(rows) > limit else rows)]


def active_topic_ids(state_dir: Path | str) -> set[str]:
    """Return topic IDs that currently have an active multi-model council."""
    from covey.core.jobs import topic_job_records
    from covey.core.statuses import RUNNING

    state = Path(state_dir)
    topics_root = state / "topics"
    try:
        root_st = topics_root.stat()
    except OSError:
        return set()
    root_stamp = (root_st.st_ino, root_st.st_mtime_ns)
    state_key = str(state.resolve())

    # Collect (topic_id, councils_dir_ino, councils_dir_mtime_ns) cheaply via scandir/stat without reading JSON.
    now_mono = time.monotonic()
    with _CACHE_LOCK:
        cached = _ACTIVE_CACHE.get(state_key)

    dir_stamps: list[tuple[str, int, int]] = []
    if cached is not None and cached[0] == root_stamp and (now_mono - cached[1]) < _ACTIVE_RESCAN_SECONDS:
        # Fast path: topics_root did not change and rescan window active; only stat known council dirs.
        council_topics = cached[2]
        for topic_id in council_topics:
            try:
                cst = (topics_root / topic_id / FOLDER).stat()
            except OSError:
                continue
            dir_stamps.append((topic_id, cst.st_ino, cst.st_mtime_ns))
        scanned_at = cached[1]
    else:
        try:
            with os.scandir(topics_root) as it:
                for entry in it:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    cdir = Path(entry.path) / FOLDER
                    try:
                        cst = cdir.stat()
                    except OSError:
                        continue
                    dir_stamps.append((entry.name, cst.st_ino, cst.st_mtime_ns))
        except OSError:
            return set()
        dir_stamps.sort()
        council_topics = tuple(t for t, _, _ in dir_stamps)
        scanned_at = now_mono

    dir_sig = tuple(dir_stamps)
    if cached is not None and cached[0] == root_stamp and cached[3] == dir_sig:
        running_topics, synth_checks = cached[4], cached[5]
        active = set(running_topics)
        for topic_id, sjid in synth_checks:
            if topic_id in active:
                continue
            jobs = topic_job_records(state, topic_id)
            sjob = next((r for r in jobs if str(r.get("job_id") or "") == sjid), None)
            if sjob is None or sjob.get("status") in RUNNING:
                active.add(topic_id)
        return active

    running_topics: set[str] = set()
    synth_checks: list[tuple[str, str]] = []
    try:
        for topic_id, _, _ in dir_stamps:
            folder = topics_root / topic_id / FOLDER
            for path in folder.glob("*.json"):
                data = read_object(path)
                if not isinstance(data, dict):
                    continue
                st = data.get("status")
                if st in ("running", "awaiting_owner"):
                    running_topics.add(topic_id)
                    break
                if st == "synthesizing":
                    sjid = str(data.get("synth_job_id") or "")
                    if not sjid:
                        running_topics.add(topic_id)
                        break
                    synth_checks.append((topic_id, sjid))
    except OSError:
        return running_topics

    with _CACHE_LOCK:
        if len(_ACTIVE_CACHE) > 32:
            _ACTIVE_CACHE.clear()
        _ACTIVE_CACHE[state_key] = (root_stamp, scanned_at, council_topics, dir_sig, set(running_topics), list(synth_checks))

    active = set(running_topics)
    for topic_id, sjid in synth_checks:
        if topic_id in active:
            continue
        jobs = topic_job_records(state, topic_id)
        sjob = next((r for r in jobs if str(r.get("job_id") or "") == sjid), None)
        if sjob is None or sjob.get("status") in RUNNING:
            active.add(topic_id)
    return active


def _record_is_running(state: Path, topic_id: str, data: dict[str, Any], jobs_holder: list[list[dict[str, Any]] | None]) -> bool:
    from covey.core.jobs import topic_job_records
    from covey.core.statuses import RUNNING

    st = data.get("status")
    if st == "running":
        return True
    if st == "synthesizing":
        sjid = str(data.get("synth_job_id") or "")
        if not sjid:
            return True
        if jobs_holder[0] is None:
            jobs_holder[0] = topic_job_records(state, topic_id)
        sjob = next((r for r in jobs_holder[0] if str(r.get("job_id") or "") == sjid), None)
        if sjob is None or sjob.get("status") in RUNNING:
            return True
    return False


def _record_is_active(state: Path, topic_id: str, data: dict[str, Any], jobs_holder: list[list[dict[str, Any]] | None]) -> bool:
    if data.get("status") == "awaiting_owner":
        return True
    return _record_is_running(state, topic_id, data, jobs_holder)


def running_council_ids(state_dir: Path | str, topic_id: str) -> list[str]:
    """Return council IDs for ``topic_id`` that are actively executing or synthesizing (excludes ``awaiting_owner``)."""
    tid = str(topic_id or "").strip()
    if not tid:
        return []
    rows = list_councils(state_dir, tid)
    if not rows:
        return []
    state = Path(state_dir)
    jobs_holder: list[list[dict[str, Any]] | None] = [None]
    out: list[str] = []
    for data in rows:
        cid = str(data.get("id") or "").strip()
        if cid and _record_is_running(state, tid, data, jobs_holder):
            out.append(cid)
    return out


def is_council_running(state_dir: Path | str, topic_id: str, council_id: str) -> bool:
    """Whether one specific council ``council_id`` in ``topic_id`` is actively running or synthesizing."""
    tid = str(topic_id or "").strip()
    cid = str(council_id or "").strip()
    if not tid or not cid:
        return False
    data = load_council(state_dir, tid, cid)
    if not isinstance(data, dict):
        return False
    jobs_holder: list[list[dict[str, Any]] | None] = [None]
    return _record_is_running(Path(state_dir), tid, data, jobs_holder)


def topic_council_running(state_dir: Path | str, topic_id: str) -> bool:
    """Whether ``topic_id`` currently has a multi-model council actively executing or synthesizing."""
    return bool(running_council_ids(state_dir, topic_id))


def awaiting_owner_councils(state_dir: Path | str, *, chat_id: str = "") -> dict[str, dict[str, Any]]:
    """Return ``topic_id -> newest awaiting_owner council record`` for ``chat_id`` (excluding retired topics)."""
    state = Path(state_dir)
    topics_root = state / "topics"
    found: dict[str, dict[str, Any]] = {}
    try:
        with os.scandir(topics_root) as it:
            for entry in it:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                cdir = Path(entry.path) / FOLDER
                if not cdir.is_dir():
                    continue
                topic_id = entry.name
                rows = list_councils(state, topic_id)
                waiting = [row for row in rows if row.get("status") == "awaiting_owner"]
                if not waiting:
                    continue
                tdata = read_object(Path(entry.path) / "topic.json")
                if tdata.get("retired"):
                    continue
                if chat_id and tdata.get("chat_id") != chat_id:
                    continue
                newest = max(
                    waiting,
                    key=lambda row: (float(row.get("updated_at") or 0.0), float(row.get("created_at") or 0.0)),
                )
                found[topic_id] = newest
    except OSError:
        return found
    return found


_COUNCIL_ID_PATTERN = r"mc-[A-Za-z0-9][A-Za-z0-9_-]{3,95}"
_COUNCIL_ID_RE = re.compile(rf"(?<![A-Za-z0-9_-]){_COUNCIL_ID_PATTERN}(?![A-Za-z0-9_-])")
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_BLOCKQUOTE_LINE_RE = re.compile(r"(?m)^\s*>.*$")
_PURE_ID_ONLY_RE = re.compile(rf"^\s*{_COUNCIL_ID_PATTERN}\s*$")
_QUOTED_SPAN_RE = re.compile(
    r"「([^」]*)」|『([^』]*)』|“([^”]*)”|‘([^’]*)’|\"([^\"]*)\"|`([^`]*)`"
)
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?\n；;]+")
_SUBCLAUSE_SPLIT_RE = re.compile(r"[，,]+")
_RESOLVE_DELEGATE_PATTERNS = (
    # Pattern 1a: explicit execution verb ("完成/执行/做完/核查...状态并完成") governing resolution/finalization.
    re.compile(
        r"(?:请|请你|麻烦|帮我|帮忙|直接|立即|立刻|一并)?"
        r"(?:完成|执行|进行|做完|一并完成|"
        rf"核查\s*(?:其|(?:该场|这场|本场|上述)?(?:多模型讨论室|多模型讨论|讨论室)?\s*(?:{_COUNCIL_ID_PATTERN})?)?\s*状态并完成)"
        r"\s*(?:该场|这场|本场|上述)?(?:多模型讨论室|多模型讨论|讨论室)?\s*"
        rf"(?:{_COUNCIL_ID_PATTERN})?\s*(?:的)?\s*"
        r"(?:终裁定案|定案收口|终裁|定案|收口|结案)"
    ),
    # Pattern 1b: explicit closing verb ("请/直接/一并 + 收口/终裁/关闭") directly governing a council or council ID.
    re.compile(
        r"(?:请|请你|麻烦|帮我|帮忙|直接|立即|立刻|一并)"
        r"(?:收口|终裁|定案|结案|关闭)"
        r"\s*(?:该场|这场|本场|上述)?(?:(?:多模型讨论室|多模型讨论|讨论室)\s*)?"
        rf"(?:{_COUNCIL_ID_PATTERN})?"
    ),
    # Pattern 2: council subject directly followed by an affirmative delegation imperative (no intervening negation/inspection).
    re.compile(
        rf"(?:(?:多模型讨论室|多模型讨论|讨论室)\s*(?:{_COUNCIL_ID_PATTERN})?|{_COUNCIL_ID_PATTERN})\s*"
        r"(?:请你|请|直接|立即|立刻|现在|一并)"
        r"(?:完成|执行|进行|做完)?\s*"
        r"(?:终裁定案|定案收口|终裁|定案|收口|结案)"
    ),
)
_RESOLVE_ACTION_END_RE = re.compile(r"(?:终裁定案|定案收口|终裁|定案|收口|结案|关闭(?:该场|这场|本场)?(?:多模型讨论室|多模型讨论|讨论室))")
_RESOLVE_COUNCIL_NOUN_RE = re.compile(r"(?:多模型讨论|讨论室)")
_RESOLVE_CONFLICT_OR_HOLD_RE = re.compile(
    r"(?:(?:不|别|勿|莫|未|暂不|先不|先别|暂缓|延后|推迟|不要|无需|不用|不必|无须|暂停|停止|禁止|切勿).{0,8}"
    r"(?:定案|收口|终裁|结案|关闭|关掉|关了|关$|执行|处理))"
    r"|(?:(?:等|待|留给|交由|交给|由|请)(?:我|本人|主人|用户).{0,8}(?:确认|拍板|决定|定夺|审批|回复|表态|处理|定案|收口))"
    r"|(?:(?:留给|交回给|归)(?:我|本人|主人|用户))"
    r"|(?:(?:我|本人|主人|用户)(?:自己|亲自|来|自行)?(?:拍板|决定|定夺|确认|收口|定案|终裁|处理))"
    r"|(?:(?:我|本人|主人|用户)(?:自己|亲自|来)定)"
    r"|(?:(?:仍在|仍)等你拍板|保留待决|保留等待|先留着)"
    r"|(?:(?:仅|只)(?:校对|核对|查看|查阅|引用|检查|阅读|看))"
    r"|(?:(?:是否|能否|能不能|要不要|可不可以).{0,16}(?:定案|收口|终裁|结案|关闭))"
)
_SYNTH_MSG_PREFIXES = ("council-synth-", "web-council-synth-")


def _parse_resolve_directive(directive: str) -> tuple[list[str], set[str], bool, bool]:
    """Parse ``directive`` sentence-by-sentence and clause-by-clause into:
    ``(delegated_ids, blocked_ids, has_unnumbered_delegation, global_hold)``.

    Each explicitly delegated council ID must come strictly from the same delegating clause (never harvested
    across other sentences/clauses). Owner-reservation, negation, deferral, inspection, or conflict clauses
    block their named IDs (or set ``global_hold`` when scope is unnumbered/ambiguous)."""
    delegated_ids: list[str] = []
    blocked_ids: set[str] = set()
    has_unnumbered_delegation = False
    global_hold = False
    if not directive:
        return delegated_ids, blocked_ids, has_unnumbered_delegation, global_hold

    for raw_sentence in _SENTENCE_SPLIT_RE.split(directive):
        sentence = raw_sentence.strip()
        if not sentence:
            continue
        subclauses = [s.strip() for s in _SUBCLAUSE_SPLIT_RE.split(sentence) if s.strip()]
        sentence_has_council_noun = bool(_RESOLVE_COUNCIL_NOUN_RE.search(sentence))
        sentence_ids = list(dict.fromkeys(_COUNCIL_ID_RE.findall(sentence)))

        # Pass 1: identify hold / owner-reservation / negation / conflict subclauses first.
        hold_indices: set[int] = set()
        for idx, sub in enumerate(subclauses):
            if not _RESOLVE_CONFLICT_OR_HOLD_RE.search(sub):
                continue
            hold_indices.add(idx)
            sub_ids = list(dict.fromkeys(_COUNCIL_ID_RE.findall(sub)))
            if sub_ids:
                blocked_ids.update(sub_ids)
            elif len(sentence_ids) == 1:
                blocked_ids.update(sentence_ids)
            else:
                blocked_ids.update(sentence_ids)
                global_hold = True

        # Pass 2: collect explicit delegations strictly scoped to each non-hold subclause.
        for idx, sub in enumerate(subclauses):
            if idx in hold_indices:
                continue
            if not _RESOLVE_ACTION_END_RE.search(sub):
                continue
            sub_ids = list(dict.fromkeys(_COUNCIL_ID_RE.findall(sub)))
            if not (sub_ids or _RESOLVE_COUNCIL_NOUN_RE.search(sub) or sentence_has_council_noun):
                continue

            matched_spans: list[str] = []
            for pat in _RESOLVE_DELEGATE_PATTERNS:
                for m in pat.finditer(sub):
                    matched = m.group(0)
                    if not _RESOLVE_ACTION_END_RE.search(matched):
                        continue
                    prefix = sub[max(0, m.start() - 6):m.start()]
                    if re.search(r"(?:不|别|勿|莫|未|暂|缓|免|无|非|否|看|查|检|读|问)$", prefix):
                        continue
                    matched_spans.append(matched)
            if not matched_spans:
                continue

            if sub_ids:
                span_ids: list[str] = []
                for span in matched_spans:
                    for cid in _COUNCIL_ID_RE.findall(span):
                        if cid not in span_ids:
                            span_ids.append(cid)
                if span_ids:
                    for cid in span_ids:
                        if cid not in delegated_ids:
                            delegated_ids.append(cid)
                elif len(sub_ids) == 1:
                    if sub_ids[0] not in delegated_ids:
                        delegated_ids.append(sub_ids[0])
            elif sentence_has_council_noun and not sentence_ids:
                has_unnumbered_delegation = True

    return delegated_ids, blocked_ids, has_unnumbered_delegation, global_hold


def _strip_quoted_text(text: str) -> str:
    """Remove quoted sentences, blockquotes, and fenced code blocks so quoted words never authorize council closure,
    while preserving standalone quoted/backticked council ID tokens so explicit ID targeting works uniformly."""
    cleaned = _FENCED_CODE_RE.sub(" ", text)
    cleaned = _BLOCKQUOTE_LINE_RE.sub(" ", cleaned)

    def _replace_quote(match: re.Match[str]) -> str:
        inner = next((g for g in match.groups() if g is not None), "")
        if _PURE_ID_ONLY_RE.match(inner):
            return f" {inner.strip()} "
        return " "

    return _QUOTED_SPAN_RE.sub(_replace_quote, cleaned)


def is_owner_only_decision(record: dict[str, Any] | None) -> bool:
    """Whether an ``awaiting_owner`` council requires an explicit owner decision and must never be closed by a model turn."""
    if not isinstance(record, dict):
        return False
    flag = record.get("owner_only_decision")
    if isinstance(flag, bool):
        return flag
    if str(record.get("decide_policy") or "").strip().lower() == "never":
        return True
    for msg in reversed(record.get("messages") or ()):
        if isinstance(msg, dict) and msg.get("role") == "moderator" and msg.get("stage") == "awaiting_owner":
            if "需你拍板的核心分歧" in str(msg.get("body") or ""):
                return True
            break
    return False


def authorized_resolve_councils_for_turn(
    state_dir: Path | str,
    topic_id: str,
    *,
    message_id: str = "",
    user_text: str = "",
    prompt_text: str = "",
    turn_source_record: dict[str, Any] | None = None,
    explicit_ids: Any = None,
) -> list[str]:
    """System-verified list of ``awaiting_owner`` council IDs that this turn is authorized to resolve.

    Prefers structured authorization (synthesis turn or system-recorded ``explicit_ids``). For natural-language
    turn instructions, strips quoted/cited text first, rejects non-executing/proofreading/ambiguous turns, and
    never falls back to another council when an explicit ``mc-...`` ID is named."""
    tid = str(topic_id or "").strip()
    if not tid:
        return []
    if turn_source_record is not None:
        from covey.core import turn_source

        behavior = turn_source.behavior(turn_source_record)
        if not behavior.own_delivery or behavior.read_only:
            return []
    all_awaiting = [
        row
        for row in list_councils(state_dir, tid)
        if row.get("status") == "awaiting_owner" and str(row.get("id") or "").strip()
    ]
    if not all_awaiting:
        return []
    candidates = [row for row in all_awaiting if not is_owner_only_decision(row)]
    if not candidates:
        return []
    by_id = {str(row["id"]).strip(): row for row in candidates}

    out: list[str] = []
    seen: set[str] = set()

    def _add(cid: str) -> None:
        if cid in by_id and cid not in seen:
            seen.add(cid)
            out.append(cid)

    # 1. Structured authorization: synthesis turn or explicit system-recorded IDs.
    mid = str(message_id or "").strip()
    for pref in _SYNTH_MSG_PREFIXES:
        if mid.startswith(pref):
            _add(mid[len(pref):])

    if isinstance(explicit_ids, (list, tuple, set)):
        for item in explicit_ids:
            cid = str(item or "").strip()
            if cid:
                _add(cid)
    if out:
        return out

    # 2. Current-turn directive text (detect any raw council ID BEFORE quote stripping so we never fall back).
    raw_text = "\n".join(part for part in (str(user_text or ""), str(prompt_text or "")) if part.strip()).strip()
    raw_named_ids = list(dict.fromkeys(_COUNCIL_ID_RE.findall(raw_text)))
    directive = _strip_quoted_text(raw_text).strip()
    delegated_ids, blocked_ids, has_unnumbered_delegation, global_hold = _parse_resolve_directive(directive)
    if global_hold:
        return []

    # If the raw text mentions ANY council ID (even quoted or adjacent to Chinese), NEVER fall back to another council.
    # Each authorized ID must come strictly from an explicit delegating clause for that ID, and must not be blocked.
    if raw_named_ids:
        for cid in delegated_ids:
            if cid not in blocked_ids:
                _add(cid)
        return out

    # Without any ID in the raw text, only allow unambiguous single-awaiting-council topics (no competing awaiting_owner).
    if has_unnumbered_delegation and len(all_awaiting) == 1 and len(by_id) == 1:
        _add(next(iter(by_id)))
    return out


def council_resolve_note(authorized_ids: list[str]) -> str:
    """Turn prompt note listing the exact council IDs authorized for resolution in this turn."""
    ids = [str(cid or "").strip() for cid in authorized_ids if str(cid or "").strip()]
    if not ids:
        return ""
    joined = "、".join(ids)
    example = json.dumps(ids, ensure_ascii=False)
    return (
        f"本轮系统获准定案的多模型讨论室：{joined}。"
        f"若你本轮已完成该场定案且无需主人再拍板，在检查点写 \"resolved_councils\": {example} 按编号收口；"
        "若仅引用讨论内容或仍需主人决定，不要填写 resolved_councils。"
    )


def active_council_ids(state_dir: Path | str, topic_id: str) -> list[str]:
    """Return active council IDs for ``topic_id`` in chronological order."""
    tid = str(topic_id or "").strip()
    if not tid:
        return []
    rows = list_councils(state_dir, tid)
    if not rows:
        return []
    state = Path(state_dir)
    jobs_holder: list[list[dict[str, Any]] | None] = [None]
    out: list[str] = []
    for data in rows:
        cid = str(data.get("id") or "").strip()
        if cid and _record_is_active(state, tid, data, jobs_holder):
            out.append(cid)
    return out


def is_council_active(state_dir: Path | str, topic_id: str, council_id: str) -> bool:
    """Whether one specific council ``council_id`` in ``topic_id`` is still active."""
    tid = str(topic_id or "").strip()
    cid = str(council_id or "").strip()
    if not tid or not cid:
        return False
    data = load_council(state_dir, tid, cid)
    if not isinstance(data, dict):
        return False
    jobs_holder: list[list[dict[str, Any]] | None] = [None]
    return _record_is_active(Path(state_dir), tid, data, jobs_holder)


def topic_council_active(state_dir: Path | str, topic_id: str) -> bool:
    """Unified single-topic gate: whether ``topic_id`` currently has an active multi-model council."""
    return bool(active_council_ids(state_dir, topic_id))


def council_topic_ids(state_dir: Path | str, *, chat_id: str = "", since: float = 0.0) -> set[str]:
    """Return topic IDs that have at least one council record (optionally filtered by ``chat_id`` and ``since``)."""
    state = Path(state_dir)
    topics_root = state / "topics"
    out: set[str] = set()
    try:
        with os.scandir(topics_root) as it:
            for entry in it:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                cdir = Path(entry.path) / FOLDER
                if not cdir.is_dir():
                    continue
                tid = entry.name
                rows = list_councils(state, tid)
                if not rows:
                    continue
                if since > 0 and max((float(r.get("updated_at") or r.get("created_at") or 0.0) for r in rows), default=0.0) < since:
                    continue
                if chat_id:
                    tdata = read_object(Path(entry.path) / "topic.json")
                    if str(tdata.get("chat_id") or "") != str(chat_id):
                        continue
                out.add(tid)
    except OSError:
        return out
    return out


def make_council(
    *,
    council_id: str,
    topic_id: str,
    message_id: str,
    prompt: str,
    participants: list[dict[str, str]],
    rounds: int,
    angle: str = "balanced",
    mode: str = "classic",
    preset: str = "",
    decide_policy: str = "",
    auto_decide: bool | None = None,
    focus_points: list[str] | None = None,
    moderator_label: str = "",
    moderator_harness: str = "",
    moderator_key: str = "",
    moderator_model: str = "",
    moderator_custom: bool = False,
    context_file: str = "",
    handoff_context: str = "",
    tiebreakers: list[dict[str, str]] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    ts = time.time() if now is None else float(now)
    mode = mode if mode in MODES else "classic"
    clean_preset = str(preset or "").strip().lower()
    if clean_preset not in PRESETS:
        clean_preset = ""
    rounds = 2 if int(rounds) >= 2 and len(participants) >= 2 else 1
    angle = angle if angle in ANGLES else "balanced"
    policy = resolve_decide_policy(decide_policy=decide_policy, auto_decide=auto_decide, preset=clean_preset, mode=mode)
    decide_auto = policy == "always"
    clean_focus = [str(x).strip()[:200] for x in (focus_points or ()) if str(x).strip()][:5]
    entries: list[dict[str, Any]] = []
    for rnd in range(1, rounds + 1):
        for p in participants:
            entries.append({
                "round": rnd,
                "key": str(p["key"]),
                "harness": str(p.get("harness") or ""),
                "label": str(p.get("label") or p["key"]),
                "status": ("pending" if mode == "chatroom" else "running") if rnd == 1 else "pending",
                "started_at": (None if mode == "chatroom" else ts) if rnd == 1 else None,
                "ended_at": None,
                "seconds": None,
                "body": "",
                "error": "",
            })
    return {
        "id": str(council_id),
        "topic_key": str(topic_id),
        "message_id": str(message_id),
        "prompt": str(prompt),
        "mode": mode,
        **({"preset": clean_preset} if clean_preset else {}),
        "decide_policy": policy,
        "auto_decide": decide_auto,
        **({"focus_points": clean_focus} if clean_focus else {}),
        "rounds": rounds,
        "angle": angle,
        "status": "running",
        "stage": "framing" if mode == "chatroom" else "round_1",
        "current_round": 1,
        "created_at": ts,
        "updated_at": ts,
        "ended_at": None,
        "synth_job_id": "",
        "brief": "",
        "error": "",
        "moderator": {
            "key": str(moderator_key or ""),
            "label": str(moderator_label or "主模型"),
            "harness": str(moderator_harness or ""),
            "model": str(moderator_model or ""),
            "custom": bool(moderator_custom),
        },
        "agenda": None,
        "messages": [],
        "owner_queue": [],
        "guest_sessions": {},
        "card": {},
        "context_file": str(context_file or ""),
        **({"handoff_context": str(handoff_context).strip()} if str(handoff_context or "").strip() else {}),
        "tiebreakers": [
            {
                "key": str(t["key"]),
                "harness": str(t.get("harness") or ""),
                "harness_title": str(t.get("harness_title") or t.get("harness") or ""),
                "model": str(t.get("model") or ""),
                "label": str(t.get("label") or t["key"]),
                **({"default_effort": str(t["default_effort"])} if t.get("default_effort") else {}),
            }
            for t in (tiebreakers or ())
            if isinstance(t, dict) and t.get("key")
        ],
        "participants": [
            {
                "key": str(p["key"]),
                "harness": str(p.get("harness") or ""),
                "harness_title": str(p.get("harness_title") or p.get("harness") or ""),
                "model": str(p.get("model") or ""),
                "label": str(p.get("label") or p["key"]),
                **({"default_effort": str(p["default_effort"])} if p.get("default_effort") else {}),
            }
            for p in participants
        ],
        "entries": entries,
    }


def _next_message_seq(record: dict[str, Any]) -> int:
    msgs = record.get("messages") or ()
    max_msg_seq = 0
    for item in msgs:
        if isinstance(item, dict):
            try:
                s = int(item.get("seq") or 0)
            except (TypeError, ValueError):
                s = 0
            if s > max_msg_seq:
                max_msg_seq = s
    try:
        stored = int(record.get("message_seq") or 0)
    except (TypeError, ValueError):
        stored = 0
    return max(stored, max_msg_seq, len(msgs)) + 1


def append_message(
    record: dict[str, Any],
    *,
    role: str,
    speaker_key: str = "",
    speaker_label: str = "",
    harness: str = "",
    stage: str = "",
    rnd: int = 1,
    reply_to: str = "",
    target_keys: list[str] | tuple[str, ...] = (),
    status: str = "done",
    body: str = "",
    error: str = "",
    now: float | None = None,
    msg_id: str = "",
) -> dict[str, Any]:
    """Append a structured chatroom bubble to ``record['messages']`` and return the new bubble dict."""
    ts = time.time() if now is None else float(now)
    msgs = record.setdefault("messages", [])
    seq = _next_message_seq(record)
    record["message_seq"] = seq
    mid = str(msg_id or f"m{seq}")
    item: dict[str, Any] = {
        "id": mid,
        "seq": seq,
        "role": str(role or "guest"),
        "speaker_key": str(speaker_key or ""),
        "speaker_label": str(speaker_label or speaker_key or ""),
        "harness": str(harness or ""),
        "stage": str(stage or record.get("stage") or ""),
        "round": int(rnd or 1),
        "reply_to": str(reply_to or "")[:80],
        "target_keys": [str(k) for k in (target_keys or ()) if str(k).strip()],
        "status": str(status or "done"),
        "body": _clip(body, MESSAGE_BODY_CHARS) if body else "",
        "error": str(error or "")[:200],
        "created_at": ts,
        "ended_at": ts if status in ("done", "failed", "skipped") else None,
        "seconds": None,
    }
    msgs.append(item)
    if len(msgs) > MAX_MESSAGES:
        del msgs[:-MAX_MESSAGES]
    record["updated_at"] = ts
    return item


def update_message(record: dict[str, Any], msg_id: str, **fields: Any) -> None:
    """Update a chatroom bubble in place by ``msg_id``."""
    for item in record.get("messages") or ():
        if isinstance(item, dict) and item.get("id") == msg_id:
            if "body" in fields and fields["body"] is not None:
                fields["body"] = _clip(fields["body"], MESSAGE_BODY_CHARS)
            if "error" in fields and fields["error"] is not None:
                fields["error"] = str(fields["error"])[:200]
            item.update(fields)
            break
    record["updated_at"] = time.time()


SYNTHESIS_END = {'done': 'done', 'continued': 'done', 'failed': 'failed', 'interrupted': 'failed', 'cancelled': 'stopped'}


def has_done_guest(record: dict[str, Any]) -> bool:
    """Whether at least one guest speaker has finished a turn in this council."""
    if any(isinstance(m, dict) and m.get("role") == "guest" and m.get("status") == "done"
           for m in (record.get("messages") or ())):
        return True
    return any(isinstance(e, dict) and e.get("status") == "done"
               for e in (record.get("entries") or ()))


def settle_synthesis(state_dir, topic_id, council_id, *, cold=False) -> bool:
    """Settle from the matching job on disk. Return True while the Bridge still needs to watch it."""
    from covey.core.jobs import find_job_record, job_file

    record = read_json(council_path(state_dir, topic_id, council_id), {})
    if record.get('status') != 'synthesizing':
        return False
    number = str(record.get('synth_job_id') or '')
    for prefix in ('web-council-synth-', 'council-synth-'):
        key = prefix + council_id
        job = read_json(job_file(state_dir, key), {})
        if (job and job.get('topic_id') == topic_id and job.get('message_id') == key
                and (not number or number == str(job.get('job_id')))):
            break
    else:
        # Only a cold Bridge knows there is no old thread still enqueuing this synthesis.
        # Historical syntheses carry the job number. Resolve it within the council's own topic.
        candidate = find_job_record(Path(state_dir), number) if number.isdecimal() else None
        job = candidate if candidate and candidate.get('topic_id') == topic_id else None
        if not job and not cold:
            return True

    if not job:
        mod = record.get('moderator') if isinstance(record.get('moderator'), dict) else {}
        if mod.get('custom') and not number and has_done_guest(record):
            now = time.time()
            record['status'] = 'awaiting_owner'
            record['stage'] = 'awaiting_owner'
            record['error'] = '服务刚重启，主持决断已中断；已完成发言均已保留，可重新点击决断'
            record['updated_at'] = now
            record.pop('ended_at', None)
            save_council(state_dir, topic_id, record)
            return False

    status = SYNTHESIS_END.get(job.get('status')) if job else 'failed'
    if not status:
        return True
    ended = (epoch_seconds(job.get('updated_at')) if job else None) or time.time()
    record.update(status=status, stage=status, ended_at=ended, updated_at=ended)
    if job:
        record['synth_job_id'] = str(job['job_id'])
    else:
        record['error'] = 'Bridge 重启后找不到这场讨论的汇总任务'
    save_council(state_dir, topic_id, record)
    return False


def web_view(record: dict[str, Any], *, synth_job: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a compact, UI-ready view of a council record for topic.data.councils."""
    status = str(record.get("status") or "running")
    stage = str(record.get("stage") or "round_1")
    ended_at = record.get("ended_at")
    if status == "synthesizing" and isinstance(synth_job, dict):
        jstatus = str(synth_job.get("status") or "")
        # The old card also shows a synthesis that paused to ask the owner as finished for display.
        shown = 'done' if jstatus == 'waiting_user' else SYNTHESIS_END.get(jstatus)
        if shown:
            status = stage = shown
            ended_at = ended_at or synth_job.get('updated_at') or record.get('updated_at')

    entries = []
    for e in record.get("entries") or ():
        if not isinstance(e, dict):
            continue
        entries.append({
            "round": int(e.get("round") or 1),
            "key": str(e.get("key") or ""),
            "harness": str(e.get("harness") or ""),
            "label": str(e.get("label") or e.get("key") or ""),
            "status": str(e.get("status") or "pending"),
            "started_at": e.get("started_at"),
            "ended_at": e.get("ended_at"),
            "seconds": e.get("seconds"),
            "body": _clip(e.get("body") or ""),
            "error": str(e.get("error") or "")[:200],
        })
    raw_agenda = record.get("agenda")
    agenda = None
    if isinstance(raw_agenda, dict):
        pts = [str(x).strip()[:200] for x in (raw_agenda.get("focus_points") or ()) if str(x).strip()][:5]
        title_s = str(raw_agenda.get("title") or "").strip()[:80]
        sum_s = str(raw_agenda.get("summary") or "").strip()[:1200]
        if title_s or sum_s or pts:
            agenda = {"title": title_s, "summary": sum_s, "focus_points": pts}

    raw_mod = record.get("moderator") if isinstance(record.get("moderator"), dict) else {}
    moderator = {
        "key": str(raw_mod.get("key") or "")[:96],
        "label": str(raw_mod.get("label") or "主模型")[:60],
        "harness": str(raw_mod.get("harness") or "")[:32],
        "custom": bool(raw_mod.get("custom", False)),
    }

    messages = []
    for m in record.get("messages") or ():
        if not isinstance(m, dict):
            continue
        messages.append({
            "id": str(m.get("id") or ""),
            "seq": int(m.get("seq") or 0),
            "role": str(m.get("role") or "guest"),
            "speaker_key": str(m.get("speaker_key") or ""),
            "speaker_label": str(m.get("speaker_label") or m.get("speaker_key") or ""),
            "harness": str(m.get("harness") or ""),
            "stage": str(m.get("stage") or ""),
            "round": int(m.get("round") or 1),
            "reply_to": str(m.get("reply_to") or "")[:80],
            "target_keys": [str(k) for k in (m.get("target_keys") or ()) if str(k).strip()],
            "status": str(m.get("status") or "done"),
            "body": _clip(m.get("body") or "", MESSAGE_BODY_CHARS),
            "error": str(m.get("error") or "")[:200],
            "created_at": m.get("created_at"),
            "ended_at": m.get("ended_at"),
            "seconds": m.get("seconds"),
        })

    mode_val = str(record.get("mode") or "classic")
    preset_val = str(record.get("preset") or "").strip().lower()
    policy_val = resolve_decide_policy(
        decide_policy=str(record.get("decide_policy") or ""),
        auto_decide=record.get("auto_decide") if isinstance(record.get("auto_decide"), bool) else None,
        preset=preset_val,
        mode=mode_val,
    )
    return {
        "id": str(record.get("id") or ""),
        "message_id": str(record.get("message_id") or ""),
        "prompt": str(record.get("prompt") or "")[:400],
        "mode": mode_val if mode_val in MODES else "classic",
        **({"preset": preset_val} if preset_val in PRESETS else {}),
        "decide_policy": policy_val,
        "auto_decide": bool(record.get("auto_decide", mode_val != "chatroom")),
        "rounds": int(record.get("rounds") or 1),
        "angle": str(record.get("angle") or "balanced"),
        "status": status,
        "stage": stage,
        "current_round": int(record.get("current_round") or 1),
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
        "ended_at": ended_at,
        "synth_job_id": str(record.get("synth_job_id") or ""),
        "brief": str(record.get("brief") or "")[:6000],
        "error": str(record.get("error") or "")[:240],
        "moderator": moderator,
        "agenda": agenda,
        "messages": messages,
        "participants": [
            {
                "key": str(p.get("key") or ""),
                "harness": str(p.get("harness") or ""),
                "harness_title": str(p.get("harness_title") or p.get("harness") or ""),
                "model": str(p.get("model") or ""),
                "label": str(p.get("label") or p.get("key") or ""),
            }
            for p in (record.get("participants") or ())
            if isinstance(p, dict) and p.get("key")
        ],
        "entries": entries,
    }
