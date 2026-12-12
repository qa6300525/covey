"""本周用量: the bot menu's item (app/panels/bot_menu.py) answered with a card of the last WINDOW_DAYS days' tasks.

The owner chose the items on a question card: the tasks and the topics they ran in, how the
tasks ended, each Harness's share of the tasks and of the tokens, and the tokens as input (cache hits
counted in it, as 任务详情 counts them), cache hits and output, a task's subtasks included. 本周 is the
last 7 × 24 hours, not the calendar week. A task is one job record created in the window that a backend
ran (core/jobs.py never_started leaves out launch cards and merged supplements), in any chat; a turn that
asked a question and the one that went on after the answer are two. The total and each Harness's token
share count the cache hits in (cards/weekly_usage.py total_tokens), as about nine tenths of the input. The counts
are read from the records at each click; nothing is stored. The card goes to the owner's private chat, with a record
of its own (<state>/FOLDER/<token>.json, app/menu_panel.py): a second menu click folds it in place, the next draws it
again with the figures of then.
Only the routed Harnesses are counted: a removed one's tasks are left out.

本周找你 (``reached``, the card's line and the evening digest's, app/panels/digest.py): how often the week's work reached the owner,
counted only, with no goal: 问题, the question cards that went out to him in the window (questions/ records with their card's
message, any chat; one a project's lead answered in his place while it was held never reached him, core/triage.py), and
停住, the window's tasks that ended 停住了 (core/look.py ``stopped``: failed, interrupted; not the ones he stopped himself).

The web page's 用量 (``history``, docs/web.md key ``usage``): the same tasks by local day, the HISTORY_DAYS that end today, and
the page's ranges (SPANS) summed, so a day's bar and a range's total are the card's count cut by the calendar. Its 用量明细
(``history`` with ``detail``, docs/web.md key ``usage_detail``): the same days, each with its tasks by topic and by model, so the page
sums whichever days it is asked for and ranks the topics, projects, models and Harnesses in them.
"""
from __future__ import annotations

import bisect
import collections
import re
import time
from pathlib import Path

from covey.app.menu_panel import MenuPanel
from covey.cards.weekly_usage import folded_card, total_tokens, usage_card, usage_text
from covey.core import butler, look, projects, topics, triage
from covey.core.jobs import jobs_dir, never_started, select_job_records
from covey.core.model_names import model_name
from covey.core.state import epoch_seconds, read_object
from covey.core.statuses import ENDED, NOT_ENDED
from covey.core.store import directory_store

WINDOW_DAYS = 7
HISTORY_DAYS = 90  # The web page's 用量 looks back this many local days, today the last (``history``).
SPANS = (7, 30, HISTORY_DAYS)  # Its ranges, each summed here: a range's topics are not the sum of its days'.
TOKEN_FIELDS = ("input_tokens", "cache_read_tokens", "output_tokens")
KIND = "weekly-usage"
FOLDER = "weekly-usage-cards"  # The cards' records (app/menu_panel.py).


def created_at(record):
    """When the job was created, in epoch seconds; None when its record does not say."""
    return epoch_seconds(record.get("created_at"))


def job_tokens(record):
    """The job's TOKEN_FIELDS with its subtasks' (subtask_usage per level, added as 任务详情 adds them), a lenient
    sum: a count that is not a non-negative int adds nothing. None when no part has an output count (stopped
    before the first response, a record from before counts)."""
    report = record.get("subtask_usage") if isinstance(record.get("subtask_usage"), dict) else {}
    levels = report.get("levels") if report.get("count") and isinstance(report.get("levels"), list) else []
    parts = [record, *(level for level in levels if isinstance(level, dict))]
    if not any(type(part.get("output_tokens")) is int for part in parts):
        return None
    return {key: sum(value for part in parts if type(value := part.get(key)) is int and value >= 0)
            for key in TOKEN_FIELDS}


def outcome(status):
    """A job status as the card counts it apart from ``ended``: done, continued, failed, cancelled, interrupted,
    active (any that a later one can follow) or other; the card reads ``continued`` (a turn after an answer)."""
    return status if status in ENDED else "active" if status in NOT_ENDED else "other"


def ended(record):
    """How the job ended as a state of docs/ui.md's word table (core/look.py STATES): 做完 (its result seen or not),
    停住了, 已停止 (the owner stopped it himself), 在做, 等你, 排队; ``idle`` for a status the table does not know."""
    return look.record_tone(record, seen=True)


def day_of(seconds):
    """The local date a job was created on, as the trend's label (``11-13``)."""
    return time.strftime("%m-%d", time.localtime(seconds))


def days(since, now):
    """The local dates from ``since`` to ``now``, oldest first: the trend's bars, the first and the last only part of
    a day."""
    found, at = [], since
    while at < now + 86400:
        label = day_of(min(at, now))
        if label not in found:
            found.append(label)
        at += 86400
    return found


def harness_of(record):
    """The Harness the card counts the job under."""
    return str(record.get("harness_id") or record.get("backend") or "")


def counted(record, since, now, titles=None):
    """Whether the card counts job ``record`` from ``since`` to ``now``: created then and a backend ran it; ``titles``: only
    a routed Harness's (None: any)."""
    return ((at := created_at(record)) is not None and since <= at <= now and not never_started(record)
            and (titles is None or harness_of(record) in titles))


def window(records, since, now, titles=None):
    """The tasks among ``records`` created from ``since`` to ``now`` that a backend ran; ``titles``: only the routed
    Harnesses' (None: every one's)."""
    return [r for r in records if counted(r, since, now, titles)]


def asked(state_dir, since, now) -> int:
    """本周找你's 问题: the questions asked from ``since`` to ``now`` whose card went out (``question_message_id``), in any
    chat, but one a project's lead answered while it was held from the owner (core/triage.py)."""
    return len(asked_times(state_dir, since, now))


def asked_times(state_dir, since, now) -> list[float]:
    """When each question ``asked`` counts from ``since`` to ``now`` was asked (epoch seconds): the 用量战报 counts them by
    its periods from one read (app/panels/report_data.py)."""
    def when(record):
        at = record.get("created_at")
        return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else epoch_seconds(at)

    def fresh(fields):  # A record changed before the window was asked before it too (its time unread: read whole).
        at = epoch_seconds(fields.get("updated_at"))
        return at is None or at >= since

    found = directory_store(Path(state_dir) / "questions").query(
        lambda record: (at := when(record)) is not None and since <= at <= now and bool(record.get("question_message_id"))
        and triage.state(record) != triage.ANSWERED, narrow=fresh, readonly=True)
    return [when(record) for _, record in found]


def reached(state_dir, now, titles=None, log=None) -> dict:
    """本周找你 now, for the evening digest: {questions, stopped} over the WINDOW_DAYS before ``now``, as the card counts them
    (``titles``: only the routed Harnesses' tasks; None: every one's)."""
    since = now - WINDOW_DAYS * 86400
    records = select_job_records(state_dir, lambda r: (created_at(r) or 0) >= since, log=log)
    return {"questions": asked(state_dir, since, now),
            "stopped": sum(1 for record in window(records, since, now, titles) if ended(record) == "stopped")}


def summarize(records, now, titles, questions=0):
    """The card's figures from the job records ``records``, for the WINDOW_DAYS before ``now``. ``titles``
    names the routed Harnesses by ID; a job of any other is left out. ``questions``: 本周找你's 问题 (``asked``)."""
    since = now - WINDOW_DAYS * 86400
    tasks = window(records, since, now, titles)
    tokens = dict.fromkeys(TOKEN_FIELDS, 0)
    harnesses = collections.defaultdict(lambda: {"tasks": 0, "tokens": 0, "input": 0, "cache": 0, "untracked": 0})
    untracked = 0
    daily = {label: {"day": label, "tasks": 0, "tokens": 0} for label in days(since, now)}
    for record in tasks:
        name = harness_of(record)
        harnesses[name]["tasks"] += 1
        day = daily.setdefault(day_of(created_at(record)), {"day": day_of(created_at(record)), "tasks": 0, "tokens": 0})
        day["tasks"] += 1
        counts = job_tokens(record)
        if counts is None:
            untracked += 1
            harnesses[name]["untracked"] += 1
            continue
        day["tokens"] += total_tokens(counts)
        for key in TOKEN_FIELDS:
            tokens[key] += counts[key]
        harnesses[name]["tokens"] += total_tokens(counts)
        harnesses[name]["input"] += counts["input_tokens"]
        harnesses[name]["cache"] += counts["cache_read_tokens"]
    rows = sorted(({"title": titles.get(name, name), **row} for name, row in harnesses.items()),
                  key=lambda row: (-row["tasks"], -row["tokens"], row["title"]))
    finished = collections.Counter(ended(r) for r in tasks)
    return {"days": WINDOW_DAYS, "since": since, "until": now, "tasks": len(tasks),
            "topics": len({r.get("topic_id") for r in tasks if r.get("topic_id")}),
            "outcomes": collections.Counter(outcome(r.get("status")) for r in tasks),
            "ended": finished, "daily": list(daily.values()),
            "harnesses": rows, "tokens": tokens, "untracked": untracked,
            "reached": {"questions": questions, "stopped": finished.get("stopped", 0)}}


class WeeklyUsage:
    """The 本周用量 menu item. ``runtime`` logs, ``messenger`` and ``voice`` answer, ``titles`` names each
    routed Harness on the card by ID."""

    def __init__(self, runtime, messenger, voice, titles):
        self.runtime, self.messenger, self.voice, self.titles = runtime, messenger, voice, titles
        self.menu = MenuPanel(self, KIND, FOLDER, "weekly-usage-card")

    def menu_items(self):
        """The bot menu's 用量 (app/unified.py menu)."""
        return {"weekly_usage": self.send}

    def menu_folds(self):
        """A second 用量 on its card, the newest in the chat (app/panels/bot_menu.py)."""
        return {"weekly_usage": self.fold}

    def send(self, ctx, chat_id, source, shown=None):
        """The card, as a new message in ``chat_id``; ``source`` (the menu click's event_id) keys it and its record,
        ``shown`` hears its message id. The Markdown goes instead when the card does not."""
        summary = self.summary(ctx, source)
        self.menu.open(ctx, chat_id, source, lambda token, record: usage_card(summary), usage_text(summary), shown=shown)

    def fold(self, ctx, chat_id, source, message_id):
        """The card the click ``source`` sent folded, or drawn again with the figures of now (app/menu_panel.py
        toggle)."""
        return self.menu.toggle(ctx, chat_id, source, message_id,
                                lambda token, record: usage_card(self.summary(ctx, source)),
                                lambda token, record: folded_card())

    def summary(self, ctx, source):
        """The card's figures now; one log line."""
        now = time.time()
        since = now - WINDOW_DAYS * 86400
        # Only the window's records are copied; an older one, or one without a time, is left in the cache.
        records = select_job_records(ctx.state_dir, lambda r: (created_at(r) or 0) >= since, log=self.runtime.log)
        summary = summarize(records, now, self.titles, asked(ctx.state_dir, since, now))
        self.runtime.log(f"weekly usage tasks={summary['tasks']} untracked={summary['untracked']} "
                         f"event={source[-10:]}")
        return summary


def local_days(now, count):
    """The ``count`` local days that end with the one of ``now``, oldest first: each one's date (``2026-11-21``) and the
    moment it starts."""
    t = time.localtime(now)

    def at(day, hour):  # mktime takes a day of the month out of its range as the days before or after it.
        return time.mktime((t.tm_year, t.tm_mon, t.tm_mday - count + 1 + day, hour, 0, 0, 0, 0, -1))
    return [(time.strftime("%Y-%m-%d", time.localtime(at(day, 12))), at(day, 0)) for day in range(count)]


def figures(**more):
    """A day's, a range's or a Harness's figures before the first task is added (``add``)."""
    return {"tasks": 0, "tokens": 0, "input": 0, "cache": 0, "output": 0, "untracked": 0, **more}


def add(row, counts, topic=None):
    """One task into ``row`` (``figures``): its token ``counts`` (``job_tokens``; None: untracked) and its topic, when the
    row counts topics."""
    row["tasks"] += 1
    if topic and "topics" in row:
        row["topics"].add(topic)
    if counts is None:
        row["untracked"] += 1
        return
    row["tokens"] += total_tokens(counts)
    row["input"] += counts["input_tokens"]
    row["cache"] += counts["cache_read_tokens"]
    row["output"] += counts["output_tokens"]


def history(state_dir, now, titles=None, log=None, detail=False):
    """The web page's 用量: the card's tasks (``counted``) by local day, the HISTORY_DAYS that end with ``now``'s (``days``,
    oldest first, a day without tasks too), and each of SPANS, its last days, summed with its topics and its Harnesses
    as the card orders them (``spans``). ``first``: the date of the oldest job record when it is one of the days (none was
    there to count before it), else None. ``titles`` as for ``summarize``. Read where the records are cached: ``take``
    accepts none, so none is copied (core/store.py query), as this runs at each full look of the page's push.
    ``detail`` (the page's 用量明细, data contract v51): each day also says its tasks by topic (``t``: [topic, tasks, tokens])
    and by Harness and model (``m``: [model, tasks, tokens, input, cache]), the indexes into ``topics``, ``models`` and
    ``projects`` (``detail_of``), so the page sums any of the days, one alone or a range it picks, its topics counted once."""
    labels, starts = zip(*local_days(now, HISTORY_DAYS))
    start = starts[0]
    days = [figures(date=label, topics=set()) for label in labels]
    spans = [figures(days=n, since=labels[-n], topics=set(), harnesses={}) for n in SPANS]
    oldest = {"at": None, "before": False}
    by_topic = [collections.defaultdict(lambda: [0, 0]) for _ in labels] if detail else None
    by_model = [collections.defaultdict(lambda: [0, 0, 0, 0]) for _ in labels] if detail else None
    chats = {}

    def recent(fields):  # A record last changed before the first day was created before it too.
        if (at := epoch_seconds(fields.get("updated_at"))) is not None and at < start:
            oldest["before"] = True
            return False
        return True

    def take(record):
        at = created_at(record)
        if at is None:
            return False
        oldest["at"] = at if oldest["at"] is None else min(oldest["at"], at)
        oldest["before"] = oldest["before"] or at < start
        if not counted(record, start, now, titles):
            return False
        day = bisect.bisect_right(starts, at) - 1
        counts, topic = job_tokens(record), record.get("topic_id") if isinstance(record.get("topic_id"), str) else None
        add(days[day], counts, topic)
        for span in spans:
            if day >= HISTORY_DAYS - span["days"]:
                add(span, counts, topic)
                add(span["harnesses"].setdefault(harness_of(record), figures()), counts)
        if detail:
            tokens = total_tokens(counts) if counts else 0
            row = by_topic[day][topic or ""]
            row[0], row[1] = row[0] + 1, row[1] + tokens
            chats.setdefault(topic or "", str(record.get("chat_id") or ""))
            row = by_model[day][(harness_of(record), model_name(record.get("model")))]
            row[0], row[1] = row[0] + 1, row[1] + tokens
            if counts:
                row[2], row[3] = row[2] + counts["input_tokens"], row[3] + counts["cache_read_tokens"]
        return False

    directory_store(jobs_dir(Path(state_dir))).query(take, log=log, narrow=recent)
    for row in days + spans:
        row["topics"] = len(row["topics"])
    for span in spans:
        span["harnesses"] = sorted(({"title": (titles or {}).get(name, name), **row} for name, row in span["harnesses"].items()),
                                   key=lambda row: (-row["tasks"], -row["tokens"], row["title"]))
    first = None if oldest["before"] or oldest["at"] is None else time.strftime("%Y-%m-%d", time.localtime(oldest["at"]))
    found = {"days": days, "spans": spans, "first": first}
    if detail:
        found.update(detail_of(Path(state_dir), days, by_topic, by_model, chats, titles or {}))
    return found


DETAIL_TITLE_CHARS = 40  # Of a topic's title in 用量明细: the page cuts it to its row, this keeps the push small.
_topic_rows = {}  # (state, topic) -> (topic.json's stamp, row): read again only once the file changed.


def topic_row(state_dir, topic_id, chat_id) -> dict:
    """A topic as 用量明细 names it: ``key`` (its id, the page's topic link), ``label`` (T1010; "" without a number), ``title`` (as
    every card names it, cut to DETAIL_TITLE_CHARS), ``kind`` (topic, butler, lead or proxy: any other topic, the butler's, a project's lead, a 代答 topic) and
    ``project`` (the id of the project it is in or leads, else ""). "" for a task without a topic: 未知话题."""
    if not topic_id:
        return {"key": "", "label": "", "title": "", "kind": "topic", "project": ""}
    path = topics.topic_file(state_dir, topic_id)
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = None
    kept = _topic_rows.get((str(state_dir), topic_id))
    if kept is not None and stamp is not None and kept[0] == stamp:
        return kept[1]
    found = projects.topic_project(state_dir, topic_id)
    project = found.id if found else ""
    data = read_object(path) if stamp is not None else {}
    label, title = topics.label_title(state_dir, topic_id)
    if found and found.role == "lead":
        kind, label, title = "lead", "", "负责人"
    elif butler.is_butler_topic(topic_id, chat_id):
        kind, label, title, project = "butler", "", "管家", ""
    else:
        kind = "proxy" if data.get("proxy") else "topic"
    title = re.sub(r"[*`]", "", title).strip()
    row = {"key": topic_id, "label": label if label.startswith("T") else "",
           "title": title if len(title) <= DETAIL_TITLE_CHARS else title[:DETAIL_TITLE_CHARS - 1] + "…", "kind": kind, "project": project}
    if stamp is not None:
        _topic_rows[(str(state_dir), topic_id)] = (stamp, row)
    return row


def detail_of(state_dir, days, by_topic, by_model, chats, titles) -> dict:
    """``history``'s 用量明细 from each day's counts by topic and by (Harness, model name) (core/model_names.py ``model_name``: the
    route and the budget left out, "" for the Harness's own default): ``topics`` (``topic_row``), ``models`` ({harness, harness_title,
    name}) and ``projects`` ({id, title}: the projects the topics are in) each ordered by its tokens over the days, most first; each
    day's ``t`` and ``m`` rows by tokens, most first."""
    def order(per_day):
        tokens, tasks = collections.Counter(), collections.Counter()
        for rows in per_day:
            for key, row in rows.items():
                tasks[key] += row[0]
                tokens[key] += row[1]
        return sorted(tasks, key=lambda key: (-tokens[key], -tasks[key], str(key)))

    topic_ids, model_keys = order(by_topic), order(by_model)
    rows = [topic_row(state_dir, topic, chats.get(topic, "")) for topic in topic_ids]
    project_ids = list(dict.fromkeys(row["project"] for row in rows if row["project"]))
    at_topic = {topic: i for i, topic in enumerate(topic_ids)}
    at_model = {key: i for i, key in enumerate(model_keys)}
    for day, topics_of, models_of in zip(days, by_topic, by_model):
        day["t"] = sorted(([at_topic[topic], *row] for topic, row in topics_of.items()), key=lambda row: (-row[2], row[0]))
        day["m"] = sorted(([at_model[key], *row] for key, row in models_of.items()), key=lambda row: (-row[2], row[0]))
    return {"topics": rows,
            "models": [{"harness": harness, "harness_title": titles.get(harness, harness), "name": name} for harness, name in model_keys],
            "projects": [{"id": pid, "title": " ".join(str(projects.read_record(state_dir, pid).get("name") or "").split())}
                         for pid in project_ids]}
