"""The butler's requests that opened, forked or handed on to a topic: main-thread/opened/<request token>.json,
written by app/butler/butler_topics.py (topic_start, topic_fork, topic_send) and the project tools that open or feed a thread
(app/butler/butler_projects.py, app/project/projects.py), which read and write each request's own record by its path (``record_path``,
``save``, ``done``: the request ledger of rule 6) while they handle that request; every other reader goes through here. Each
record: {job_key (the butler job's), chat_id, topic_id or fork_topic_id, plan (topic_start's), source
(topic_fork's), title, note, by ("lead": a project's lead handed on its own words, app/butler/butler_topics.py said_by),
answer: {ok, data}, at, ...}.

The scans keep the folder's own order (``Path.glob``): the callers that pick the latest by ``at`` keep the first of
equal ones, as they did when each scanned the folder itself.
"""
from __future__ import annotations

import collections
import dataclasses
import hashlib
import json
import re
import threading
import time
from pathlib import Path

from covey.core import file_cache
from covey.core.locks import resource_lock
from covey.core.state import Unreadable, keyed_json_path, read_object, update_json, write_json

OPENED = Path("main-thread") / "opened"
# The same call twice in one butler turn (``first_call``): main-thread/opened-calls/<call key>.json names the request that
# made it first. Kept as long as the requests' own records (core/maintenance_rules.py Temporary).
CALLS = Path("main-thread") / "opened-calls"
SAME_CHARS = 500  # Of a call's text: two that differ only past it are the same call.
PROMPT_COMPARE_CHARS = 1200  # Prefix kept for same-task duplicate checks across numbered variants and live project threads.
PROMPT_SIMILAR = 0.72  # Minimum character-bigram Jaccard for same-base-title prompts to count as the same task.
TITLE_SIMILAR = 0.65  # Minimum title similarity when two calls send the exact same prompt under rephrased titles.
EXACT_PROMPT_MIN = 20  # Minimum folded prompt length for an exact-prompt match across rephrased titles.
CLAIM_SECONDS = 600  # A first call with no record or answer this long after it claimed the key is taken over.
# Trailing numbering or variant markers LLMs append when duplicating a task into two topics: （一）/（二）, (1)/(2), （方案A）, - 方案一.
TITLE_SUFFIX_RE = re.compile(
    r"(?:\s*[（(\[【]\s*(?:(?:方案|版本|路径|视角|线路|线|路|批|部分|Part|part)\s*)?"
    r"(?:[一二三四五六七八九十甲乙丙丁上下]|[1-9]|[A-Da-d])\s*[）)\]】]"
    r"|\s*[-_·]\s*(?:方案\s*[一二三四五六七八九十1-9A-Da-d]|(?:Part|part)\s*[1-9A-Da-d]))+$"
)
# A hand-on's synthetic message id: HANDED + its request's token (app/butler/butler_topics.py, app/butler/butler_projects.py project_send;
# a lead's project_topic_start and project_topic_send go through the butler's own).
HANDED = "main-"
REQUEUE_HEX = re.compile(r"[0-9a-f]+")  # Delivery token prefix of ``requeue-<hex>`` (no glob metacharacters).


def request_token(request) -> str:
    """The request's name in record files, send keys and synthetic message ids."""
    return id_token(request.id)


def id_token(request_id) -> str:
    """``request_token`` of the request whose id is ``request_id`` (a record keeps it, ``request``): HANDED + it is the job key of the
    turn a hand-on queued (a lead's next turn on what project_send gave it)."""
    return hashlib.sha256(str(request_id).encode()).hexdigest()[:32]  # taste: ignore[TASTE017]


def handed_on(message_id) -> bool:
    """Whether a job of ``message_id`` is a turn the butler or a lead handed on to a topic: the butler took the owner's
    words with its own tools (记一下 with knowledge_save). A job's ``prompt_text`` says nothing about it: every message the
    owner writes is queued with its expanded input there (app/app.py handle_event), and so are an answer, a page's words
    (web-…) and a supplement queued again."""
    return str(message_id or "").startswith(HANDED)


def record_path(state_dir, request) -> Path:
    """Where the request's own record is (``OPENED``/<its token>.json)."""
    return keyed_json_path(state_dir, OPENED, request_token(request))


def save(path, record) -> None:
    """Write the request's ``record`` to its ``path``."""
    write_json(path, record, ensure_ascii=False, indent=1)


def done(path, record, answer):
    """Keep ``answer`` as the request's answer in its record and return it: the same request again gets it back, nothing
    sent twice (rule 6)."""
    record["answer"] = answer
    save(path, record)
    return answer


def folder(state_dir) -> Path:
    return Path(state_dir) / OPENED


# The folder holds every request ever made (900+ on a busy deployment) and every reader scans it whole: each file is parsed
# once and kept by its stamp (inode, mtime_ns, size; a writer renames a new file in), so a scan reads only what changed
# since the last one. Kept for the last few state folders (tests make many).
_PARSED: collections.OrderedDict = collections.OrderedDict()  # str(folder) -> {name: (stamp, record)}
_PARSED_FOLDERS = 4
_PARSED_LOCK = threading.Lock()


def _parsed(state_dir) -> list[tuple[str, dict]]:
    """(token, record) of every file in the folder, in sorted name order; the kept record itself, not a copy."""
    where = folder(state_dir)
    key = str(where)
    entries = file_cache.dir_entries(where, ".json", dots=True)
    with _PARSED_LOCK:
        kept = _PARSED.get(key) or {}
    fresh = {}
    for name, ino, _, _ in entries:
        row = kept.get(name)
        if row is None or row[0] != ino or ino == 0:
            row = (ino, read_object(where / name))
        fresh[name] = row
    with _PARSED_LOCK:
        _PARSED[key] = fresh
        _PARSED.move_to_end(key)
        while len(_PARSED) > _PARSED_FOLDERS:
            _PARSED.popitem(last=False)
    return [(name[:-len(".json")], record) for name, (_, record) in fresh.items()]


def records(state_dir) -> list[tuple[str, dict]]:
    """Every record as (its request token, a copy of the record), in the folder's order; [] without the folder."""
    return [(token, dict(record)) for token, record in _parsed(state_dir)]


def by_token(state_dir, token) -> dict:
    """The record of the request ``token``; {} when there is none."""
    return file_cache.read_object_cached(folder(state_dir) / (str(token) + ".json"), copy_result=True)


def by_job(state_dir, job_key) -> list[tuple[str, dict]]:
    """The records the butler job ``job_key`` wrote, whatever their answer, in the folder's order."""
    return [(token, dict(record)) for token, record in _parsed(state_dir) if record.get("job_key") == job_key]


def answered(record) -> bool:
    """Whether the request's tool call succeeded (its answer's ok)."""
    answer = record.get("answer")
    return isinstance(answer, dict) and answer.get("ok") is True


FORK, START, SEND = "fork", "start", "send"


def kind_of(record) -> str:
    """Which tool wrote the request's record: topic_fork's (FORK, once it has its fork_topic_id), topic_start's
    (START: its plan), else topic_send's (SEND)."""
    if record.get("fork_topic_id"):
        return FORK
    return START if isinstance(record.get("plan"), dict) else SEND


def topic_of(record):
    """The topic the request opened, forked or handed on to (its fork's, else its own topic_id)."""
    return record.get("fork_topic_id") or record.get("topic_id")


def latest_for_topic(state_dir, topic_id):
    """(token, record) of the latest successful request that opened, forked or handed on to ``topic_id``; None."""
    best = None
    for token, record in records(state_dir):
        if (topic_of(record) == topic_id and answered(record)
                and (best is None or float(record.get("at") or 0) > float(best[1].get("at") or 0))):
            best = (token, record)
    return best


def steered(state_dir, job_id, topic_id):
    """(token, record) of the latest topic_send that went to the running job ``job_id`` of ``topic_id`` as a 补充
    (its answer's data says steered); None. Of equal ``at``, the first file in sorted order."""
    found = None
    for token, record in sorted(records(state_dir), key=lambda row: row[0] + ".json"):
        data = (record.get("answer") or {}).get("data") or {}
        if (data.get("steered") is True and str(data.get("job_id")) == str(job_id) and topic_id
                and data.get("topic_id") == topic_id
                and (found is None or float(record.get("at") or 0) > float(found[1].get("at") or 0))):
            found = (token, record)
    return found


def record_requeued(state_dir, mid, job_id, message_id) -> bool:
    """Link a handed supplement's requeued turn (``message_id``, ``job_id``) back to its main-thread/opened record so
    relays and hand-on chains still resolve the original request after an unread supplement becomes its own turn."""
    if not handed_on(mid):
        return False
    token = str(mid)[len(HANDED):]
    path = folder(state_dir) / (token + ".json")
    if not path.is_file():
        return False
    try:
        with resource_lock("record", path):
            update_json(path, lambda saved: {**saved, "requeued_job_id": job_id, "requeued_message_id": str(message_id)},
                        ensure_ascii=False, indent=1)
        return True
    except (Unreadable, OSError):
        return False


def resolve_requeued(state_dir, message_id, topic_id=""):
    """(token, record) of the main-thread/opened request whose unread supplement was requeued as ``message_id``
    (``requeue-<delivery prefix>``); checks the ledger first and falls back to the delivery file for older requeues."""
    requeue_id = str(message_id or "")
    if not requeue_id.startswith("requeue-"):
        return None
    topic = str(topic_id or "")
    for token, record in sorted(records(state_dir), key=lambda row: row[0] + ".json"):
        if record.get("requeued_message_id") != requeue_id:
            continue
        if topic and topic_of(record) != topic and record.get("lead_topic_id") != topic:
            continue
        return token, record
    prefix = requeue_id[len("requeue-"):]
    if not REQUEUE_HEX.fullmatch(prefix):
        return None
    deliveries = Path(state_dir) / "interaction-deliveries"
    try:
        matches = sorted(deliveries.glob(f"{prefix}*.json"))
    except OSError:
        return None
    for path in matches:
        delivery = read_object(path)
        mid = str(delivery.get("mid") or "")
        if not handed_on(mid):
            continue
        if topic and str(delivery.get("topic_id") or "") != topic:
            continue
        token = mid[len(HANDED):]
        saved = by_token(state_dir, token)
        if saved:
            return token, saved
    return None


def call_key(job_key, tool, title, text, rest=None) -> str:
    """The name of a call of ``tool`` in the butler turn ``job_key`` with ``title`` (its blanks folded), the first
    SAME_CHARS characters of ``text`` and the same other arguments (``rest``: a model that calls again after a timeout
    sends them all again; one that opens the same task on another Harness on purpose names another): what ``first_call``
    takes as the same call."""
    others = json.dumps(rest or {}, ensure_ascii=False, sort_keys=True, default=str)
    raw = "\n".join((str(job_key or ""), str(tool), " ".join(str(title or "").split()), str(text or "")[:SAME_CHARS], others))
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _call_path(state_dir, request, tool, title, text, rest):
    return keyed_json_path(state_dir, CALLS, call_key(request.job_key, tool, title, text, rest))


def once_a_turn(state_dir, request, tool, title, text, make, *, rest=None):
    """``make()`` (the tool's work, its answer) unless the request's turn made the same call before (WAVE12 W2-B: a model
    that calls topic_start, topic_fork or project_send again after a timeout, with a new request id, opened a second
    topic): the same ``tool``, ``title``, first SAME_CHARS of ``text`` and other arguments (``rest``; ``call_key``), in the
    same butler or lead turn (``request.job_key``). Then the first call's answer when it succeeded, a refusal while it is
    still being made (claimed, no answer, less than CLAIM_SECONDS ago). A call that did not succeed gives the key up: the
    next one is made. Never across turns; a request with no turn, or a key that cannot be read, is made as before."""
    if not getattr(request, "job_key", ""):
        return make()
    path = _call_path(state_dir, request, tool, title, text, rest)
    mine, now = request_token(request), time.time()
    found = {}

    def claim(saved):
        first = str(saved.get("token") or "")
        if first and first != mine:
            answer = by_token(state_dir, first).get("answer")
            if isinstance(answer, dict) and answer.get("ok") is True:
                found["answer"] = answer
                return saved
            if not isinstance(answer, dict) and now - float(saved.get("at") or 0) < CLAIM_SECONDS:
                found["busy"] = True
                return saved
        return {"token": mine, "job_key": request.job_key, "tool": tool, "at": now}
    try:
        with resource_lock("record", path):
            path.parent.mkdir(parents=True, exist_ok=True)
            update_json(path, claim, ensure_ascii=False, indent=1)
    except (Unreadable, OSError):
        return make()  # Not known: the call is made, as before.
    if "answer" in found:
        answer = found["answer"]
        return {**answer, "text": "这一轮已经用同样的标题和说明调过一次，没有再开：" + str(answer.get("text") or ""),
                "data": {**(answer.get("data") or {}), "repeated": True}}
    if found.get("busy"):
        return {"ok": False, "text": "这一轮里同样的调用正在办（同样的标题和说明），没有再开一个；等它的结果，不要再调。",
                "data": {"repeated": True}}
    answer = make()
    if not (isinstance(answer, dict) and answer.get("ok") is True):
        try:
            with resource_lock("record", path):
                if read_object(path).get("token") == mine:
                    path.unlink(missing_ok=True)  # Its own claim only: the next call is made.
        except OSError:
            pass
    return answer


@dataclasses.dataclass(frozen=True)
class StartSignature:
    """Normalized identity of a topic_start call for same-model duplicate detection."""

    harness: str
    model: str
    title: str
    prompt: str
    payload_sig: str = ""


@dataclasses.dataclass(frozen=True)
class StartMatch:
    """An existing or in-flight topic_start record that already covers the same task on the same resolved model."""

    token: str
    title: str
    topic_id: str
    label: str
    at: float
    busy: bool


def base_title(title: str) -> str:
    """Fold whitespace and strip trailing numbering/variant markers (e.g. （一）/（二）, (1)/(2), （方案A）)."""
    folded = " ".join(str(title or "").split())
    if not folded:
        return ""
    stripped = TITLE_SUFFIX_RE.sub("", folded).rstrip(" -_·")
    return stripped or folded


def prompt_head(text: str) -> str:
    """Folded prefix of a dispatch prompt kept on opened records for same-task duplicate detection."""
    return " ".join(str(text or "").split())[:PROMPT_COMPARE_CHARS]


def payload_signature(args: dict, plan: dict) -> str:
    """Stable hash of substantive dispatch modifiers (attachments, criteria, repos, basis, message, light, local)
    so distinct dispatches with different files or criteria stay separate while differing ``why`` still deduplicates."""
    raw_att = args.get("attachments")
    if raw_att in (None, "", "all") or raw_att == ["all"]:
        att: object = "all"
    elif raw_att in ("none", []) or raw_att == ["none"]:
        att = "none"
    elif isinstance(raw_att, list):
        att = [str(item).strip() for item in raw_att]
    else:
        att = str(raw_att).strip()
    raw_crit = args.get("criteria")
    crit = ([" ".join(str(item).split()) for item in raw_crit if str(item).strip()]
            if isinstance(raw_crit, list) else [])
    repos = sorted(
        (str(repo.get("name") or ""), str(repo.get("mode") or ""))
        for repo in (plan.get("repos") or ())
        if isinstance(repo, dict)
    )
    payload = {
        "attachments": att,
        "criteria": crit,
        "repos": repos,
        "basis": str(plan.get("basis") or ""),
        "message": str(args.get("message") or ""),
        "light": bool(plan.get("light")),
        "local": args.get("local") is not False,
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]  # taste: ignore[TASTE017]


def text_similarity(left: str, right: str) -> float:
    """Character-bigram Jaccard similarity over lowercase alphanumeric characters (0.0 to 1.0)."""
    norm_a = "".join(ch for ch in str(left or "").lower() if ch.isalnum())
    norm_b = "".join(ch for ch in str(right or "").lower() if ch.isalnum())
    grams_a = {norm_a[i:i + 2] for i in range(len(norm_a) - 1)} or ({norm_a} if norm_a else set())
    grams_b = {norm_b[i:i + 2] for i in range(len(norm_b) - 1)} or ({norm_b} if norm_b else set())
    if not grams_a or not grams_b:
        return 0.0
    return len(grams_a & grams_b) / len(grams_a | grams_b)


def same_task(title_a: str, prompt_a: str, title_b: str, prompt_b: str) -> bool:
    """Whether two topic_start calls describe the same task (ignoring trailing numbering variants like （一）/（二）).

    Distinct parallel tasks with different titles and different prompts stay separate; identical prompts with
    matching or closely rephrased titles, or matching base titles with highly overlapping prompts, count as one task.
    """
    folded_a = " ".join(str(prompt_a or "").split())
    folded_b = " ".join(str(prompt_b or "").split())
    head_a, head_b = folded_a[:SAME_CHARS], folded_b[:SAME_CHARS]
    if not head_a or not head_b:
        return False
    base_a, base_b = base_title(title_a), base_title(title_b)
    same_base = bool(base_a and base_a == base_b)
    if head_a == head_b:
        if same_base:
            return True
        return len(head_a) >= EXACT_PROMPT_MIN and text_similarity(base_a, base_b) >= TITLE_SIMILAR
    if not same_base:
        return False
    return text_similarity(folded_a[:PROMPT_COMPARE_CHARS], folded_b[:PROMPT_COMPARE_CHARS]) >= PROMPT_SIMILAR


def find_duplicate_start(
    state_dir,
    sig: StartSignature,
    *,
    job_keys: set[str] | frozenset[str],
    exclude_token: str = "",
    project_id: str = "",
    live_topics: set[str] | frozenset[str] = frozenset(),
) -> StartMatch | None:
    """Find an earlier succeeded or active in-flight topic_start on the same resolved ``(harness, model)`` for the same task
    within ``job_keys`` (the turn and its retry chain) or among a project's live / in-flight dispatches."""
    now = time.time()
    best_answered: StartMatch | None = None
    best_busy: StartMatch | None = None
    for token, rec in _parsed(state_dir):
        if token == exclude_token or kind_of(rec) != START:
            continue
        plan = rec.get("plan")
        if not isinstance(plan, dict) or plan.get("harness") != sig.harness or plan.get("model") != sig.model:
            continue
        saved_sig = str(rec.get("payload_sig") or "")
        if sig.payload_sig and saved_sig and saved_sig != sig.payload_sig:
            continue
        rec_topic = str(topic_of(rec) or "")
        in_turn = bool(job_keys and rec.get("job_key") in job_keys)
        in_project_live = bool(project_id and rec_topic and rec_topic in live_topics)
        in_project_inflight = bool(
            project_id and rec.get("project_id") == project_id
            and rec.get("in_flight") is True and not isinstance(rec.get("answer"), dict)
            and now - float(rec.get("at") or 0) < CLAIM_SECONDS
        )
        if not (in_turn or in_project_live or in_project_inflight):
            continue
        ans = rec.get("answer")
        if isinstance(ans, dict):
            if ans.get("ok") is not True:
                continue
            busy = False
            ans_data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
            label = str(ans_data.get("label") or "")
        else:
            if rec.get("in_flight") is not True or now - float(rec.get("at") or 0) >= CLAIM_SECONDS:
                continue
            busy = True
            label = ""
        saved_prompt = str(rec.get("prompt_head") or "")
        if not saved_prompt or not same_task(sig.title, sig.prompt, str(rec.get("title") or ""), saved_prompt):
            continue
        hit = StartMatch(
            token=token,
            title=str(rec.get("title") or ""),
            topic_id=rec_topic,
            label=label,
            at=float(rec.get("at") or 0),
            busy=busy,
        )
        if not busy:
            if best_answered is None or hit.at > best_answered.at:
                best_answered = hit
        elif best_busy is None or hit.at > best_busy.at:
            best_busy = hit
    return best_answered or best_busy
