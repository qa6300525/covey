"""网页语义搜索 (app/web_ops.py semantic_search): build a compact topic catalog (title, gist, artifacts) and rerank via the small judge model."""

from __future__ import annotations

from collections import OrderedDict
import json
from pathlib import Path
import re
import threading
import time

from covey.app import butler_search, project_sorter, track_judge
from covey.core import board_read, butler, collab, projects, redaction, topic_gist
from covey.core import env as cenv
from covey.core.jobs import jobs_dir
from covey.app.track_standby import Failed
from covey.core.state import epoch_seconds, read_object
from covey.core.store import directory_store
from covey.core.topics import topic_file, topic_title

DEFAULT_LIMIT = 8
MAX_LIMIT = 15
DIRECT_MAX = 250       # Topics <= this are all sent directly to the small model.
CANDIDATE_MAX = 80     # Pre-filtered candidates sent when topics exceed DIRECT_MAX.
RECENT_KEEP = 30       # Always keep the newest topics in the candidate pool when pre-filtering.
SEMANTIC_SECONDS = 25  # Hard timeout for one semantic rerank call (live Claude CLI ~12-13s for ~160 topics).
CACHE_TTL = 60.0       # Seconds to reuse an identical query's result.
CACHE_MAX = 32
TITLE_CHARS = 60
GIST_CHARS = 160
SUMMARY_CHARS = 140
ARTIFACTS_PER_TOPIC = 6
HIT_ARTIFACTS_MAX = 3
REASON_CHARS = 60

_CACHE_LOCK = threading.Lock()
_CACHE: OrderedDict[tuple[str, str, int], tuple[float, str]] = OrderedDict()

_LATIN_RE = re.compile(r"[a-z0-9][a-z0-9._/-]{1,}", re.IGNORECASE)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

SYSTEM = (
    "你是 Covey 话题与历史产出的语义检索助手。用户会用自然语言描述他记得做过的一件事、一份报告、一个脚本或问题，"
    "不一定会说出精确的话题名或文件名。\n"
    "你会收到一份带编号 index 的话题目录，每条含 T 号、标题、要点（gist）或摘要（summary）、产物文件名列表（artifacts）和工作区。\n"
    "请选出与用户描述语义最相关的最多 limit 条话题，按相关度从高到低排序。\n"
    "要求：\n"
    "1. 只返回真正相关的话题；完全不相关不要凑数，没有匹配就返回空数组。\n"
    "2. 严格输出一行合法 JSON，不要 markdown 代码块，不要解释文字：\n"
    '{"hits":[{"index":1,"reason":"一句30字以内中文说明为什么匹配","artifact":"若对应具体产物填文件名，否则空串"}]}\n'
    "3. index 必须来自输入的 catalog，不能编造。"
)


def clear_cache() -> None:
    """Clear the in-memory semantic search cache (used by tests)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _redacted(state_dir: Path, topic_id: str) -> bool:
    try:
        return bool(redaction.topic_redaction(state_dir, topic_id))
    except ValueError:
        return True


def _terms(text: str) -> set[str]:
    low = (text or "").lower()
    out: set[str] = set(_LATIN_RE.findall(low))
    for run in _CJK_RE.findall(low):
        for i in range(len(run) - 1):
            out.add(run[i : i + 2])
    return out


def _topic_artifacts(turns: list[dict]) -> list[str]:
    """Deduplicated artifact filenames from a topic's turns (newest first)."""
    seen: set[str] = set()
    names: list[str] = []
    for rec in reversed(turns):
        cp = butler_search.checkpoint_of(rec)
        arts = cp.get("artifacts") if isinstance(cp, dict) else None
        if not isinstance(arts, list):
            continue
        for raw in reversed(arts):
            s = str(raw or "").strip()
            if not s:
                continue
            name = Path(s).name or s
            low = name.lower()
            if low in seen:
                continue
            seen.add(low)
            names.append(name[:80])
            if len(names) >= ARTIFACTS_PER_TOPIC:
                return names
    return names


def _topic_project_id(state_dir: Path, topic_id: str) -> str | None:
    """Return the project id owning ``topic_id`` (if any)."""
    try:
        found = projects.topic_project(state_dir, topic_id)
        if found is None:
            return None
        pid = getattr(found, "id", None) or (found.get("id") if isinstance(found, dict) else found if isinstance(found, str) else "")
        return str(pid) or None
    except Exception:  # noqa: BLE001 - best-effort enrichment
        pass
    return None


def _build_catalog(state_dir: Path, chat: str) -> list[dict]:
    """Build lock-free, redaction-safe topic summaries for the owner's private chat."""
    by_topic: dict[str, list[dict]] = {}

    def keep(record: dict) -> bool:
        tid = record.get("topic_id")
        if (
            isinstance(tid, str)
            and tid
            and not butler.is_butler_topic(tid, chat)
            and not collab.is_channel(tid)
        ):
            by_topic.setdefault(tid, []).append({key: record.get(key) for key in butler_search.KEPT})
        return False

    directory_store(jobs_dir(state_dir)).query(keep, chat_id=chat)
    items: list[dict] = []

    for tid, turns in by_topic.items():
        if _redacted(state_dir, tid) or projects.is_lead_topic(state_dir, tid, chat):
            continue
        turns.sort(key=board_read.job_number)
        meta = read_object(topic_file(state_dir, tid)) or {}
        number = meta.get("number") if isinstance(meta.get("number"), int) else meta.get("topic_number")
        if not isinstance(number, int):
            number = None
        raw_title = str(topic_title(state_dir, tid) or meta.get("title") or "").strip()
        if not raw_title:
            first_u = str(turns[0].get("user_text") or turns[0].get("prompt_text") or "").strip()
            raw_title = " ".join(first_u.split())[:TITLE_CHARS]
        else:
            raw_title = " ".join(raw_title.split())[:TITLE_CHARS]

        gist_rec = topic_gist.gist_of(topic_gist.read(state_dir, tid)) or {}
        gist_parts = [
            str(gist_rec.get(k) or "").strip()
            for k in ("essence", "goal", "involves")
            if str(gist_rec.get(k) or "").strip()
        ]
        gist_text = "；".join(gist_parts)[:GIST_CHARS]

        summary = ""
        if not gist_text:
            last = turns[-1]
            u = " ".join(str(turns[0].get("user_text") or "").split())[:70]
            r = " ".join(str(last.get("final_text") or "").split())[:70]
            summary = " / ".join(p for p in (u, r) if p)[:SUMMARY_CHARS]

        artifacts = _topic_artifacts(turns)
        workspace = str(turns[-1].get("workspace_name") or meta.get("workspace_name") or "").strip()
        at = max(
            (
                float(board_read.ended_at(rec) or 0.0)
                or float(epoch_seconds(rec.get("updated_at")) or 0.0)
                or float(epoch_seconds(rec.get("created_at")) or 0.0)
                for rec in turns
            ),
            default=0.0,
        )
        items.append(
            {
                "topic_key": tid,
                "number": number,
                "title": raw_title or (f"T{number}" if number else tid[:8]),
                "workspace": workspace,
                "project_key": _topic_project_id(state_dir, tid),
                "gist": gist_text,
                "summary": summary,
                "artifacts": artifacts,
                "at": at,
                "_turns": turns,
            }
        )

    items.sort(key=lambda x: x["at"], reverse=True)
    return items


def _select_candidates(items: list[dict], query: str) -> list[dict]:
    """Return all topics when small enough; otherwise pre-filter by lexical overlap + recency."""
    if len(items) <= DIRECT_MAX:
        return items
    q_terms = _terms(query)
    scored: list[tuple[int, float, dict]] = []
    for item in items:
        hay = " ".join(
            [
                item["title"],
                item["gist"],
                item["summary"],
                item["workspace"],
                " ".join(item["artifacts"]),
            ]
        )
        overlap = len(q_terms & _terms(hay)) if q_terms else 0
        scored.append((overlap, item["at"], item))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    picked: list[dict] = []
    seen: set[str] = set()
    for _, _, item in scored[: CANDIDATE_MAX - RECENT_KEEP]:
        picked.append(item)
        seen.add(item["topic_key"])
    for item in items:
        if len(picked) >= CANDIDATE_MAX:
            break
        if item["topic_key"] not in seen:
            picked.append(item)
            seen.add(item["topic_key"])
    return picked


def _pinpoint_seq(state_dir: Path, topic_key: str, artifact_hint: str, query: str) -> int | None:
    """Best-effort 1-based history.jsonl line seq for the matched artifact or query inside one topic."""
    hist_path = state_dir / "topics" / topic_key / "history.jsonl"
    if not hist_path.is_file():
        return None
    needles = [s.strip().lower() for s in (artifact_hint, query) if s and len(s.strip()) >= 2]
    if not needles:
        return None
    best_seq: int | None = None
    best_score = 0
    try:
        with hist_path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh, 1):
                low = line.lower()
                score = 0
                if artifact_hint and artifact_hint.strip().lower() in low:
                    score += 5
                for term in _terms(query):
                    if term in low:
                        score += 1
                if score > best_score:
                    best_score = score
                    best_seq = idx
    except OSError:
        return None
    return best_seq if best_score >= 2 else None


def _judge_tools(ops, *, claude_only: bool = False) -> tuple:
    topics = getattr(ops.env, "topics", None)
    apps = getattr(topics, "apps", None) or {}
    if claude_only:
        apps = {"claude": apps.get("claude")}
    return track_judge.tools(apps)


def semantic_search(ops, state_dir: Path, chat: str, payload: dict) -> str:
    """Run semantic search across owner topics using the small judge model; returns JSON string."""
    query = str(payload.get("query") or "").strip()
    if not query or len(query) > 500:
        raise ValueError("semantic_search 的 query 要是 1–500 字的文字")
    raw_limit = payload.get("limit")
    limit = raw_limit if type(raw_limit) is int else DEFAULT_LIMIT
    limit = max(1, min(MAX_LIMIT, limit))

    cache_key = (chat, query.lower(), limit)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(cache_key)
        if cached and now - cached[0] < CACHE_TTL:
            _CACHE.move_to_end(cache_key)
            return cached[1]

    all_items = _build_catalog(state_dir, chat)
    if not all_items:
        return json.dumps({"query": query, "hits": [], "scanned": 0}, ensure_ascii=False)

    candidates = _select_candidates(all_items, query)
    catalog_rows = []
    for idx, item in enumerate(candidates, 1):
        row = {
            "index": idx,
            "t": f"T{item['number']}" if item["number"] else "",
            "title": item["title"],
            "ws": item["workspace"],
        }
        if item["gist"]:
            row["gist"] = item["gist"]
        elif item["summary"]:
            row["summary"] = item["summary"]
        if item["artifacts"]:
            row["artifacts"] = item["artifacts"]
        catalog_rows.append(row)

    req_payload = {"query": query, "limit": limit, "catalog": catalog_rows}
    model = cenv.get("COVEY_WEB_SEMANTIC_CLAUDE_MODEL", "").strip()
    backend, ctx = _judge_tools(ops, claude_only=bool(model))
    try:
        raw = track_judge.ask(
            SYSTEM,
            json.dumps(req_payload, ensure_ascii=False),
            backend=backend,
            ctx=ctx,
            limit=SEMANTIC_SECONDS,
            cwd=state_dir,
            model=model or track_judge.MODEL,
            # An explicit search route must not be replaced by the shared judge gateway.
            environ={} if model else None,
        )
    except (Failed, OSError) as exc:
        ops.runtime.log(f"web semantic_search degraded: {type(exc).__name__}")
        return json.dumps(
            {
                "query": query,
                "hits": [],
                "scanned": len(candidates),
                "degraded": f"语义搜索暂时不可用（{type(exc).__name__}）",
            },
            ensure_ascii=False,
        )
    parsed = project_sorter.first_object(project_sorter.answer(raw), "hits")
    if not isinstance(parsed, dict) or not isinstance(parsed.get("hits"), list):
        ops.runtime.log("web semantic_search degraded: invalid_json")
        return json.dumps(
            {
                "query": query,
                "hits": [],
                "scanned": len(candidates),
                "degraded": "语义搜索暂时不可用（返回格式无法解析）",
            },
            ensure_ascii=False,
        )

    hits: list[dict] = []
    seen_keys: set[str] = set()
    for entry in parsed["hits"]:
        if not isinstance(entry, dict):
            continue
        idx = entry.get("index")
        if type(idx) is not int or idx < 1 or idx > len(candidates):
            continue
        item = candidates[idx - 1]
        tkey = item["topic_key"]
        if tkey in seen_keys:
            continue
        seen_keys.add(tkey)
        reason = " ".join(str(entry.get("reason") or "").split())[:REASON_CHARS]
        art_hint = str(entry.get("artifact") or "").strip()
        seq = _pinpoint_seq(state_dir, tkey, art_hint, query)
        art_list = list(item["artifacts"][:HIT_ARTIFACTS_MAX])
        if art_hint and art_hint not in art_list:
            art_list = [art_hint[:80], *art_list][:HIT_ARTIFACTS_MAX]
        hits.append(
            {
                "topic_key": tkey,
                "number": item["number"],
                "title": item["title"],
                "workspace": item["workspace"],
                "project_key": item["project_key"],
                "seq": seq,
                "reason": reason or "与搜索意图语义相关",
                "artifacts": art_list,
                "at": item["at"],
            }
        )
        if len(hits) >= limit:
            break

    result_json = json.dumps(
        {"query": query, "hits": hits, "scanned": len(candidates)},
        ensure_ascii=False,
    )
    with _CACHE_LOCK:
        _CACHE[cache_key] = (time.monotonic(), result_json)
        _CACHE.move_to_end(cache_key)
        while len(_CACHE) > CACHE_MAX:
            _CACHE.popitem(last=False)
    return result_json
