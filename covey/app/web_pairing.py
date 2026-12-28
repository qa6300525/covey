"""网页工作台同步里不碰 Collector 缓存的那部分 (app/web_collect.py): 把话题历史的每一行配上它的任务记录 (pair, retried)、
把答过的问题挂到轮次上 (answered, put_answers, answer_rows)、问题怎样、何时关闭 (question, closed)、关掉的问题怎么跟主人说 (settled_words) 和负责人哪一轮
派出了哪些成员 (lead_starts). Pure functions of what the caller read: they read no cache, hold no state and take no lock; the
one read of the disk they make is lead_starts' (a member's task records), as the method it was had made."""
from __future__ import annotations

import re
import time
from pathlib import Path

from covey.app import project_lead, web_images, web_said
from covey.app.web_said import NOT_ANSWERED  # turn.data answers' choice of a question the owner chose not to answer (data contract v4).
from covey.app.answers import SKIPPED, actual_submitter, is_lead_bounce, question_must_owner
from covey.cards.question_cards import SET_ASIDE, aside_offered, question_context
from covey.core import board_read, projects, triage, web_sync
from covey.core.jobs import find_job_record, job_key, topic_job_records
from covey.core.state import epoch_seconds, read_object
from covey.core.statuses import RUNNING
from covey.core.text import cut
from covey.core.topics import topic_file, topic_number, topic_number_index, topic_title

PAIR_SLACK = 300  # Seconds after a task's record was last written that an answer line with no other task may still be its own (pair).
QUESTION_STATES = {"pending": "open", "cancelled": "cancelled", "superseded": "cancelled"}
CANCEL_REASONS = ("stale", "switched", "rewound", "lead_stop", "web_stop", "butler_stop", "project_done", "project_cancelled",
                  "project_merged", "lead_closed")  # A cancelled question's cancel_reason, pushed as its closed_by.


def moment(value) -> float:
    """``value`` (epoch seconds or an ISO time) as epoch seconds; 0 when it is neither."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return epoch_seconds(value) or 0.0


def pair(rows, records, questions=()):
    """(row, the job record of the turn the row belongs to or None, the question record a user line answers or None) for each user
    and assistant line of the history. Without it most answer turns reach the page without their task, so with no token, process or
    plan; this pairs them in three steps:

    - An answer line written with its task (``job_id``, app/worker.py) has it. A user line is paired by its message id;
      an answer's line has none and is paired by its question record (web_said.answer_record), with the task the answer started
      (its message ``answer-<token>``) or, for one handed to the task that asked, that task. The next answer line has the job of
      the user line before it.
    - A user line with no task of its own while the task of the line before has not answered yet (a supplement the lead or the
      owner sent into the running task, app/steering.py: its record is merged or there is none) leaves that task to the answer,
      not None; the line itself has no job (``put_answers`` must not put that task's answers on it).
      An answer line written before the task of the user line before it started, or long after it ended (``ran_at``), is
      not that task's: that one was queued behind the task that answers, or an automatic retry went on and answered.
    - An answer line still without a task (one in a row with no user line between: a retry after a rate limit, a stop; one
      after a line whose task is not among the records or had not started) takes, of the records no answer line took, the
      latest that had started by then, is not running, and was last written at most PAIR_SLACK seconds before it."""
    usable = [record for record in records if not board_read.unrun(record)]
    by_message = {str(record.get("message_id")): record for record in usable if record.get("message_id")}
    by_id = {str(record.get("job_id")): record for record in usable if record.get("job_id")}
    found, job, taken = [], None, set()
    for row in rows:
        if row.get("role") == "user":
            asked = web_said.answer_record(row, questions, taken) if not row.get("message_id") else None
            if asked is not None:
                own = by_message.get("answer-" + str(asked.get("token"))) or (
                    None if asked.get("continuation_job_id") else by_id.get(str(asked.get("job_id") or "")))
            else:
                own = by_message.get(str(row.get("message_id") or ""))
            if own is not None or job is None:
                job = own
            found.append([row, own, asked])
        else:
            if job is not None and not ran_at(job, epoch_seconds(row.get("time")) or 0):
                job = None  # Queued behind the task that answers, or ended before (an automatic retry went on and answered).
            found.append([row, by_id.get(str(row.get("job_id") or "")) or job, None])
            job = None
    used = {id(entry[1]) for entry in found if entry[1] is not None and entry[0].get("role") != "user"}
    for entry in found:
        if entry[0].get("role") == "user" or entry[1] is not None:
            continue
        at = epoch_seconds(entry[0].get("time")) or 0
        began = [(board_read.started_at(record), index) for index, record in enumerate(usable) if id(record) not in used
                 and record.get("status") not in RUNNING and ran_at(record, at)]
        if began:
            entry[1] = usable[max(began)[1]]
            used.add(id(entry[1]))
    for row, job, asked in found:
        yield row, job, asked


def ran_at(record, at) -> bool:
    """Whether an answer line written at ``at`` can be the task ``record``'s: it had started by then (2 s for the clocks) and was
    last written at most PAIR_SLACK seconds before (its line is written as its result goes out, then its record)."""
    return bool(at) and board_read.started_at(record) <= at + 2 and at <= moment(record.get("updated_at")) + PAIR_SLACK


def answered(questions, records) -> dict:
    """{("owner"|"agent", job key): [{question, choice}]} of the topic's answered question cards (data contract v4), from
    the question records alone, never a turn's words: an answer sent on as a follow-up task (its message ``answer-<token>``)
    is the owner's turn of that task; one handed to the task that asked it, which went on (a native question), is that
    task's own turn. A question skipped (不回答此题, a 补充说明 alone, or feedback on the questions) is NOT_ANSWERED."""
    follow = {str(record.get("message_id") or ""): record for record in records}
    found = {}
    for row in questions:
        answers = row.get("answers")
        if not isinstance(answers, dict) or not answers or not row.get("token"):
            continue
        listed = answer_rows(row)
        if not listed:
            continue
        after = follow.get("answer-" + str(row["token"]))
        if after is not None:
            found[("owner", job_key(after.get("message_id"), after.get("job_id")))] = listed
            continue
        if row.get("continuation_job_id"):
            continue  # Its follow-up task is not among the records: no turn to put it on.
        asked = next((record for record in records if record.get("job_id") == row.get("job_id")), None)
        if asked is not None:
            found.setdefault(("agent", job_key(asked.get("message_id"), asked.get("job_id"))), []).extend(listed)
    return found


def put_images(data, refs) -> None:
    if refs:
        data["images"] = refs
    else:
        data.pop("images", None)


def put_answers(data, answered, job, owner) -> None:
    if not answered or job is None:
        return
    listed = answered.get(("owner" if owner else "agent", job_key(job.get("message_id"), job.get("job_id"))))
    if listed:
        data["answers"] = listed


def retried(records, entries) -> dict:
    """{id(the job of an answer turn): [the tasks before it that it retried and no answer line took]}: a task the bridge's restart
    interrupted (or that failed with no line) and that an automatic retry (its record's ``retry_of``, app/auto_retry.py) went on
    with is part of the turn the retry answers: its tokens count there."""
    taken = {id(job) for _, data, job in entries if job is not None and data.get("role") == "agent"}
    by_message = {str(record.get("message_id")): record for record in records if record.get("message_id")}
    out = {}
    for _, data, job in entries:
        if job is None or data.get("role") != "agent":
            continue
        chain, seen, before = [], {id(job)}, by_message.get(str(job.get("retry_of") or ""))
        while before is not None and id(before) not in seen and id(before) not in taken and not board_read.unrun(before):
            chain.append(before)
            seen.add(id(before))
            before = by_message.get(str(before.get("retry_of") or ""))
        if chain:
            out[id(job)] = chain
    return out


def first_came(state, member):
    """When ``member``'s first task (by job number) that ran came in (its record's ``created_at``, else its start), None while it has
    none: what ``lead_starts`` pairs a member with its lead's turn by. Never changes once there is one."""
    jobs = [record for record in topic_job_records(state, member) if not board_read.unrun(record)]
    if not jobs:
        return None
    first = min(jobs, key=board_read.job_number)
    return moment(first.get("created_at")) or board_read.started_at(first)


def lead_starts(state, project, records, *, came=None, label=None, topic=None) -> dict:
    """{job key of a lead's turn: [the member topics that turn started]}: a member belongs to the latest turn of the lead that began
    before the member's first task came in. ``came(member)``, ``label(member)`` and ``topic(member)`` (its topic.json) are
    ``first_came``, board_read.topic_label and read_object unless a caller keeps them (app/web_collect.py: each look builds a running
    lead every second, and its members' records were read again each time, T1083)."""
    came = came or (lambda member: first_came(state, member))
    label = label or (lambda member: board_read.topic_label(state, member))
    topic = topic or (lambda member: read_object(topic_file(state, member)))
    turns = sorted((board_read.started_at(record), job_key(record.get("message_id"), record.get("job_id")))
                   for record in records if not board_read.unrun(record))
    out = {}
    for member in project.get("threads") or ():
        if not isinstance(member, str):
            continue
        at = came(member)
        if at is None:
            continue
        owner = [key for began, key in turns if began <= at + 2]
        if not owner:
            continue
        number, title = label(member)
        out.setdefault(owner[-1], []).append({"key": member, "number": int(number[1:]) if number[1:].isdigit() else 0, "title": title,
                                              "harness": str(topic(member).get("harness_id") or "")})
    return out


MAX_SOURCE_TOPICS = 6
QUESTION_SUMMARY_CHARS = 300
_TOPIC_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])T([1-9]\d{0,5})(?![A-Za-z0-9_])")
_RAW_TOPIC_NUM_RE = re.compile(r"^[Tt]([1-9]\d{0,5})$")


def _trim_paragraphs(text: str, limit: int) -> str:
    """Clean and trim multi-paragraph text while preserving intentional paragraph breaks."""
    cleaned_lines = [line.rstrip() for line in web_images.scrub(text).replace("\r\n", "\n").replace("\r", "\n").strip().split("\n")]
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned_lines)).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def asking_job(row, records=(), state=None) -> dict | None:
    """Locate the asking job record from ``records`` or by O(1) disk lookup on ``job_key`` when ``records`` is empty."""
    qid = str(row.get("job_id") or "")
    qkey = str(row.get("job_key") or "")
    if qid or qkey:
        for rec in records or ():
            if not isinstance(rec, dict):
                continue
            if (qid and str(rec.get("job_id") or "") == qid) or (qkey and str(rec.get("key") or "") == qkey):
                return rec
    if state is not None and qkey:
        return find_job_record(Path(state), qkey)
    return None


def asking_turn(row, records=(), state=None) -> str:
    """The key of the turn that asked question ``row``: the card's own ``job_key``, else its asking job's; '' when not known."""
    if row.get("job_key"):
        return str(row["job_key"])
    found = asking_job(row, records, state)
    return str(found.get("key") or "") if isinstance(found, dict) else ""


def source_refs(row, topic: str, records=(), *, project: str = "", state=None, limit: int = MAX_SOURCE_TOPICS,
                receipts=None) -> list[tuple[str, bool, bool]]:
    """``(topic_id, inferred, auto_linked)`` of each source member topic of question ``row`` via the 5-level priority chain,
    deduplicated. Uses ``core/topics.py topic_number_index`` (zero private directory scans) and stops before heavier
    lower-priority scans once ``limit`` sources are collected. ``receipts``: batched callback replacing
    ``project_lead.taken_receipts`` to avoid repeated inbox scans across many cards."""
    cap = max(1, int(limit))
    chat = str(row.get("chat_id") or "").strip()
    pid = str(project or "").strip()
    if not pid and state is not None and topic:
        lead_rec = projects.lead_record(state, topic, chat or None)
        if isinstance(lead_rec, dict) and lead_rec:
            pid = str(lead_rec.get("id") or "")
    proj_rec = projects.read_record(state, pid) if (state is not None and pid) else {}
    is_steward_proj = isinstance(proj_rec, dict) and "coordinating" in proj_rec
    project_threads: set[str] = set(proj_rec.get("threads") or ()) if isinstance(proj_rec, dict) else set()
    if is_steward_proj and state is not None:
        for sub_pid in proj_rec.get("coordinating") or ():
            if not isinstance(sub_pid, str) or not sub_pid:
                continue
            sub = projects.read_record(state, sub_pid)
            if isinstance(sub, dict) and sub:
                if sub.get("lead_topic_id"):
                    project_threads.add(str(sub["lead_topic_id"]))
                project_threads.update(t for t in (sub.get("threads") or ()) if isinstance(t, str) and t)
    num_index = None

    def _by_number(num: int) -> str:
        nonlocal num_index
        if state is None or num <= 0:
            return ""
        if num_index is None:
            num_index = topic_number_index(state)
        if chat:
            tid = num_index.by_chat_num.get((chat, num), "")
            if tid:
                return tid
        found = num_index.by_num.get(num)
        if found and (is_steward_proj or not chat or found[1] == chat or found[0] in project_threads):
            return found[0]
        return ""

    def _resolve_ref(raw: object, require_existing: bool = False) -> str:
        if isinstance(raw, dict):
            raw = raw.get("topic_key")
        if not isinstance(raw, str):
            return ""
        text = raw.strip()
        if not text:
            return ""
        matched = _RAW_TOPIC_NUM_RE.fullmatch(text)
        if matched:
            tid = _by_number(int(matched.group(1)))
            return tid if tid and tid != topic else ""
        if text == topic or "/" in text or "\\" in text or text.startswith("."):
            return ""
        if require_existing and (state is None or not topic_file(Path(state), text).is_file()):
            return ""
        return text

    collected: list[tuple[str, bool, bool]] = []
    seen: set[str] = set()

    def _add(tid: str, inferred: bool = False, auto_linked: bool = False) -> None:
        if tid and tid != topic and tid not in seen:
            seen.add(tid)
            collected.append((tid, inferred, auto_linked))

    # Level 1: explicit source_topics saved on the question record.
    is_auto = row.get("auto_linked") is True
    for raw in row.get("source_topics") or ():
        _add(_resolve_ref(raw), auto_linked=is_auto)

    # Level 2: high-risk deploy.topics / approval.topics.
    for q in row.get("questions") or ():
        if not isinstance(q, dict):
            continue
        for scope_key in ("deploy", "approval"):
            scope = q.get(scope_key)
            if isinstance(scope, dict):
                for raw in scope.get("topics") or ():
                    _add(_resolve_ref(raw))

    # Level 3: asking job's handoff_ref.from_room (skip once cap is already satisfied).
    if len(collected) < cap:
        asked_by = asking_job(row, records, state)
        if isinstance(asked_by, dict):
            href = asked_by.get("handoff_ref")
            frm = str(href.get("from_room") or "") if isinstance(href, dict) else ""
            if frm.startswith("topic:"):
                _add(_resolve_ref(frm[6:]))

    # Level 4: member topics from this lead turn's taken inbox receipts (skip once cap is already satisfied).
    if len(collected) < cap and state is not None and pid:
        qkey = asking_turn(row, records, state)
        is_lead_owner = (
            row.get("origin") == "project_ask"
            or (isinstance(proj_rec, dict) and str(proj_rec.get("lead_topic_id") or "") == topic)
        )
        if qkey and is_lead_owner:
            for item in (receipts or project_lead.taken_receipts)(state, pid, qkey):
                if isinstance(item, dict):
                    _add(_resolve_ref(item.get("thread")))

    # Level 5: Txxxx references extracted from summary / context / background / evidence / cost text (existing topics only).
    if len(collected) < cap and state is not None:
        chunks: list[str] = []
        if isinstance(row.get("summary"), str) and row["summary"]:
            chunks.append(row["summary"])
        for q in row.get("questions") or ():
            if not isinstance(q, dict):
                continue
            for key in ("context", "background", "evidence", "cost"):
                if isinstance(q.get(key), str) and q[key]:
                    chunks.append(q[key])
            pack = q.get("decision_pack")
            if isinstance(pack, dict):
                for key in ("background", "evidence", "cost"):
                    if isinstance(pack.get(key), str) and pack[key]:
                        chunks.append(pack[key])
        for chunk in chunks:
            for match in _TOPIC_NUM_RE.finditer(chunk):
                _add(_resolve_ref("T" + match.group(1), require_existing=True), inferred=True)
    return collected


def source_items(refs, chat: str = "", *, state=None, limit: int = MAX_SOURCE_TOPICS) -> tuple[list[dict], int]:
    """``refs`` (``source_refs``) as a question shows them, each topic's current number and title: at most ``limit``
    items and the count of omitted overflow entries."""
    cap = max(1, int(limit))
    omitted = max(0, len(refs) - cap)
    items: list[dict] = []
    for tid, inferred, auto_linked in refs[:cap]:
        num = topic_number(Path(state), tid) if state is not None else 0
        raw_title = topic_title(Path(state), tid) if state is not None else ""
        title = cut(web_images.scrub(raw_title), 80) if raw_title else ""
        entry: dict = {"topic_key": tid, "number": num, "title": title}
        if inferred:
            entry["inferred"] = True
        if auto_linked:
            entry["auto_linked"] = True
        items.append(entry)
    return items, omitted


def resolve_question_sources(row, topic: str, records=(), *, project: str = "", state=None,
                             limit: int = MAX_SOURCE_TOPICS) -> tuple[list[dict], int]:
    """``source_items`` of the source topics of question ``row`` (``source_refs``), at most ``limit`` and how many more."""
    refs = source_refs(row, topic, records, project=project, state=state, limit=limit)
    return source_items(refs, str(row.get("chat_id") or "").strip(), state=state, limit=limit)


def source_fields(row, refs, state=None) -> dict:
    """What the page draws of the source topics ``refs`` (``source_refs``) of question ``row``; {} without any."""
    items, omitted = source_items(refs, str(row.get("chat_id") or "").strip(), state=state)
    if not items:
        return {}
    return {
        "source_topic_key": items[0]["topic_key"],
        "source_topics": items,
        **({"source_topics_omitted": omitted} if omitted else {}),
    }


def question(row, topic, count, project="", number=0, records=(), rows=(), *, state=None):
    """The page's item of question ``row``, None for one it does not show: ``question_body`` with ``source_fields``."""
    made = question_body(row, topic, count, project, number, records, rows, state=state)
    if made is None:
        return None
    return {**made, **source_fields(row, source_refs(row, topic, records, project=project, state=state), state)}


def decision_page_of(row) -> dict | None:
    """The 1-minute decision background HTML page attached to question ``row``, sanitized for web_sync."""
    page = row.get("decision_page") if isinstance(row, dict) else None
    if not isinstance(page, dict):
        return None
    raw_path = str(page.get("path") or "").strip()
    name = str(page.get("name") or (Path(raw_path).name if raw_path else "") or "1分钟决策背景.html")[:200]
    out = {"name": name, "kind": "decision"}
    if raw_path:
        try:
            lp = Path(raw_path).expanduser().resolve()
            roots = (Path.home().resolve(), Path("/tmp").resolve(), Path("/private/tmp").resolve())
            if lp.is_file() and any(lp == root or root in lp.parents for root in roots):
                out["path"] = str(lp)
                out["size"] = lp.stat().st_size
        except OSError:
            pass
    link = str(page.get("url") or "").strip()
    if link.startswith("https://"):
        out["link"] = link[:2000]
    if "size" not in out and type(page.get("size")) is int and page["size"] >= 0:
        out["size"] = page["size"]
    if page.get("uploading") is True and "link" not in out:
        out["uploading"] = True
    return out if ("path" in out or "link" in out or out.get("uploading")) else None


def question_body(row, topic, count, project="", number=0, records=(), rows=(), *, state=None):
    """``question`` without its source topics, for a caller that batches source resolution (``web_collect.question_sources``)."""
    status = row.get("status", "pending")
    if status == "pending" and row.get("display_pending"):
        return None  # Held for a project's lead: not the owner's yet.
    is_steward = isinstance(row.get("steward"), dict)
    shown = []
    for index, each in enumerate(q for q in row.get("questions") or () if isinstance(q, dict)):
        q_item = {
            "id": str(each.get("id") or index),
            "header": str(each.get("header") or ""),
            "question": str(each.get("question") or ""),
            "options": [{"label": str(o.get("label") or ""), "description": str(o.get("description") or "")}
                        for o in each.get("options") or () if isinstance(o, dict)],
            "multiple": bool(each.get("multiple")),
            "context": question_context(each),  # The card's 背景 line (data contract v20).
            "must_owner": question_must_owner(each, steward=is_steward),
        }
        for extra_key, lim in (("background", 300), ("evidence", 300), ("cost", 200)):
            val = each.get(extra_key)
            if isinstance(val, str) and val.strip():
                q_item[extra_key] = _trim_paragraphs(val, lim)
        shown.append(q_item)
    answers = row.get("answers") if isinstance(row.get("answers"), dict) else {}
    said = web_images.scrub("；".join("、".join(str(a) for a in (value.get("answers") if isinstance(value, dict) else [value]) or ())
                                      for value in answers.values()))
    cancelled_delivery = row.get("delivery_cancelled") is True or row.get("delivery_state") == "cancelled"
    state_word = "cancelled" if cancelled_delivery else QUESTION_STATES.get(status, "answered")
    if not cancelled_delivery and ((state_word == "open" and triage.held(row)) or (
        triage.state(row) == triage.HELD and (status == "submitting" or row.get("delivery_state") == "awaiting_ack")
    )):
        state_word = "held"  # The lead has it first (COVEY_PROJECT_TRIAGE): not the owner's to answer, so not 等你 on the page.
    closed_at, closed_by = closed(row, state_word, records, rows)
    review = {}
    if isinstance(row.get("steward"), dict):
        review = {"steward": {**row["steward"], **{key: triage.of(row)[key] for key in ("why", "context", "recommend", "if_not")
                                                  if triage.of(row).get(key)}}}
    card_summary = _trim_paragraphs(str(row.get("summary") or ""), QUESTION_SUMMARY_CHARS) if isinstance(row.get("summary"), str) and row["summary"].strip() else ""
    decision_page = decision_page_of(row)
    return {"topic_key": topic, "turn_key": f"{topic}:{count + 1}" if status == "pending" else "", "questions": shown, **review,
            "state": state_word, "answer": said, "asked_at": moment(row.get("created_at")),
            "answered_at": closed_at if state_word == "answered" else None, "closed_at": closed_at, "closed_by": closed_by,
            "project_key": project, "topic_number": number,
            **({"summary": card_summary} if card_summary else {}),
            **({"decision_page": decision_page} if decision_page else {}),
            **lesser(row, state_word, closed_by)}


def lesser(row, state, closed_by) -> dict:
    """What the page needs of 不处理 beside 提交回答 (data contract v20, v29; cards/question_cards.py aside_offered): ``extras`` whether
    it can be clicked on an open question, ``restorable`` whether a question set aside (``closed_by`` set_aside) can still be opened
    again (its topic's next turn has not taken it). v29 took 先问一句 off, and with it ``asked``."""
    return {"extras": bool(state == "open" and aside_offered(row)), "restorable": closed_by == "set_aside"}


def closed(row, state, records=(), rows=()) -> tuple:
    """(closed_at, closed_by) of a question record whose web ``state`` is ``state`` (data contract v9): when it stopped waiting
    (epoch seconds, None when not known) and how. ``closed_by``: owner (answered), feedback (a 补充说明 alone or feedback on the
    questions), skipped (每题都选了不回答), lead (the project's lead answered it, COVEY_PROJECT_TRIAGE), lead_bounce (the lead
    bounced it back to the member topic without reaching the owner), superseded (a later
    question of the topic folded it), stale (daily maintenance closed it), switched, rewound, lead_stop, web_stop or cancelled;
    "" while it is open or held. The time is the record's own (core/store.py SETTLED_STAMPS); a record from before it has none,
    so: an answer's follow-up task (``answer-<token>``) was created then, the lead's triage move, the newer question that folded
    it, the asking task's last write when it was cancelled with it."""
    if state == "held":
        return None, "lead_bounce_pending" if is_lead_bounce(row) else ""
    if state not in ("answered", "cancelled"):
        return None, ""
    if row.get("status") == SET_ASIDE:  # 不处理, not taken by the topic's next turn yet: 撤销 can still open it (v20).
        return moment(row.get("set_aside_at")) or None, "set_aside"
    found = triage.of(row)
    if state == "answered":
        submitter = actual_submitter(row)
        unconfirmed = (
            row.get("status") == "uncertain"
            or row.get("delivery_state") == "awaiting_ack"
            or found.get("delivery_outcome") == "unconfirmed"
            or (found.get("state") == triage.ESCALATED and found.get("by") == "error" and submitter != "owner")
        )
        if unconfirmed and submitter in ("lead_bounce", "lead", "steward"):
            how = f"{submitter}_unconfirmed"
        elif found.get("state") == triage.ANSWERED:
            how = "steward" if isinstance(row.get("steward"), dict) else "lead"
        elif submitter == "lead_bounce":
            how = "lead_bounce"
        elif submitter in ("lead", "steward"):
            how = submitter
        elif row.get("response_kind") == "feedback":
            how = "feedback"
        else:
            how = "skipped" if all(each["choice"] == NOT_ANSWERED for each in answer_rows(row) or [{"choice": ""}]) else "owner"
        follow = next((record for record in records if record.get("message_id") == "answer-" + str(row.get("token") or "")), None)
        at = (moment(row.get("answered_at")) or moment((follow or {}).get("created_at"))
              or (moment(found.get("at")) if how in ("lead", "steward", "lead_bounce", "lead_unconfirmed", "steward_unconfirmed", "lead_bounce_unconfirmed") else 0.0))
        return at or None, how
    if row.get("status") == "superseded":
        newer = next((other for other in rows if other.get("token") and other.get("token") == row.get("superseded_by")), None)
        return (moment(row.get("cancelled_at")) or moment((newer or {}).get("created_at"))) or None, "superseded"
    asked = next((record for record in records if record.get("job_id") == row.get("job_id")), None)
    at = moment(row.get("cancelled_at")) or moment(row.get("answered_at")) or (moment((asked or {}).get("updated_at")) if asked else 0.0)
    reason = str(row.get("cancel_reason") or "")
    return at or None, reason if reason in CANCEL_REASONS else "cancelled"


def answer_rows(record) -> list:
    """[{question, choice}] of a question record's saved answers, in its questions' order: the options chosen or the words
    written, several joined with "、"; NOT_ANSWERED for a question skipped or one the owner gave feedback on instead."""
    answers = record.get("answers") if isinstance(record.get("answers"), dict) else {}
    feedback = record.get("response_kind") == "feedback"
    out = []
    for index, question in enumerate(q for q in record.get("questions") or () if isinstance(q, dict)):
        given = answers.get(question.get("id"), answers.get(str(index)))
        given = given.get("answers") if isinstance(given, dict) else given
        parts = [str(part) for part in (given if isinstance(given, list) else [given] if given else []) if str(part).strip()]
        parts = [part for part in parts if part != SKIPPED]
        out.append({"question": str(question.get("question") or question.get("header") or "")[:500],
                    "choice": NOT_ANSWERED if feedback or not parts else web_images.scrub("、".join(parts))[:500]})
    return out


# What the page is told when it answers a question that no longer waits (app/web_ops.py answer): who closed it, how, and what
# the owner can do now. ``closed``'s ``closed_by`` picks the line; {at} is when, {answer} what was answered.
SETTLED_WORDS = {
    "owner": "这题你已经{where}答过了（{at}）：{answer}。这次没有再交给任务；要改主意，在这个话题里直接说一句。",
    "feedback": "这题你已经{where}发过补充说明（{at}），题目算没答。还要说什么，在这个话题里直接说一句。",
    "skipped": "这题你已经{where}选了不回答（{at}）。要接着说，在这个话题里直接说一句。",
    "set_aside": "这组题你已经{where}点了先不管（{at}），每题记为不回答。要回答，先点撤销再答；或在这个话题里直接说一句。",
    "lead": "专项负责人已经替你答了（{at}）：{answer}。不对的话，在专项卡的分流记录里点「不对」，或在这个话题里直接说一句改过来。",
    "lead_pending": "专项负责人已发起代答，正在等待原任务确认；不需要你处理。",
    "lead_bounce": "专项负责人已经把这题打回原话题自查补齐（{at}），不需要你处理。还要补充的话，在这个话题里直接说一句。",
    "lead_bounce_pending": "专项负责人已发起打回原话题自查补齐，正在等待原任务确认；不需要你处理。",
    "lead_bounce_unconfirmed": "专项负责人的打回已保存，但送达状态未确认（{at}）；请先核对话题进展。",
    "lead_unconfirmed": "专项负责人的代答已保存，但送达状态未确认（{at}）；请先核对任务进展，勿重复作答。",
    "steward": "{who}已经按你的既有依据替你答了（{at}）：{answer}。要改主意，在原话题里直接说一句。",
    "steward_pending": "{who}已发起代答，正在等待原任务确认；不需要你处理。",
    "steward_unconfirmed": "{who}的代答已保存，但送达状态未确认（{at}）；请先核对任务进展，勿重复作答。",
    "superseded": "这组问题已经收起：话题后来又问了新的问题（{at}）。请答新的那组。",
    "stale": "这题放了太久，已被每日维护关掉（{at}）。要继续，在这个话题里直接说一句。",
    "switched": "话题换了配置，这题作废了（{at}）。直接在话题里回复新模型就行。",
    "rewound": "这一轮已经回退，这题作废了（{at}）。要接着做，在话题里重新说一句。",
    "lead_stop": "负责人按你的意思停了这个话题，这题作废了（{at}）。要接着做，在话题里说一句。",
    "web_stop": "你在网页上停了这个话题，这题作废了（{at}）。要接着做，在话题里说一句。",
    "cancelled": "这题的任务已经停了或撤回了问题，这题作废了（{at}）。要接着做，在话题里重新说一句。",
}
SAVING_WORDS = "你的回答已经保存，正在交给任务；这次没有重复发送，稍等看话题里的结果。"
WEB_EVENT = web_sync.PREFIX  # A question record's answer_event starts so for an answer the web page sent (app/web_ops.py).


def settled_words(row, records=(), rows=()) -> str:
    """What the page is told about the question record ``row`` that no longer waits for the owner (its status not pending):
    one of SETTLED_WORDS, or SAVING_WORDS while the owner's own answer is on its way."""
    status = row.get("status", "pending")
    cancelled_delivery = row.get("delivery_cancelled") is True or row.get("delivery_state") == "cancelled"
    who = (row.get("steward") or {}).get("name") or "幕僚长" if isinstance(row.get("steward"), dict) else "幕僚长"
    if not cancelled_delivery:
        submitter = actual_submitter(row)
        held_in_flight = (
            triage.state(row) == triage.HELD
            and (status == "submitting" or row.get("delivery_state") == "awaiting_ack")
        )
        if held_in_flight or (status == "submitting" and submitter != "owner"):
            if submitter == "lead_bounce":
                return SETTLED_WORDS["lead_bounce_pending"]
            if submitter == "steward":
                return SETTLED_WORDS["steward_pending"].format(who=who)
            if submitter == "lead":
                return SETTLED_WORDS["lead_pending"]
        if status in ("submitting", "uncertain"):
            if submitter == "owner":
                return SAVING_WORDS
            at, how = closed(row, "answered", records, rows)
            when = time.strftime("%m-%d %H:%M", time.localtime(at)) if at else "时间不详"
            return SETTLED_WORDS.get(how, SETTLED_WORDS["cancelled"]).format(at=when, answer="（没有选项）", where="在飞书里", who=who)
    state = "cancelled" if cancelled_delivery else QUESTION_STATES.get(status, "answered")
    at, how = closed(row, state, records, rows)
    when = time.strftime("%m-%d %H:%M", time.localtime(at)) if at else "时间不详"
    answer = "；".join(each["choice"] for each in answer_rows(row) if each["choice"] != NOT_ANSWERED) or "（没有选项）"
    where = "在网页上" if str(row.get("answer_event") or row.get("set_aside_event") or "").startswith(WEB_EVENT) else "在飞书里"
    return SETTLED_WORDS.get(how, SETTLED_WORDS["cancelled"]).format(at=when, answer=answer[:200], where=where, who=who)
