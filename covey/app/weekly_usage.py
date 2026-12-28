"""本周用量: the bot menu's item (app/bot_menu.py) answered with a card of the last WINDOW_DAYS days' tasks.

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

本周找你 (``reached``, the card's line and the evening digest's, app/digest.py): how often the week's work reached the owner,
counted only, with no goal: 问题, the question cards that went out to him in the window (questions/ records with their card's
message, any chat; one a project's lead answered in his place while it was held never reached him, core/triage.py), and
停住, the window's tasks that ended 停住了 (core/look.py ``stopped``: failed, interrupted; not the ones he stopped himself).

The web page's 用量 (``history``, docs/web.md key ``usage``): the same tasks by local day, the HISTORY_DAYS that end today, and
the page's ranges (SPANS, plus ``today``) summed with per-model / per-provider / per-Harness attribution and estimated USD cost.
"""
from __future__ import annotations

import bisect
import collections
import time
from pathlib import Path

from covey.app.menu_panel import MenuPanel
from covey.cards.weekly_usage import folded_card, total_tokens, usage_card, usage_text
from covey.core import background_usage, look, model_pricing, triage
from covey.core.jobs import jobs_dir, never_started, select_job_records
from covey.core.state import epoch_seconds
from covey.core.statuses import ENDED, NOT_ENDED
from covey.core.store import directory_store
from covey.core.usage import number, rate

WINDOW_DAYS = 7
HISTORY_DAYS = 90  # The web page's 用量 looks back this many local days, today the last (``history``).
SPANS = (7, 30, HISTORY_DAYS)  # Its ranges, each summed here: a range's topics are not the sum of its days'.
TOKEN_FIELDS = ("input_tokens", "cache_read_tokens", "output_tokens")
FULL_TOKEN_FIELDS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")
KIND = "weekly-usage"
FOLDER = "weekly-usage-cards"  # The cards' records (app/menu_panel.py).


def created_at(record):
    """When the job was created, in epoch seconds; None when its record does not say."""
    return epoch_seconds(record.get("created_at"))


def _job_parts(record):
    report = record.get("subtask_usage") if isinstance(record.get("subtask_usage"), dict) else {}
    levels = report.get("levels") if report.get("count") and isinstance(report.get("levels"), list) else []
    parts = [record, *(level for level in levels if isinstance(level, dict))]
    if not any(type(part.get("output_tokens")) is int for part in parts):
        return None
    return parts


def job_tokens(record):
    """The job's TOKEN_FIELDS with its subtasks' (subtask_usage per level, added as 任务详情 adds them), a lenient
    sum: a count that is not a non-negative int adds nothing. None when no part has an output count (stopped
    before the first response, a record from before counts)."""
    parts = _job_parts(record)
    if parts is None:
        return None
    return {key: sum(value for part in parts if type(value := part.get(key)) is int and value >= 0)
            for key in TOKEN_FIELDS}


def job_full_tokens(record):
    """Like ``job_tokens``, including ``cache_write_tokens`` for accurate input bucket split and pricing."""
    parts = _job_parts(record)
    if parts is None:
        return None
    return {key: sum(value for part in parts if type(value := part.get(key)) is int and value >= 0)
            for key in FULL_TOKEN_FIELDS}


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
    def when(record):
        at = record.get("created_at")
        return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else epoch_seconds(at)

    def fresh(fields):  # A record changed before the window was asked before it too (its time unread: read whole).
        at = epoch_seconds(fields.get("updated_at"))
        return at is None or at >= since

    found = directory_store(Path(state_dir) / "questions").query(
        lambda record: (at := when(record)) is not None and since <= at <= now and bool(record.get("question_message_id"))
        and triage.state(record) not in {triage.ANSWERED, triage.BOUNCED}, narrow=fresh)
    return len(found)


def _updated_since(since: float):
    def narrow(fields):
        at = epoch_seconds(fields.get("updated_at"))
        return at is None or at >= since
    return narrow


def reached(state_dir, now, titles=None, log=None) -> dict:
    """本周找你 now, for the evening digest: {questions, stopped} over the WINDOW_DAYS before ``now``, as the card counts them
    (``titles``: only the routed Harnesses' tasks; None: every one's)."""
    since = now - WINDOW_DAYS * 86400
    jstore = directory_store(jobs_dir(Path(state_dir)))
    narrow = _updated_since(since) if jstore.carries("updated_at") else None
    records = select_job_records(state_dir, lambda r: (created_at(r) or 0) >= since,
                                 log=log, narrow=narrow, readonly=True)
    return {"questions": asked(state_dir, since, now),
            "stopped": sum(1 for record in window(records, since, now, titles) if ended(record) == "stopped")}


def _rich_bucket(**meta) -> dict:
    return {
        **meta,
        "tasks": 0,
        "tokens": 0,
        "input": 0,
        "cache": 0,
        "cache_write": 0,
        "output": 0,
        "untracked": 0,
        "cost_usd": 0.0,
        "unpriced": 0,
        "stopped": 0,
        "retried_ok": 0,
        "timed_tasks": 0,
        "measured_tokens": 0,
        "measured_seconds": 0.0,
        "ttft_sum": 0.0,
        "ttft_count": 0,
    }


def _record_perf(record: dict) -> tuple[bool, bool, tuple[int, float] | None, float | None]:
    is_stopped = ended(record) == "stopped"
    is_retried_ok = bool(record.get("auto_retry") or record.get("policy_retry")) and outcome(record.get("status")) in ("done", "continued")
    m_tok, g_sec = record.get("measured_output_tokens"), record.get("generation_seconds")
    speed_pair = (m_tok, float(g_sec)) if rate(m_tok, g_sec) is not None else None
    ttft = record.get("ttft_seconds")
    ttft_val = float(ttft) if number(ttft) and 0 < float(ttft) < 3600 else None
    return is_stopped, is_retried_ok, speed_pair, ttft_val


def _add_rich(bucket: dict, full_counts: dict | None, cost: float | None, perf: tuple, *, count_task: bool = True) -> None:
    is_stopped, is_retried_ok, speed_pair, ttft_val = perf
    if count_task:
        bucket["tasks"] += 1
        if is_stopped:
            bucket["stopped"] += 1
        if is_retried_ok:
            bucket["retried_ok"] += 1
        if speed_pair is not None:
            bucket["timed_tasks"] += 1
            bucket["measured_tokens"] += speed_pair[0]
            bucket["measured_seconds"] += speed_pair[1]
        if ttft_val is not None:
            bucket["ttft_sum"] += ttft_val
            bucket["ttft_count"] += 1
    if full_counts is None:
        if count_task:
            bucket["untracked"] += 1
        return
    bucket["tokens"] += total_tokens(full_counts)
    bucket["input"] += full_counts["input_tokens"]
    bucket["cache"] += full_counts["cache_read_tokens"]
    bucket["cache_write"] += full_counts["cache_write_tokens"]
    bucket["output"] += full_counts["output_tokens"]
    if cost is None:
        if count_task:
            bucket["unpriced"] += 1
    else:
        bucket["cost_usd"] += cost


def input_columns(row):
    """Input includes cache reads. Cache writes count once at full weight. This is not currency."""
    read = min(row["input"], row["cache"])
    miss = row["input"] - read
    return {"uncached_input": miss, "cache_read": read, "equivalent_input": round(miss + read / 10, 1)}


def _finalize_rich(bucket: dict, *, custom_rates: dict | None = None, with_rate: bool = False) -> dict:
    tps = round(bucket["measured_tokens"] / bucket["measured_seconds"], 1) if bucket["measured_seconds"] > 0 else None
    ttft_s = round(bucket["ttft_sum"] / bucket["ttft_count"], 1) if bucket["ttft_count"] > 0 else None
    out = {
        "key": bucket["key"],
        "title": bucket["title"],
        **({"vendor": bucket["vendor"]} if "vendor" in bucket else {}),
        "tasks": bucket["tasks"],
        "tokens": bucket["tokens"],
        "input": bucket["input"],
        "cache": bucket["cache"],
        "cache_write": bucket["cache_write"],
        **input_columns(bucket),
        "output": bucket["output"],
        "untracked": bucket["untracked"],
        "cost_usd": round(bucket["cost_usd"], 4),
        "unpriced": bucket["unpriced"],
        "stopped": bucket["stopped"],
        "retried_ok": bucket["retried_ok"],
        "timed_tasks": bucket["timed_tasks"],
        "tps": tps,
        "ttft_s": ttft_s,
    }
    if with_rate:
        resolved, src = model_pricing.resolve_rate(bucket["key"], custom_rates)
        out["price_source"] = src
        out["rate"] = resolved
    return out


def _sort_rich_rows(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: (-r["cost_usd"], -r["tokens"], -r["tasks"], r["title"]))


def background_rows(state_dir, since, now):
    """Separate ledger. A council synthesis that runs as a job is already in the ordinary totals."""
    buckets = {}
    for event in background_usage.entries(state_dir, since, now):
        caller, backend = event["caller"], event["backend"]
        row = buckets.setdefault((caller, backend), dict(caller=caller, backend=backend, calls=0,
                                 unreported=0, input=0, cache=0, output=0))
        row["calls"] += 1
        inp, read, out = (event.get(k) for k in TOKEN_FIELDS)
        if read is None:  # Gateways commonly omit the cache field for an uncached call.
            read = 0
        if any(type(v) is not int or v < 0 for v in (inp, read, out)) or read > inp:
            row["unreported"] += 1
            continue
        row["input"] += inp
        row["cache"] += read
        row["output"] += out
    return [{**row, **input_columns(row)} for _, row in sorted(buckets.items())]


def _add_accounting(row, record, counts):
    """Keep a like-for-like Claude subset and missing child counts in every per-backend view."""
    subs = record.get("subtask_usage")
    if isinstance(subs, dict) and type(subs.get("unreported")) is int and subs["unreported"] > 0:
        row["unreported_subtasks"] = row.get("unreported_subtasks", 0) + subs["unreported"]
    if counts is not None and record.get("input_accounting") == "claude_split_v2":
        tagged = row.setdefault("claude_split_v2", {"tasks": 0, "input": 0, "cache": 0})
        tagged["tasks"] += 1
        tagged["input"] += counts["input_tokens"]
        tagged["cache"] += counts["cache_read_tokens"]
        tagged.update(input_columns(tagged))


def summarize(records, now, titles, questions=0, state_dir=None):
    """The card's figures from the job records ``records``, for the WINDOW_DAYS before ``now``. ``titles``
    names the routed Harnesses by ID; a job of any other is left out. ``questions``: 本周找你's 问题 (``asked``)."""
    since = now - WINDOW_DAYS * 86400
    tasks = window(records, since, now, titles)
    tokens = dict.fromkeys(TOKEN_FIELDS, 0)
    harnesses = collections.defaultdict(lambda: {"tasks": 0, "tokens": 0, "input": 0, "cache": 0, "untracked": 0})
    models_acc = {}
    providers_acc = {}
    span_acc = _rich_bucket(key="week", title="本周")
    custom_rates = model_pricing.load_custom_rates(state_dir)
    untracked = 0
    daily = {label: {"day": label, "tasks": 0, "tokens": 0} for label in days(since, now)}
    for record in tasks:
        name = harness_of(record)
        h_title = (titles or {}).get(name, name)
        harnesses[name]["tasks"] += 1
        day = daily.setdefault(day_of(created_at(record)), {"day": day_of(created_at(record)), "tasks": 0, "tokens": 0})
        day["tasks"] += 1
        full_counts = job_full_tokens(record)
        _add_accounting(harnesses[name], record, full_counts)
        p_info = model_pricing.provider_identity(name, str(record.get("model") or ""), h_title)
        slices, total_cost = model_pricing.job_model_slices(record, full_counts, name, h_title, custom_rates)
        perf = _record_perf(record)
        _add_rich(span_acc, full_counts, total_cost, perf)
        _add_rich(providers_acc.setdefault(p_info["key"], _rich_bucket(**p_info)), full_counts, total_cost, perf)
        for m_info, s_counts, s_cost, is_primary in slices:
            _add_rich(
                models_acc.setdefault(m_info["key"], _rich_bucket(**m_info)),
                s_counts,
                s_cost,
                perf,
                count_task=True,
            )
        if full_counts is None:
            untracked += 1
            harnesses[name]["untracked"] += 1
            continue
        day["tokens"] += total_tokens(full_counts)
        for key in TOKEN_FIELDS:
            tokens[key] += full_counts[key]
        harnesses[name]["tokens"] += total_tokens(full_counts)
        harnesses[name]["input"] += full_counts["input_tokens"]
        harnesses[name]["cache"] += full_counts["cache_read_tokens"]
    rows = sorted(({"title": titles.get(name, name), **row, **input_columns(row)} for name, row in harnesses.items()),
                  key=lambda row: (-row["tasks"], -row["tokens"], row["title"]))
    finished = collections.Counter(ended(r) for r in tasks)
    model_rows = _sort_rich_rows([_finalize_rich(b, custom_rates=custom_rates, with_rate=True) for b in models_acc.values()])
    provider_rows = _sort_rich_rows([_finalize_rich(b) for b in providers_acc.values()])
    return {"days": WINDOW_DAYS, "since": since, "until": now, "tasks": len(tasks),
            "topics": len({r.get("topic_id") for r in tasks if r.get("topic_id")}),
            "outcomes": collections.Counter(outcome(r.get("status")) for r in tasks),
            "ended": finished, "daily": list(daily.values()),
            "harnesses": rows, "tokens": tokens, "untracked": untracked,
            "background": background_rows(state_dir, since, now),
            "cache_write": span_acc["cache_write"],
            "cost_usd": round(span_acc["cost_usd"], 4),
            "unpriced": span_acc["unpriced"],
            "models": model_rows,
            "providers": provider_rows,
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
        """A second 用量 on its card, the newest in the chat (app/bot_menu.py)."""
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
        # Only the window's records are read; older ones are narrowed out via CARRIED updated_at.
        jstore = directory_store(jobs_dir(ctx.state_dir))
        narrow = _updated_since(since) if jstore.carries("updated_at") else None
        records = select_job_records(ctx.state_dir, lambda r: (created_at(r) or 0) >= since,
                                     log=self.runtime.log, narrow=narrow, readonly=True)
        summary = summarize(records, now, self.titles, asked(ctx.state_dir, since, now), state_dir=ctx.state_dir)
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


def _add_slice_cell(table: dict, key: str, full_counts: dict | None, cost: float | None, *, count_task: bool = True) -> None:
    cell = table.get(key)
    if cell is None:
        cell = table[key] = {"tasks": 0, "tokens": 0, "cost_usd": 0.0}
    if count_task:
        cell["tasks"] += 1
    if full_counts is not None:
        cell["tokens"] += total_tokens(full_counts)
    if cost is not None:
        cell["cost_usd"] += cost


def _round_slice_map(table: dict) -> dict:
    return {
        k: {**v, "cost_usd": round(v["cost_usd"], 4)}
        for k, v in table.items()
    }


def _span_state(n: int, since: str) -> dict:
    return {
        "row": figures(days=n, since=since, topics=set(), harnesses={}),
        "rich": _rich_bucket(key=f"span-{n}", title=f"{n} 天"),
        "models": {},
        "providers": {},
        "provider_models": {},
        "harness_rich": {},
    }


def _finalize_span_state(st: dict, titles: dict | None, custom_rates: dict) -> dict:
    row = st["row"]
    row["topics"] = len(row["topics"])
    row["harnesses"] = sorted(
        ({"title": (titles or {}).get(name, name), **h_row, **input_columns(h_row)} for name, h_row in row["harnesses"].items()),
        key=lambda h_row: (-h_row["tasks"], -h_row["tokens"], h_row["title"]),
    )
    rich_summary = _finalize_rich(st["rich"])
    provider_rows = []
    for p_key, p_bucket in st["providers"].items():
        p_out = _finalize_rich(p_bucket)
        pm_map = st["provider_models"].get(p_key) or {}
        if pm_map:
            p_out["models"] = _sort_rich_rows([_finalize_rich(mb, custom_rates=custom_rates, with_rate=True) for mb in pm_map.values()])
        provider_rows.append(p_out)
    row.update({
        "cache_write": rich_summary["cache_write"],
        "cost_usd": rich_summary["cost_usd"],
        "unpriced": rich_summary["unpriced"],
        "stopped": rich_summary["stopped"],
        "retried_ok": rich_summary["retried_ok"],
        "timed_tasks": rich_summary["timed_tasks"],
        "tps": rich_summary["tps"],
        "ttft_s": rich_summary["ttft_s"],
        "models": _sort_rich_rows([_finalize_rich(b, custom_rates=custom_rates, with_rate=True) for b in st["models"].values()]),
        "providers": _sort_rich_rows(provider_rows),
        "harness_details": _sort_rich_rows([_finalize_rich(b) for b in st["harness_rich"].values()]),
    })
    return row


def _build_pricing_catalog(seen_models: dict, custom_rates: dict) -> list[dict]:
    catalog = []
    all_keys = set(seen_models) | set(custom_rates)
    for key in all_keys:
        meta = seen_models.get(key)
        if meta is None:
            info = model_pricing.model_identity("", key)
            title, vendor, tasks_cnt, tok_cnt, cost_sum = info["title"], info["vendor"], 0, 0, 0.0
        else:
            title, vendor = meta["title"], meta["vendor"]
            tasks_cnt, tok_cnt, cost_sum = meta["tasks"], meta["tokens"], round(meta["cost_usd"], 4)
        resolved, src = model_pricing.resolve_rate(key, custom_rates)
        builtin = model_pricing.builtin_rate(key)
        catalog.append({
            "key": key,
            "title": title,
            "vendor": vendor,
            "tasks": tasks_cnt,
            "tokens": tok_cnt,
            "cost_usd": cost_sum,
            "source": src,
            "rate": resolved,
            "builtin_rate": builtin,
        })
    catalog.sort(key=lambda item: (-item["cost_usd"], -item["tokens"], -item["tasks"], item["title"]))
    return catalog


def history(state_dir, now, titles=None, log=None):
    """The web page's 用量: the card's tasks (``counted``) by local day, the HISTORY_DAYS that end with ``now``'s (``days``,
    oldest first, a day without tasks too), and each of SPANS (plus ``today``), summed with its topics, Harnesses, models,
    providers and estimated USD cost. Read where the records are cached: ``take`` accepts none, so none is copied."""
    labels, starts = zip(*local_days(now, HISTORY_DAYS))
    start = starts[0]
    custom_rates = model_pricing.load_custom_rates(state_dir)
    days_list = [figures(date=label, topics=set()) for label in labels]
    daily_details = [
        {
            "date": label,
            "cache_write": 0,
            "cost_usd": 0.0,
            "unpriced": 0,
            "stopped": 0,
            "retried_ok": 0,
            "by_model": {},
            "by_provider": {},
            "by_provider_model": {},
            "by_harness": {},
        }
        for label in labels
    ]
    today_state = _span_state(1, labels[-1])
    span_states = [_span_state(n, labels[-n]) for n in SPANS]
    all_states = [today_state, *span_states]
    seen_models = {}
    oldest = {"at": None, "before": False}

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
        day_idx = bisect.bisect_right(starts, at) - 1
        full_counts = job_full_tokens(record)
        topic = record.get("topic_id") if isinstance(record.get("topic_id"), str) else None
        h_name = harness_of(record)
        h_title = (titles or {}).get(h_name, h_name)
        p_info = model_pricing.provider_identity(h_name, str(record.get("model") or ""), h_title)
        slices, total_cost = model_pricing.job_model_slices(record, full_counts, h_name, h_title, custom_rates)
        perf = _record_perf(record)

        add(days_list[day_idx], full_counts, topic)
        d_extra = daily_details[day_idx]
        if perf[0]:
            d_extra["stopped"] += 1
        if perf[1]:
            d_extra["retried_ok"] += 1
        if full_counts is not None:
            d_extra["cache_write"] += full_counts["cache_write_tokens"]
            if total_cost is None:
                d_extra["unpriced"] += 1
            else:
                d_extra["cost_usd"] += total_cost
        _add_slice_cell(d_extra["by_provider"], p_info["key"], full_counts, total_cost)
        _add_slice_cell(d_extra["by_harness"], h_title, full_counts, total_cost)
        _add_accounting(d_extra["by_harness"][h_title], record, full_counts)
        pm_daily = d_extra["by_provider_model"].setdefault(p_info["key"], {})
        for m_info, s_counts, s_cost, _is_primary in slices:
            _add_slice_cell(d_extra["by_model"], m_info["key"], s_counts, s_cost)
            _add_slice_cell(pm_daily, m_info["key"], s_counts, s_cost)
            _add_rich(seen_models.setdefault(m_info["key"], _rich_bucket(**m_info)), s_counts, s_cost, perf)

        for st in all_states:
            n_days = st["row"]["days"]
            if day_idx >= HISTORY_DAYS - n_days:
                add(st["row"], full_counts, topic)
                h_row = st["row"]["harnesses"].setdefault(h_name, figures())
                add(h_row, full_counts)
                _add_accounting(h_row, record, full_counts)
                _add_rich(st["rich"], full_counts, total_cost, perf)
                _add_rich(st["providers"].setdefault(p_info["key"], _rich_bucket(**p_info)), full_counts, total_cost, perf)
                pm_span = st["provider_models"].setdefault(p_info["key"], {})
                for m_info, s_counts, s_cost, _is_primary in slices:
                    _add_rich(st["models"].setdefault(m_info["key"], _rich_bucket(**m_info)), s_counts, s_cost, perf)
                    _add_rich(pm_span.setdefault(m_info["key"], _rich_bucket(**m_info)), s_counts, s_cost, perf)
                _add_rich(
                    st["harness_rich"].setdefault(h_name, _rich_bucket(key=h_name, title=h_title)),
                    full_counts,
                    total_cost,
                    perf,
                )
        return False

    directory_store(jobs_dir(Path(state_dir))).query(take, log=log, narrow=recent, readonly=True)
    for d_row in days_list:
        d_row["topics"] = len(d_row["topics"])
    for d_extra in daily_details:
        d_extra["cost_usd"] = round(d_extra["cost_usd"], 4)
        d_extra["by_model"] = _round_slice_map(d_extra["by_model"])
        d_extra["by_provider"] = _round_slice_map(d_extra["by_provider"])
        d_extra["by_provider_model"] = {
            pk: _round_slice_map(pm) for pk, pm in d_extra["by_provider_model"].items()
        }
        d_extra["by_harness"] = _round_slice_map(d_extra["by_harness"])

    today_out = _finalize_span_state(today_state, titles, custom_rates)
    spans_out = [_finalize_span_state(st, titles, custom_rates) for st in span_states]
    first = None if oldest["before"] or oldest["at"] is None else time.strftime("%Y-%m-%d", time.localtime(oldest["at"]))
    return {
        "days": days_list,
        "daily_details": daily_details,
        "today": today_out,
        "spans": spans_out,
        "pricing_catalog": _build_pricing_catalog(seen_models, custom_rates),
        "first": first,
    }
