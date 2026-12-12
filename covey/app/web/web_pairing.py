"""网页工作台同步里不碰 Collector 缓存的那部分 (app/web/web_collect.py): 把话题历史的每一行配上它的任务记录 (pair, retried)、
把答过的问题挂到轮次上 (answered, put_answers, answer_rows)、问题怎样、何时关闭 (question, closed)、关掉的问题怎么跟用户说 (settled_words) 和负责人哪一轮
派出了哪些成员 (lead_starts). Pure functions of what the caller read: they read no cache, hold no state and take no lock; the
one read of the disk they make is lead_starts' (a member's task records), as the method it was had made."""
from __future__ import annotations

import re
import time
from bisect import bisect_left, bisect_right

from covey.app.web import web_images, web_said
from covey.app.web.web_said import NOT_ANSWERED  # turn.data answers' choice of a question the owner chose not to answer (data contract v4).
from covey.app.answers import SKIPPED
from covey.cards.question_cards import DELEGATE, DELEGATE_LABEL, SET_ASIDE, aside_offered, delegate_offered
from covey.core import board_read, night_auto_advance, triage, web_sync
from covey.core.jobs import job_key, topic_job_records
from covey.core.metrics import finite, timings_of
from covey.core.state import epoch_seconds, read_object
from covey.core.statuses import RUNNING
from covey.core.text import cut
from covey.core.topics import topic_file

PAIR_SLACK = 300  # Seconds after a task's record was last written that an answer line with no other task may still be its own (pair).
WEB_CONTEXT_CHARS = 2000  # Web question cards preserve full paragraphs without Feishu's 120-char single-line cut.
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

    - An answer line written with its task (``job_id``, app/turns/worker.py) has it. A user line is paired by its message id;
      an answer's line has none and is paired by its question record (web_said.answer_record), with the task the answer started
      (its message ``answer-<token>``) or, for one handed to the task that asked, that task. The next answer line has the job of
      the user line before it.
    - A user line with no task of its own while the task of the line before has not answered yet (a supplement the lead or the
      owner sent into the running task, app/steer/steering.py: its record is merged or there is none) leaves that task to the answer,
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


def _job_id_of(record) -> int:
    try:
        return int((record or {}).get("job_id") or 0)
    except (TypeError, ValueError):
        return 0


EXEC_START = ("dispatched", "backend_requested", "backend_started", "first_output", "execution_finished")


def _exec_start(record):
    """When ``record`` began executing (excluding ``queued``/``received``), or None if not yet started."""
    timings = timings_of(record)
    return next((float(timings[stage]) for stage in EXEC_START if finite(timings.get(stage))), None)


def _ran_before(earlier, later) -> bool:
    """Whether job ``earlier`` executed before ``later`` (actual execution start time when recorded, else job_id)."""
    eid, lid = _job_id_of(earlier), _job_id_of(later)
    if eid <= 0 or lid <= 0 or eid == lid:
        return False
    e_start, l_start = _exec_start(earlier), _exec_start(later)
    if e_start is not None and l_start is not None:
        return e_start < l_start or (e_start == l_start and eid < lid)
    if e_start is not None and l_start is None and (later or {}).get("status") == "queued":
        return True
    if l_start is not None and e_start is None and (earlier or {}).get("status") == "queued":
        return False
    return eid < lid


class _Latest:
    """The latest two positions (of different job ids) among the non-user rows added so far whose key is below a given one: a
    Fenwick tree over the keys' ranks, so that order_queued_users finds every user row's earlier reply in O(log H), not by a scan.
    Two, not one: a query that must leave out the user row's own job id still has the next latest."""

    def __init__(self, keys) -> None:
        self.keys = sorted(set(keys))
        self.rank = {key: idx + 1 for idx, key in enumerate(self.keys)}
        self.tree = [()] * (len(self.keys) + 1)

    def add(self, key, pos, jid) -> None:
        at = self.rank[key]
        pair = ((pos, jid),)
        tree = self.tree
        limit = len(tree)
        while at < limit:
            tree[at] = _latest_two(tree[at], pair)
            at += at & -at

    def below(self, key=None) -> tuple:
        """((pos, jid), ...) latest first, of the rows whose key is below ``key`` (None: all of them)."""
        if not self.keys:
            return ()
        at = len(self.keys) if key is None else bisect_left(self.keys, key)
        found = ()
        tree = self.tree
        while at > 0:
            found = _latest_two(found, tree[at])
            at -= at & -at
        return found


def _latest_two(one, other) -> tuple:
    if not one:
        return other
    if not other:
        return one
    if len(one) == 1 and len(other) == 1:
        p1, p2 = one[0], other[0]
        if p1 < p2:
            p1, p2 = p2, p1
        return (p1,) if p1[1] == p2[1] else (p1, p2)
    best1 = best2 = None
    for pair in (*one, *other):
        if best1 is None or pair > best1:
            if best1 is not None and best1[1] != pair[1]:
                best2 = best1
            best1 = pair
        elif pair[1] != best1[1] and (best2 is None or pair > best2):
            best2 = pair
    return (best1,) if best2 is None else (best1, best2)


def _latest_not(found, jid) -> int:
    """The position of the latest of ``found`` (_Latest.below) whose job id is not ``jid``; -1 when none."""
    return next((pos for pos, other in found if other != jid), -1)


def _earlier_replies(out) -> dict:
    """{index of a user row with a task: index of the last non-user row after it whose task ran before that user row's
    (``_ran_before``)} for the user rows that have one. ``_ran_before`` compares execution starts when both tasks have one and
    job ids otherwise, so the non-user rows go into four trees by what is known of their task (a start or not, queued or not);
    each user row asks the one or two that answer for its own task, and the rows are walked from the end so that only the rows
    after it are in them.

    An O(H) backward scalar pre-scan tracks the minimum execution order among replies after each row: when no user row can have
    an earlier reply after it (the common ordered history), no Fenwick trees are built at all; otherwise only replies after the
    earliest candidate user row enter the trees."""
    starts = {}

    def start(record):
        rid = id(record)
        if rid not in starts:
            starts[rid] = _exec_start(record)
        return starts[rid]

    min_by_start = None
    min_started_jid = None
    min_unstarted_jid = None
    min_unstarted_run_jid = None
    candidates = set()
    replies = []
    for pos in range(len(out) - 1, -1, -1):
        row, job, _ = out[pos]
        jid = _job_id_of(job)
        if row.get("role") != "user":
            if jid <= 0:
                continue
            began = start(job)
            replies.append((pos, job, jid, began))
            if began is not None:
                key = (began, jid)
                if min_by_start is None or key < min_by_start:
                    min_by_start = key
                if min_started_jid is None or jid < min_started_jid:
                    min_started_jid = jid
            else:
                if min_unstarted_jid is None or jid < min_unstarted_jid:
                    min_unstarted_jid = jid
                if job.get("status") != "queued" and (min_unstarted_run_jid is None or jid < min_unstarted_run_jid):
                    min_unstarted_run_jid = jid
            continue
        if jid <= 0:
            continue
        began = start(job)
        if began is not None:
            if (min_by_start is not None and min_by_start < (began, jid)) or (
                min_unstarted_run_jid is not None and min_unstarted_run_jid < jid
            ):
                candidates.add(pos)
        elif job.get("status") == "queued":
            if min_started_jid is not None or (min_unstarted_jid is not None and min_unstarted_jid < jid):
                candidates.add(pos)
        else:
            if (min_started_jid is not None and min_started_jid < jid) or (
                min_unstarted_jid is not None and min_unstarted_jid < jid
            ):
                candidates.add(pos)
    if not candidates:
        return {}
    floor_pos = min(candidates)
    tail_replies = [item for item in replies if item[0] > floor_pos]
    by_start = _Latest((began, jid) for _, _, jid, began in tail_replies if began is not None)
    started = _Latest(jid for _, _, jid, began in tail_replies if began is not None)
    unstarted = _Latest(jid for _, _, jid, began in tail_replies if began is None)
    unstarted_run = _Latest(jid for _, job, jid, began in tail_replies if began is None and job.get("status") != "queued")
    by_pos = {pos: (job, jid, began) for pos, job, jid, began in tail_replies}
    found = {}
    for pos in range(len(out) - 1, floor_pos - 1, -1):
        row, job, _ = out[pos]
        if row.get("role") != "user":
            if pos not in by_pos:
                continue
            job, jid, began = by_pos[pos]
            if began is None:
                unstarted.add(jid, pos, jid)
                if job.get("status") != "queued":
                    unstarted_run.add(jid, pos, jid)
            else:
                by_start.add((began, jid), pos, jid)
                started.add(jid, pos, jid)
            continue
        if pos not in candidates:
            continue
        jid = _job_id_of(job)
        began = start(job)
        if began is not None:  # Earlier: one that started before it (the job id breaks a tie), or never started and is not queued with a lower job id.
            last = max(_latest_not(by_start.below((began, jid)), jid), _latest_not(unstarted_run.below(jid), jid))
        elif job.get("status") == "queued":  # Earlier: any that started, or never did with a lower job id.
            last = max(_latest_not(started.below(), jid), _latest_not(unstarted.below(jid), jid))
        else:  # Not started, not queued: a lower job id.
            last = max(_latest_not(started.below(jid), jid), _latest_not(unstarted.below(jid), jid))
        if last >= 0:
            found[pos] = last
    return found


def order_queued_users(paired) -> list:
    """Move queued user rows written before an earlier task replied right after that reply, before supplements.

    When a message queues while an earlier task runs (or pauses behind an open question card while the answer turn runs
    first), its user line enters history.jsonl before those earlier turns reply. Keeping it right after the latest
    earlier reply (and before any supplement rows of the queued turn) preserves execution order and keeps ``seq``
    stable from running through completion.

    A user row goes after the last non-user row after it whose task ran before its own, past the user rows right there whose task
    also ran before its own. Non-user rows never move and a moved row has no such reply after it any more, so each row moves at
    most once, to a reply known from the start (``_earlier_replies``), and the rows move in the order they come: the user rows
    after each reply are put together in that order, and the rows that moved left out where they were. O(H log H) for H rows,
    where moving one at a time and scanning again from the top after each was O(H²) and more (2.9 s for 500 turns with 10
    queued ones).
    """
    out = list(paired)
    target = _earlier_replies(out)
    if not target:
        return out
    after = {-1: []}  # The user rows after each non-user row (-1: before the first) as (entry, its index when it is one that moves).
    last = -1
    for pos, entry in enumerate(out):
        if entry[0].get("role") != "user":
            last = pos
            after[pos] = []
        else:
            after[last].append((entry, pos))
    for pos in sorted(target):
        entry, rows = out[pos], after[target[pos]]
        at = 0
        while at < len(rows) and _ran_before(rows[at][0][1], entry[1]):
            at += 1
        rows.insert(at, (entry, None))
    ordered = []
    for pos, rows in after.items():
        if pos >= 0:
            ordered.append(out[pos])
        ordered.extend(entry for entry, was in rows if was not in target)
    return ordered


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
    interrupted (or that failed with no line) and that an automatic retry (its record's ``retry_of``, app/turns/auto_retry.py) went on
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
    jobs = [record for record in topic_job_records(state, member, readonly=True) if not board_read.unrun(record)]
    if not jobs:
        return None
    first = min(jobs, key=board_read.job_number)
    return moment(first.get("created_at")) or board_read.started_at(first)


def lead_starts(state, project, records, *, came=None, label=None, topic=None) -> dict:
    """{job key of a lead's turn: [the member topics that turn started]}: a member belongs to the latest turn of the lead that began
    before the member's first task came in. ``came(member)``, ``label(member)`` and ``topic(member)`` (its topic.json) are
    ``first_came``, board_read.topic_label and read_object unless a caller keeps them (app/web/web_collect.py: each look builds a running
    lead every second, and its members' records were read again each time, T1083)."""
    came = came or (lambda member: first_came(state, member))
    label = label or (lambda member: board_read.topic_label(state, member))
    topic = topic or (lambda member: read_object(topic_file(state, member)))
    turns = sorted((board_read.started_at(record), job_key(record.get("message_id"), record.get("job_id")))
                   for record in records if not board_read.unrun(record))
    begans = [began for began, _ in turns]
    out = {}
    for member in project.get("threads") or ():
        if not isinstance(member, str):
            continue
        at = came(member)
        if at is None:
            continue
        idx = bisect_right(begans, at + 2) - 1
        if idx < 0:
            continue
        number, title = label(member)
        out.setdefault(turns[idx][1], []).append({"key": member, "number": int(number[1:]) if number[1:].isdigit() else 0, "title": title,
                                                  "harness": str(topic(member).get("harness_id") or "")})
    return out


def web_question_context(each) -> str:
    """A question's background text for the web workbench: keep full paragraphs up to WEB_CONTEXT_CHARS without
    truncating at Feishu card's 120-character single-line limit."""
    raw = each.get("context") if isinstance(each, dict) else None
    if not isinstance(raw, str):
        return ""
    lines = [line.rstrip() for line in raw.replace("\r\n", "\n").replace("\r", "\n").strip().split("\n")]
    cleaned = web_images.scrub(re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip())
    if len(cleaned) <= WEB_CONTEXT_CHARS:
        return cleaned
    return cleaned[: WEB_CONTEXT_CHARS - 1].rstrip() + "…"


def _question_source_topic(row, topic, records=()) -> str:
    """Member topic key whose handoff prompted this question, from the asking job's ``handoff_ref``."""
    qid = str(row.get("job_id") or "")
    qkey = str(row.get("job_key") or "")
    if not (qid or qkey):
        return ""
    for rec in records:
        if (qid and str(rec.get("job_id") or "") == qid) or (qkey and str(rec.get("key") or "") == qkey):
            href = rec.get("handoff_ref")
            frm = str(href.get("from_room") or "") if isinstance(href, dict) else ""
            if frm.startswith("topic:"):
                src = frm[6:].strip()
                return src if src and src != topic else ""
            return ""
    return ""


def question(row, topic, count, project="", number=0, records=(), rows=()):
    status = row.get("status", "pending")
    if status == "pending" and row.get("display_pending"):
        return None  # Held for a project's lead: not the owner's yet.
    if status == "pending" and not triage.held(row) and not board_read.asks(row):
        return None  # Its card not sent yet, or its result to go first: no 等我 on any card, so not open on the page either (T978).
    shown = []
    for index, each in enumerate(q for q in row.get("questions") or () if isinstance(q, dict)):
        shown.append({"id": str(each.get("id") or index), "header": str(each.get("header") or ""), "question": str(each.get("question") or ""),
                      "options": [{"label": str(o.get("label") or ""), "description": str(o.get("description") or "")}
                                  for o in each.get("options") or () if isinstance(o, dict)],
                      "multiple": bool(each.get("multiple")),
                      "context": web_question_context(each)})
    answers = row.get("answers") if isinstance(row.get("answers"), dict) else {}
    said = web_images.scrub("；".join("、".join(str(a) for a in (value.get("answers") if isinstance(value, dict) else [value]) or ())
                                      for value in answers.values()))
    state = QUESTION_STATES.get(status, "answered")
    if state == "open" and triage.held(row):
        state = "held"  # The lead has it first (COVEY_PROJECT_TRIAGE): not the owner's to answer, so not 等你 on the page.
    closed_at, closed_by = closed(row, state, records, rows)
    # 夜间自动推进 (core/night_auto_advance.py): when an open card goes on with its recommended options (epoch seconds), else None.
    plan = night_auto_advance.plan(row) if state == "open" else None
    source_topic = _question_source_topic(row, topic, records) if state == "open" else ""
    return {"topic_key": topic, "turn_key": f"{topic}:{count + 1}" if status == "pending" else "", "questions": shown,
            "state": state, "answer": said, "asked_at": moment(row.get("created_at")),
            "answered_at": closed_at if state == "answered" else None, "closed_at": closed_at, "closed_by": closed_by,
            "auto_advance_at": plan["at"] if plan else None,
            "project_key": project, "topic_number": number,
            **({"source_topic_key": source_topic} if source_topic else {}),
            **lesser(row, state, closed_by), **auto_control(row, records)}


def auto_control(row, records=()) -> dict:
    """{"auto_control": ...} of a card that went on by itself (夜间托管 or 忙碌托管), {} for any other: where it stands and whether
    停下来 and 改选 still apply, read as 设置's list of the cards that went on lately reads it (core/night_auto_advance.py
    ``controls``), from the turn its answer started among ``records`` (its topic's jobs; the card's ``delivery_state`` without
    them). The page answers them with ``{stop_auto: true}`` or ``{override_auto: true}`` (app/web/web_ops.py ``auto_control``)."""
    if row.get("status") != "answered" or not night_auto_advance.auto_answered(row):
        return {}
    turn = str(row.get("continuation_job_id") or "")
    job = next((record for record in records if turn and str(record.get("job_id") or "") == turn), None)
    return {"auto_control": night_auto_advance.controls(row, str(job.get("status") or "") if job else "")}


def lesser(row, state, closed_by) -> dict:
    """What the page needs of 不处理 beside 提交回答 (data contract v20, v29; cards/question_cards.py aside_offered): ``extras`` whether
    it can be clicked on an open question, ``restorable`` whether a question set aside (``closed_by`` set_aside) can still be opened
    again (its topic's next turn has not taken it), ``delegatable`` whether low-risk one-click delegation is allowed, and the
    auto-advance hint, holdable state, the mode it was stamped in (``auto_advance_mode``: night, a 托管时段, or busy, the
    temporary window), its level and its window's name (``auto_advance_level``, ``auto_advance_label``, data contract v101)
    when present. A card that already went on by itself (``closed_by`` night_auto) says them too: the page titles it by them."""
    out = {"extras": bool(state == "open" and aside_offered(row)), "restorable": closed_by == "set_aside",
           "delegatable": bool(state == "open" and delegate_offered(row))}
    found = night_auto_advance.plan(row)
    if closed_by == "night_auto" or (state == "open" and found is not None):
        # The stamp stays on the answered record (core/night_auto_advance.py ``settled`` reads it too); one from before the
        # modes has no mode and is night's, one from before the levels is 标准.
        out.update(auto_advance_mode=night_auto_advance.stamped_mode(found), auto_advance_level=night_auto_advance.level_of(found),
                   auto_advance_label=night_auto_advance.label_of(found))
    if state == "open":
        hint = night_auto_advance.hint(row)
        if hint:
            out["auto_advance_hint"] = hint
        if found is not None:
            out["auto_advance_holdable"] = True
    return out


def closed(row, state, records=(), rows=()) -> tuple:
    """(closed_at, closed_by) of a question record whose web ``state`` is ``state`` (data contract v9): when it stopped waiting
    (epoch seconds, None when not known) and how. ``closed_by``: owner (answered), feedback (a 补充说明 alone or feedback on the
    questions), skipped (每题都选了不回答), lead (the project's lead answered it, COVEY_PROJECT_TRIAGE), night_auto (夜间自动推进
    answered it with its recommended options, core/night_auto_advance.py), superseded (a later
    question of the topic folded it), stale (daily maintenance closed it), switched, rewound, lead_stop, web_stop or cancelled;
    "" while it is open or held. The time is the record's own (core/store.py SETTLED_STAMPS); a record from before it has none,
    so: an answer's follow-up task (``answer-<token>``) was created then, the lead's triage move, the newer question that folded
    it, the asking task's last write when it was cancelled with it."""
    if state not in ("answered", "cancelled"):
        return None, ""
    if row.get("status") == SET_ASIDE:  # 不处理, not taken by the topic's next turn yet: 撤销 can still open it (v20).
        return moment(row.get("set_aside_at")) or None, "set_aside"
    found = triage.of(row)
    if state == "answered":
        if found.get("state") == triage.ANSWERED:
            how = "lead"
        elif night_auto_advance.auto_answered(row):
            how = "night_auto"
        elif row.get("response_kind") == "feedback":
            how = "feedback"
        else:
            how = "skipped" if all(each["choice"] == NOT_ANSWERED for each in answer_rows(row) or [{"choice": ""}]) else "owner"
        follow = next((record for record in records if record.get("message_id") == "answer-" + str(row.get("token") or "")), None)
        at = (moment(row.get("answered_at")) or moment((follow or {}).get("created_at"))
              or (moment(found.get("at")) if how == "lead" else 0.0))
        return at or None, how
    if row.get("status") == "superseded":
        newer = next((other for other in rows if other.get("token") and other.get("token") == row.get("superseded_by")), None)
        return (moment(row.get("cancelled_at")) or moment((newer or {}).get("created_at"))) or None, "superseded"
    asked = next((record for record in records if record.get("job_id") == row.get("job_id")), None)
    at = moment(row.get("cancelled_at")) or (moment((asked or {}).get("updated_at")) if asked else 0.0)
    reason = str(row.get("cancel_reason") or "")
    if reason == "web_stop_group":  # A group's topic stopped on the page (data contract v61): to the page it is its own stop.
        reason = "web_stop"
    return at or None, reason if reason in CANCEL_REASONS else "cancelled"


def answer_rows(record) -> list:
    """[{question, choice}] of a question record's saved answers, in its questions' order: the options chosen or the words
    written, several joined with "、"; NOT_ANSWERED for a question skipped or one the owner gave feedback on instead."""
    answers = record.get("answers") if isinstance(record.get("answers"), dict) else {}
    feedback = record.get("response_kind") == "feedback"
    delegated = record.get("response_kind") == DELEGATE
    out = []
    for index, question in enumerate(q for q in record.get("questions") or () if isinstance(q, dict)):
        given = answers.get(question.get("id"), answers.get(str(index)))
        given = given.get("answers") if isinstance(given, dict) else given
        parts = [str(part) for part in (given if isinstance(given, list) else [given] if given else []) if str(part).strip()]
        parts = [part for part in parts if part != SKIPPED]
        choice = (NOT_ANSWERED if feedback or not parts
                  else DELEGATE_LABEL if delegated
                  else cut(web_images.scrub("、".join(parts)), 500))
        prompt_text = question.get("question")
        if not prompt_text:
            prompt_text = question.get("header")
        out.append({"question": cut(str(prompt_text or ""), 500), "choice": choice})
    return out


# What the page is told when it answers a question that no longer waits (app/web/web_ops.py answer): who closed it, how, and what
# the owner can do now. ``closed``'s ``closed_by`` picks the line; {at} is when, {answer} what was answered.
SETTLED_WORDS = {
    "owner": "此题你已{where}回答过（{at}）：{answer}。本次未重复提交；如需调整，请直接在本话题发送消息。",
    "feedback": "此题你已{where}发送过补充说明（{at}），原题已跳过。如需继续，请直接在本话题发送消息。",
    "skipped": "此题你已{where}选择不回答（{at}）。如需继续，请直接在本话题发送消息。",
    "set_aside": "这组问题你已{where}选择暂不处理（{at}）。如需回答，请先点击撤销，或直接在本话题发送消息。",
    "lead": "专项负责人已代答（{at}）：{answer}。如需修改，请直接在本话题发送消息。",
    # {when}: the window it went on in (core/night_auto_advance.py ``when_words``): 夜里, 忙碌托管期间, 「午休」时段.
    "night_auto": "此题{when}没人回，已在 {at} 按推荐项自动推进：{answer}。这不算你同意；如需调整，请直接在本话题发送消息。",
    "superseded": "这组问题已收起：话题已提出新问题（{at}），请回答最新一组。",
    "stale": "此题已超时自动关闭（{at}）。如需继续，请直接在本话题发送消息。",
    "switched": "话题已更换配置，此题已作废（{at}）。请直接在本话题向新模型发送消息。",
    "rewound": "该轮已回退，此题已作废（{at}）。如需继续，请在本话题重新发送消息。",
    "lead_stop": "负责人已按要求停止本话题，此题已作废（{at}）。如需继续，请在本话题发送消息。",
    "web_stop": "你已在网页端停止本话题，此题已作废（{at}）。如需继续，请在本话题发送消息。",
    "cancelled": "任务已停止或已撤回问题，此题已作废（{at}）。如需继续，请在本话题重新发送消息。",
}
SAVING_WORDS = "回答已提交并正在交付任务，请勿重复发送，稍候查看话题进展。"
WEB_EVENT = web_sync.PREFIX  # A question record's answer_event starts so for an answer the web page sent (app/web/web_ops.py).


def settled_words(row, records=(), rows=()) -> str:
    """What the page is told about the question record ``row`` that no longer waits for the owner (its status not pending):
    one of SETTLED_WORDS, or SAVING_WORDS while its answer is on its way."""
    status = row.get("status", "pending")
    if status in ("submitting", "uncertain"):
        return SAVING_WORDS
    state = QUESTION_STATES.get(status, "answered")
    at, how = closed(row, state, records, rows)
    when = time.strftime("%m-%d %H:%M", time.localtime(at)) if at else "时间不详"
    answer = "；".join(each["choice"] for each in answer_rows(row) if each["choice"] != NOT_ANSWERED) or "（没有选项）"
    where = "在网页上" if str(row.get("answer_event") or row.get("set_aside_event") or "").startswith(WEB_EVENT) else "在飞书里"
    shown = answer if len(answer) <= 200 else answer[:199] + "…"
    return SETTLED_WORDS.get(how, SETTLED_WORDS["cancelled"]).format(
        at=when, answer=shown, where=where, when=night_auto_advance.when_words(night_auto_advance.plan(row)))
