"""用量战报的数：从任务记录（jobs/ 和按月归档）和问题记录算出一期的脱敏数，一次读完（``scan``）各期共用。

v2 只有日报和近 7 天周报两期（``figures``、``report_day``，文末一节），只出大白话的数；下面说的六期快照（``snapshot``）
是 v1 的，只留给网页战报工坊读，网页换到 v2 后连同 core/report_style.py 一起删。

脱敏在源头：每条任务记录进来先投影成 ``Run``，只留时间、状态、步数、token 计数、引擎和模型这几样，话题、标题、原话、
回复、路径和账号一律不读出来；引擎只认 Claude Code、Codex、Antigravity 三家，其余并成“其他引擎”；模型名去掉日期尾巴
后只放行公开型号的写法（Opus、GPT-6 Astra、Gemini 4 Neon 这类，``MODEL_NAMES``），认不出的并进“其他模型”。快照里因此
只有数、日期和这几个受控名字，网页和海报拿到什么都不会多看见一个字。

一期是本地时间的一段：今天、昨天、本周（周一零点起）、上周、近 7 天、近 30 天（``PERIODS``，``bounds``）。口径：

- 工时：一轮从开始跑（core/metrics.py ``run_start``）到执行结束（``execution_finished``），还在跑的算到现在，截在本期
  里的那一段；几轮同时跑各算各的，所以一天能有几十小时。8 小时折 1 个工作日。
- 钟表时长、并行倍率、峰值：按所有起止点扫一遍（扫描线），至少一轮在跑的总时长是钟表时长，工时除以它是并行倍率，
  同一刻在跑的最多轮数是峰值（同一时刻先结束后开始）。至少两轮同时在跑的时长另记。
- 逐日、24 小时、96 格：工时按本地时钟切到每天、每小时、每 15 分钟；多日的 24 小时和 96 格把各天同一钟点加起来。
- 凌晨：0 点到 7 点的工时和占比；这段时间里用户自己发起的轮次另数（``night_owner_turns``，问题卡回答也算），
  一轮都没有才说“没人盯”。
- 轮次：本期新开、后端跑过的轮（weekly_usage ``counted``），做完、停住了、主动停（不进跑通率的分母）按
  weekly_usage ``ended`` 分；跑通率 = 做完 ÷（做完 + 停住了）。工具步数加 ``tool_step_count``。
- 省心放手比：本期新开轮数 ÷ 发给用户的问题卡数（weekly_usage ``asked_times``，同一口径）。
- Token：主任务加各层子任务（weekly_usage ``job_tokens``），合计是输入（含缓存）加输出，缓存命中率是命中 ÷ 输入，
  均速是主任务计时的输出 ÷ 生成秒数。没报计数的轮单数 ``untracked``，不当成零。
- 连续活跃天数：到本期最后一天为止，往前每天都有任务记录的天数（今天还没有就从昨天数起）；jobs/ 里的看建立日期，
  更早的看归档清单上的最后改动日期。

只用标准库和 covey 的读记录接口；排名、分数、百分位一概不算。"""
from __future__ import annotations

import bisect
import collections
import dataclasses
import re
import time
from pathlib import Path

from covey.app.panels.weekly_usage import asked_times, counted, created_at, ended, harness_of, job_tokens
from covey.cards.weekly_usage import total_tokens
from covey.core import job_archive, metrics, report_style, turn_source
from covey.core.jobs import jobs_dir
from covey.core.model_names import model_name
from covey.core.state import epoch_seconds
from covey.core.statuses import NOT_ENDED
from covey.core.store import directory_store

# compat: web UsageReportStudio (v1 six periods) until the v2 studio lands
PERIODS = ("today", "yesterday", "week", "last_week", "7d", "30d")
NIGHT_END = 7  # 凌晨按 0–7 点算。
QUARTERS = 96
MODEL_FLOOR = 0.002  # 占比不到 0.2% 的模型并进“其他模型”。
MODELS_MOST = 6
OTHER_MODEL, OTHER_ENGINE = "其他模型", "其他引擎"
ENGINES = (("claude", "Claude Code"), ("codex", "Codex"), ("agy", "Antigravity"))
MODEL_NAMES = re.compile(r"(?:Opus|Sonnet|Haiku|Fable)(?: \d+(?:\.\d+)?)?"
                         r"|GPT-\d+(?:\.\d+)?(?: [A-Z][a-z]+)?"
                         r"|Gemini \d+(?:\.\d+)?(?: [A-Z][a-z]+)?"
                         r"|DeepSeek V\d+(?:\.\d+)?(?: [A-Z][a-z]+)?")
# 模型 id 末尾的发布日期（claude-sonnet-4-5-20250929、gpt-5-codex-2025-09-15，可再跟 [1m] 这类窗口标记）：先去掉再起名，
# 同一型号不同日期的并成一个。
DATE_TAIL = re.compile(r"[-_@](?:\d{8}|\d{4}-\d{2}-\d{2})(?=\[[^\]]*\]$|$)")


@dataclasses.dataclass(frozen=True)
class Run:
    """一条任务记录里战报用得着的全部：别的字段从这里起就不存在了。"""
    created: float | None  # 建立时刻
    start: float | None  # 开始跑的时刻（没跑过是 None）
    end: float | None  # 执行结束的时刻；还在跑是 None
    counted: bool  # 后端跑过（未开工的启动卡、并进别轮的补充不算）
    ended: str  # weekly_usage ``ended``：done、stopped、cancelled、running……
    owner: bool  # 这一轮的话是用户自己说的
    steps: int
    tokens: tuple | None  # (输入含缓存, 缓存命中, 输出)；没报计数是 None
    rate: tuple | None  # (主任务计时的输出, 生成秒数)
    engine: str
    model: str


@dataclasses.dataclass(frozen=True)
class Scan:
    """一次读出来的东西：各轮、问题卡的时刻、有任务记录的日期。"""
    runs: tuple
    asked: tuple
    days: frozenset


def engine_of(harness) -> str:
    for prefix, name in ENGINES:
        if harness == prefix or harness.startswith(prefix + "-"):
            return name
    return OTHER_ENGINE


def model_of(raw) -> str:
    """记录里的模型 id 在战报上的名字：公开型号的写法（去掉日期尾巴），认不出的是 OTHER_MODEL。"""
    name = model_name(DATE_TAIL.sub("", str(raw or "").strip()))
    return name if MODEL_NAMES.fullmatch(name) else OTHER_MODEL


def run_of(record) -> Run:
    """把一条任务记录投影成 ``Run``：白名单之外的字段不往下传。"""
    timings = metrics.timings_of(record)
    start = metrics.run_start(timings)
    end = timings.get("execution_finished")
    end = float(end) if metrics.finite(end) else None
    if end is None and start is not None and record.get("status") not in NOT_ENDED:
        elapsed = record.get("elapsed_seconds")
        # 结束了却没记执行结束的老记录：有用时就按用时补上，没有就当没跑过（不进工时，也不当成还在跑）。
        end, start = (start + float(elapsed), start) if metrics.finite(elapsed) and elapsed >= 0 else (None, None)
    counts = job_tokens(record)
    measured, seconds = record.get("measured_output_tokens"), record.get("generation_seconds")
    steps = record.get("tool_step_count")
    return Run(created=created_at(record), start=start, end=end if start is not None else None,
               counted=counted(record, float("-inf"), float("inf")), ended=ended(record),
               owner=turn_source.behavior(record).owner_words,
               steps=steps if type(steps) is int and steps >= 0 else 0,
               tokens=(counts["input_tokens"], counts["cache_read_tokens"], counts["output_tokens"]) if counts else None,
               rate=(float(measured), float(seconds)) if metrics.finite(measured) and metrics.finite(seconds)
               and measured >= 0 and seconds > 0 else None,
               engine=engine_of(harness_of(record)), model=model_of(record.get("model")))


def local(at, day=0, hour=0, minute=0) -> float:
    """``at`` 那天本地 ``hour``:``minute`` 再加 ``day`` 天的时刻（mktime 自己处理月底和夏令时）。"""
    t = time.localtime(at)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday + day, hour, minute, 0, 0, 0, -1))


def bounds(period, now) -> tuple:
    """``period`` 的起止（epoch 秒，左闭右开）和它是不是截到现在（``partial``）。"""
    today = local(now)
    monday = local(now, -time.localtime(now).tm_wday)
    return {"today": (today, now, True), "yesterday": (local(now, -1), today, False),
            "week": (monday, now, True), "last_week": (local(monday, -7), monday, False),
            "7d": (local(now, -6), now, True), "30d": (local(now, -29), now, True)}[period]


def scan(state_dir, now, log=None) -> Scan:
    """读一遍：近 30 天和上周能碰到的任务记录（jobs/ 里最后改动在最早那期开始之后的，加上归档里同样的），本期能用的
    问题卡时刻，和所有有任务记录的日期（连续天数用）。"""
    state = Path(state_dir)
    since = min(bounds(period, now)[0] for period in PERIODS)
    days, runs = set(), []

    def recent(fields):  # 只看索引里的最后改动：更早的记录不读，但它那天算有任务。
        at = epoch_seconds(fields.get("updated_at"))
        if at is not None:
            days.add(time.strftime("%Y-%m-%d", time.localtime(at)))
        return at is None or at >= since

    def take(record):
        runs.append(run_of(record))
        return False

    directory_store(jobs_dir(state)).query(take, log=log, narrow=recent, readonly=True)
    runs.extend(run_of(record) for record in job_archive.changed_since(state, since))
    days |= job_archive.change_days(state)
    days |= {time.strftime("%Y-%m-%d", time.localtime(run.created)) for run in runs if run.counted and run.created}
    return Scan(runs=tuple(runs), asked=tuple(asked_times(state, since, now)), days=frozenset(days))


def quarter_starts(start, end) -> list:
    """``start``（某天零点）到 ``end`` 之间每 15 分钟的起点，按本地时钟。"""
    found, day = [], 0
    while (midnight := local(start, day)) < end:
        found.extend(local(midnight, 0, q // 4, q % 4 * 15) for q in range(QUARTERS))
        day += 1
    return [at for at in found if at < end]


def sweep(spans, start, end, day_starts) -> dict:
    """扫描线：钟表时长、至少两轮同时在跑的时长、峰值和它第一次出现的时刻、每天的峰值。"""
    events = collections.Counter()
    for s, e in spans:
        events[s] += 1
        events[e] -= 1
    busy = parallel = 0.0
    peak, peak_at, now_running = 0, None, 0
    day_peaks = [0] * len(day_starts)
    times = sorted(events)
    for at, after in zip(times, times[1:] + [end]):
        now_running += events[at]
        if after <= at or now_running <= 0:
            continue
        busy += after - at
        parallel += after - at if now_running >= 2 else 0
        if now_running > peak:
            peak, peak_at = now_running, at
        first = max(0, bisect.bisect_right(day_starts, at) - 1)
        last = bisect.bisect_left(day_starts, after)
        for day in range(first, min(last, len(day_starts))):
            day_peaks[day] = max(day_peaks[day], now_running)
    return {"busy": busy, "parallel": parallel, "peak": peak, "peak_at": peak_at, "day_peaks": day_peaks}


def shares(rows, floor=0.0, most=None, other="") -> list:
    """{名字: token} 排成 [{name, share}]，多的在前；占比不到 ``floor`` 的和排在 ``most`` 名以后的并进 ``other``。"""
    total = sum(rows.values())
    if not total:
        return []
    kept, rest = [], 0
    for name, tokens in sorted(rows.items(), key=lambda item: (-item[1], item[0])):
        if name == other or tokens / total < floor or (most is not None and len(kept) >= most):
            rest += tokens
        else:
            kept.append({"name": name, "share": round(tokens / total, 4)})
    return kept + ([{"name": other, "share": round(rest / total, 4)}] if rest else [])


def streak(days, last, now) -> tuple:
    """到 ``last``（本地日期）为止往前连续有任务记录的天数和第一天；``last`` 是今天而今天还没有，从昨天数起。"""
    at = time.mktime(time.strptime(last, "%Y-%m-%d")) + 43200
    if last == time.strftime("%Y-%m-%d", time.localtime(now)) and last not in days:
        at -= 86400
    count, first = 0, None
    while (day := time.strftime("%Y-%m-%d", time.localtime(at))) in days:
        count, first, at = count + 1, day, at - 86400
    return count, first


def snapshot(period, now, found) -> dict:
    """一期的脱敏快照（数据契约见 docs/web.md 的 ``usage_report``）：``found`` 是 ``scan`` 读出来的。"""
    start, end, partial = bounds(period, now)
    quarters = quarter_starts(start, end)
    day_starts = quarters[::QUARTERS]
    dates = [time.strftime("%Y-%m-%d", time.localtime(at)) for at in day_starts]
    buckets = [0.0] * len(quarters)
    spans = []
    for run in found.runs:
        if run.start is None:
            continue
        s, e = max(run.start, start), min(run.end if run.end is not None else now, end)
        if e <= s:
            continue
        spans.append((s, e))
        q = max(0, bisect.bisect_right(quarters, s) - 1)
        while q < len(quarters) and quarters[q] < e:
            top = quarters[q + 1] if q + 1 < len(quarters) else end
            buckets[q] += (min(e, top) - max(s, quarters[q])) / 3600
            q += 1
    lines = sweep(spans, start, end, day_starts)
    tasks = [run for run in found.runs if run.counted and run.created is not None and start <= run.created < end]
    outcome = collections.Counter(run.ended for run in tasks)
    created_by_day = collections.Counter(bisect.bisect_right(day_starts, run.created) - 1 for run in tasks)
    done_by_day = collections.Counter(bisect.bisect_right(day_starts, run.created) - 1 for run in tasks if run.ended == "done")
    days = []
    for n, date in enumerate(dates):
        mine = buckets[n * QUARTERS:(n + 1) * QUARTERS]
        days.append({"date": date, "hours": round(sum(mine), 3), "tasks": created_by_day[n], "done": done_by_day[n],
                     "peak": lines["day_peaks"][n], "night": round(sum(mine[:NIGHT_END * 4]), 3),
                     "weekend": time.localtime(day_starts[n] + 43200).tm_wday >= 5})
    quarter = [round(sum(buckets[q::QUARTERS]), 3) for q in range(QUARTERS)]
    hourly = [round(sum(quarter[h * 4:h * 4 + 4]), 3) for h in range(24)]
    hours = sum(buckets)
    night_owner = sum(1 for run in found.runs if run.owner and run.created is not None and start <= run.created < end
                      and time.localtime(run.created).tm_hour < NIGHT_END)
    tracked = [run.tokens for run in tasks if run.tokens is not None]
    inputs, cache, output = (sum(part) for part in zip(*tracked)) if tracked else (0, 0, 0)
    rated = [run.rate for run in tasks if run.rate is not None]
    engines, models = collections.Counter(), collections.Counter()
    for run in tasks:
        if run.tokens is not None:
            amount = total_tokens({"input_tokens": run.tokens[0], "output_tokens": run.tokens[2]})
            engines[run.engine] += amount
            models[run.model] += amount
    asked = sum(1 for at in found.asked if start <= at < end)
    settled = outcome["done"] + outcome["stopped"]
    run_days, first = streak(found.days, dates[-1], now)
    peak_at = lines["peak_at"]
    snap = {
        "v": 1, "period": period, "since": dates[0], "until": dates[-1], "partial": partial,
        "cutoff": time.strftime("%H:%M", time.localtime(end)) if partial else "24:00",
        "generated_at": round(now), "tz": "UTC" + time.strftime("%z", time.localtime(now))[:3].replace("+0", "+").replace("-0", "-"),
        "days": days, "hourly": hourly, "quarter": quarter,
        "hours": round(hours, 3), "busy_hours": round(lines["busy"] / 3600, 3), "parallel_hours": round(lines["parallel"] / 3600, 3),
        "peak": lines["peak"],
        "peak_at": None if peak_at is None else time.strftime("%H:%M" if len(days) == 1 else "%m-%d %H:%M", time.localtime(peak_at)),
        "night_hours": round(sum(quarter[:NIGHT_END * 4]), 3), "night_days": sum(1 for day in days if day["night"] > 0),
        "night_owner_turns": night_owner,
        "tasks": {"created": len(tasks), "done": outcome["done"], "stopped": outcome["stopped"],
                  "cancelled": outcome["cancelled"], "open": len(tasks) - settled - outcome["cancelled"],
                  "settled": settled, "success": round(outcome["done"] / settled, 4) if settled else None},
        "tool_steps": sum(run.steps for run in tasks),
        "questions": asked, "autonomy": round(len(tasks) / asked, 2) if asked else None,
        "tokens": {"total": inputs + output, "input": inputs, "cache": cache, "output": output,
                   "cache_ratio": round(cache / inputs, 4) if inputs else None,
                   "speed": round(sum(r[0] for r in rated) / sum(r[1] for r in rated), 1) if rated else None,
                   "untracked": len(tasks) - len(tracked)},
        "engines": shares(engines, other=OTHER_ENGINE),
        "models": shares(models, MODEL_FLOOR, MODELS_MOST, OTHER_MODEL),
        "active_days": sum(1 for day in days if day["hours"] > 0), "active_hours": sum(1 for h in hourly if h > 0),
        "streak": run_days, "streak_from": first,
    }
    snap["facts"], snap["words"] = report_style.facts_words(snap)
    return snap


# v2：日报和近 7 天周报 -----------------------------------------------------------------------------------------------

V2_PERIODS = ("daily", "weekly_7d")
WEEK_DAYS = 7
MIN_DAY_HOURS = 1.0  # 日报：一天至少这么多工时才算能看的一期；今天实时不到这个数先看最近一天的收版。
LOOKBACK_DAYS = 7  # 找最近一天收版最多往回看几天。
# 极端值降级：凌晨不到 2 小时不提夜班，峰值不到 2 不提并行，连跑不到 2 天不提连跑。
NIGHT_FLOOR, PEAK_FLOOR, STREAK_FLOOR = 2.0, 2, 2
WEEKDAYS = "一二三四五六日"


def clipped(run, start, end, now) -> tuple | None:
    """一轮在 [start, end) 里跑的那一段；没跑过或不在这段里是 None。"""
    if run.start is None:
        return None
    s, e = max(run.start, start), min(run.end if run.end is not None else now, end)
    return (s, e) if e > s else None


def hours_in(found, start, end, now) -> float:
    return sum(e - s for s, e in filter(None, (clipped(run, start, end, now) for run in found.runs))) / 3600


def report_day(now, found, live) -> tuple:
    """日报看哪一天：(那天零点, 是不是今天实时, 退回的说明)。``live`` 看今天，今天不到 MIN_DAY_HOURS 就退回收版并说明；
    收版是往回 LOOKBACK_DAYS 天里最近一个工时够数的完整天（周一早上看到的是上周五，不是没活的周日），都不够就是昨天。"""
    today = local(now)
    if live and hours_in(found, today, now, now) >= MIN_DAY_HOURS:
        return today, True, ""
    day = local(now, -1)
    for back in range(1, LOOKBACK_DAYS + 1):
        if hours_in(found, local(now, -back), local(now, 1 - back), now) >= MIN_DAY_HOURS:
            day = local(now, -back)
            break
    return day, False, ("今天还不到 1 小时，先看最近一天的收版" if live else "")


def figures(period, now, found, day=None) -> dict:
    """v2 一期的数（数据契约见 assets/usage_report/v2/README.md）。``period`` 是 daily 时 ``day`` 是那天零点
    （``report_day``）；weekly_7d 是到现在为止的近 7 天，刚用不满 7 天的从第一天有任务记录的那天起，少几天就是几天。

    ``metrics`` 只有大白话的数：累计干活小时和折合工作日（8 小时一天）、峰值同时开动数和时刻、0–7 点睡后加班、完成轮次和
    一次跑通率（做完 ÷（做完 + 停住了），主动停的不算）、每 N 轮问 1 次、主力工具占比（按工时）、连跑天数、最猛的一天。
    ``hidden`` 是降级藏起来不提的几项，``series`` 是画图用的 24 小时、逐日和逐日逐时的工时。"""
    if period == "daily":
        start, end = day, min(local(day, 1), now)
    else:
        start, end = local(now, -(WEEK_DAYS - 1)), now
        first = min(found.days, default="")
        if first:
            start = min(max(start, local(time.mktime(time.strptime(first, "%Y-%m-%d")) + 43200)), local(now))
    midnights = [start]
    while (midnight := local(start, len(midnights))) < end:
        midnights.append(midnight)
    starts = [local(midnight, 0, hour) for midnight in midnights for hour in range(24)]
    buckets = [0.0] * len(starts)
    spans, tools = [], collections.Counter()
    for run in found.runs:
        span = clipped(run, start, end, now)
        if span is None:
            continue
        spans.append(span)
        s, e = span
        tools[run.engine] += (e - s) / 3600
        q = max(0, bisect.bisect_right(starts, s) - 1)
        while q < len(starts) and starts[q] < e:
            top = starts[q + 1] if q + 1 < len(starts) else local(midnights[-1], 1)
            buckets[q] += max(0.0, min(e, top) - max(s, starts[q])) / 3600
            q += 1
    lines = sweep(spans, start, end, midnights)
    tasks = [run for run in found.runs if run.counted and run.created is not None and start <= run.created < end]
    outcome = collections.Counter(run.ended for run in tasks)
    done_by_day = collections.Counter(bisect.bisect_right(midnights, run.created) - 1 for run in tasks if run.ended == "done")
    matrix = [[round(h, 3) for h in buckets[n * 24:(n + 1) * 24]] for n in range(len(midnights))]
    days = []
    for n, midnight in enumerate(midnights):
        noon = time.localtime(midnight + 43200)
        days.append({"date": time.strftime("%Y-%m-%d", noon), "weekday": "周" + WEEKDAYS[noon.tm_wday],
                     "hours": round(sum(matrix[n]), 3), "done": done_by_day[n], "night": round(sum(matrix[n][:NIGHT_END]), 3),
                     "peak": lines["day_peaks"][n], "weekend": noon.tm_wday >= 5})
    hourly = [round(sum(row[hour] for row in matrix), 3) for hour in range(24)]
    hours, night = sum(buckets), sum(sum(row[:NIGHT_END]) for row in matrix)
    questions = sum(1 for at in found.asked if start <= at < end)
    settled = outcome["done"] + outcome["stopped"]
    run_days, _ = streak(found.days, days[-1]["date"], now)
    best = max(days, key=lambda each: each["hours"])
    used = shares(tools)  # 按工时大小排，“其他引擎”不压到最后：它最多时主力工具就不提，不把小份额的写成主力。
    peak_at = lines["peak_at"]
    metrics = {
        "hours": round(hours, 1), "workdays": round(hours / 8, 1),
        "peak": lines["peak"],
        "peak_at": None if peak_at is None else
        time.strftime("%H:%M", time.localtime(peak_at)) if period == "daily" else
        days[max(0, bisect.bisect_right(midnights, peak_at) - 1)]["weekday"] + time.strftime(" %H:%M", time.localtime(peak_at)),
        "night_hours": round(night, 1), "night_days": sum(1 for each in days if each["night"] > 0),
        "weekend_hours": round(sum(each["hours"] for each in days if each["weekend"]), 1),
        "created": len(tasks), "done": outcome["done"], "stopped": outcome["stopped"], "settled": settled,
        "pass_rate": round(outcome["done"] / settled, 4) if settled else None,
        "questions": questions, "ask_every": round(len(tasks) / questions, 1) if questions else None,
        "tools": used, "top_tool": used[0] if used and used[0]["name"] != OTHER_ENGINE else None,
        "streak": run_days, "days": len(days), "active_days": sum(1 for each in days if each["hours"] > 0),
        "best_day": {"date": best["date"], "weekday": best["weekday"], "hours": round(best["hours"], 1)},
        "hot_hour": max(range(24), key=lambda hour: hourly[hour]) if hours else None,
    }
    hidden = [key for key, off in (("night_hours", night < NIGHT_FLOOR), ("peak", lines["peak"] < PEAK_FLOOR),
                                   ("ask_every", not questions), ("pass_rate", not settled),
                                   ("streak", run_days < STREAK_FLOOR), ("top_tool", metrics["top_tool"] is None)) if off]
    partial = end >= now
    return {"since": days[0]["date"], "until": days[-1]["date"], "partial": partial,
            "cutoff": time.strftime("%H:%M", time.localtime(end)) if partial else "24:00",
            "metrics": metrics, "hidden": hidden, "no_interrupt": not questions and bool(tasks),
            "series": {"hourly": hourly, "days": days, "matrix": matrix}}
