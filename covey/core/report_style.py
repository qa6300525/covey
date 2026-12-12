"""用量战报的样子：共享色盘与文案库（assets/usage_report 下的 palettes.json、copy.json）怎么读、怎么挑、怎么填。

色盘和文案是 Bridge 出图（app/panels/usage_report.py）和网页工坊共用的唯一一份：网页直接读这两个 JSON，这里只放规则。
每套色盘六个语义色（纸色 paper、辅助底 tint、主墨 ink、次墨 muted、专色 accent、细线 rule），主墨对纸色和辅助底不低于
7:1，次墨和专色不低于 4.5:1，细线不低于 3:1（WCAG 2.1 相对亮度，``contrast``）。每句文案有一个大数字（``metric``）、
题目、副标题和图旁一句，``when`` 里每个条件都成立才能用；徽章同理。条件和占位符只认快照里的 ``facts``、``words``
（``facts_words``），所以一句话出现在图上时，它说的数一定是这一期算出来的。

挑哪套（``pick``）：按日期确定，同一天同一个周期反复打开不变；排开最近 7 期用过的色盘和文案，再避开上一期同组的纸色
和同口吻的句子，池子不够就从最早的一期开始放宽。给了 ``seed``（网页上“换一套”）就按种子重抽，不写进历史。哈希是
32 位 FNV-1a，网页照同样的算法能算出同一套。只用标准库。"""
from __future__ import annotations

import functools
import json
import math
import re
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "assets" / "usage_report"
COLORS = ("paper", "tint", "ink", "muted", "accent", "rule")
# 前景色对纸色和辅助底的最低对比度：正文 AAA，次要文字和专色 AA，细线按非文字元素 3:1。
FLOORS = {"ink": 7.0, "muted": 4.5, "accent": 4.5, "rule": 3.0}
GROUNDS = ("paper", "tint")
RECENT = 7  # 自动版避开最近几期用过的色盘和文案。
OPS = {"==": lambda a, b: a == b, ">=": lambda a, b: a >= b, ">": lambda a, b: a > b,
       "<": lambda a, b: a < b, "<=": lambda a, b: a <= b}
SEED = re.compile(r"[A-Za-z0-9_-]{1,32}")
PLACEHOLDER = re.compile(r"\{(\w+)\}")
CJK = "一-鿿"
PERIOD_WORDS = {"today": "今天", "yesterday": "昨天", "week": "这周", "last_week": "上周", "7d": "近 7 天", "30d": "近 30 天"}


@functools.lru_cache(maxsize=1)
def palettes() -> tuple:
    """共享色盘，按文件里的顺序。"""
    return tuple(json.loads((ASSETS / "palettes.json").read_text(encoding="utf-8")))


@functools.lru_cache(maxsize=1)
def copy_bank() -> dict:
    """共享文案库：``voices``、``templates``、``badges``。"""
    return json.loads((ASSETS / "copy.json").read_text(encoding="utf-8"))


def luminance(color) -> float:
    """sRGB 颜色 ``#RRGGBB`` 的相对亮度（WCAG 2.1）。"""
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(one, other) -> float:
    """两色对比度：（较亮 + 0.05）÷（较暗 + 0.05）。"""
    a, b = sorted((luminance(one), luminance(other)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def audit(palette) -> list:
    """色盘 ``palette`` 不达标的几项：[(前景, 底色, 比值, 门槛)]，全过是空列表。"""
    return [(key, ground, round(contrast(palette[key], palette[ground]), 2), floor)
            for key, floor in FLOORS.items() for ground in GROUNDS
            if contrast(palette[key], palette[ground]) < floor]


def fix1(value) -> str:
    return f"{value:.1f}"


def percent(value) -> str:
    return f"{value * 100:.1f}%"


def amount(value) -> str:
    """大数按亿、万写：26.6 亿、15.0 万、904。"""
    if value >= 1e8:
        return f"{value / 1e8:.1f} 亿"
    if value >= 1e4:
        return f"{value / 1e4:.1f} 万"
    return str(int(value))


def day_words(date) -> str:
    """``2026-12-09`` → 12 月 9 日。"""
    return f"{int(date[5:7])} 月 {int(date[8:10])} 日"


def slot(hour) -> str:
    return f"{hour:02d}:00–{hour + 1:02d}:00"


def weekday(date) -> str:
    import datetime as dt
    return "周" + "一二三四五六日"[dt.date.fromisoformat(date).weekday()]


def finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def facts_words(snap) -> tuple:
    """快照 ``snap``（app/panels/report_data.py ``snapshot``）里文案能用的数（``facts``，条件比较用）和写法（``words``，
    填占位符用）。没有的数是 None：用到它的条件不成立，这句就不出现。"""
    days, hourly = snap["days"], snap["hourly"]
    hours, tasks, tokens = snap["hours"], snap["tasks"], snap["tokens"]
    hot = max(range(24), key=lambda h: hourly[h]) if any(hourly) else 0
    night_hot = max(range(7), key=lambda h: hourly[h]) if any(hourly[:7]) else 0
    best = max(days, key=lambda d: d["hours"]) if days else {"date": snap["since"], "hours": 0.0, "done": 0}
    engines = snap["engines"]
    first, second = (engines + [{"name": "", "share": None}] * 2)[:2]
    busy = snap["busy_hours"]
    steps = snap["tool_steps"]
    facts = {
        "days": len(days), "single": int(len(days) == 1), "partial": int(snap["partial"]),
        "thisWeek": int(snap["period"] == "week"), "hourNow": int(snap["cutoff"][:2]),
        "hours": hours, "workdays": hours / 8, "busyHours": busy, "parallelHours": snap["parallel_hours"],
        "ratio": hours / busy if busy else None, "peak": snap["peak"], "hotHour": hot if hours else None,
        "night": snap["night_hours"], "nightRatio": snap["night_hours"] / hours if hours else None,
        "nights": snap["night_days"], "nightOwner": snap["night_owner_turns"],
        "done": tasks["done"], "created": tasks["created"], "stops": tasks["stopped"],
        "settled": tasks["settled"], "success": tasks["success"],
        "mod100": tasks["done"] % 100, "bestDone": best["done"], "bestHours": best["hours"],
        "active": snap["active_days"], "activeHours": snap["active_hours"], "streak": snap["streak"],
        "weekendHours": sum(d["hours"] for d in days if d["weekend"]),
        "questions": snap["questions"], "autonomy": snap["autonomy"],
        "steps": steps, "tokens": tokens["total"], "output": tokens["output"],
        "cacheRatio": tokens["cache_ratio"], "speed": tokens["speed"],
        "engine1Share": first["share"], "engine2Share": second["share"],
    }
    words = {
        "period": PERIOD_WORDS[snap["period"]], "days": str(len(days)), "active": str(snap["active_days"]),
        "hours": fix1(hours), "workdays": fix1(hours / 8), "busy": fix1(busy), "parallel": fix1(snap["parallel_hours"]),
        "average": fix1(hours / busy) if busy else "—", "ratio": fix1(hours / busy) if busy else "—",
        "peak": str(snap["peak"]), "peakAt": snap["peak_at"] or "—", "chairs": str(max(0, snap["peak"] - 8)),
        "slot": slot(hot), "hot": fix1(hourly[hot]), "hotShare": percent(hourly[hot] / hours) if hours else "—",
        "night": fix1(snap["night_hours"]), "nightShare": percent(snap["night_hours"] / hours) if hours else "—",
        "nightSlot": slot(night_hot), "nightHot": fix1(hourly[night_hot]), "nights": str(snap["night_days"]),
        "nightOwner": str(snap["night_owner_turns"]),
        "best": day_words(best["date"]), "bestHours": fix1(best["hours"]), "bestDone": str(best["done"]),
        "bestShare": percent(best["hours"] / hours) if hours else "—",
        "done": str(tasks["done"]), "created": str(tasks["created"]), "stops": str(tasks["stopped"]),
        "settled": str(tasks["settled"]), "success": percent(tasks["success"]) if tasks["success"] is not None else "—",
        "zheng": str(tasks["done"] // 5), "cutoff": snap["cutoff"], "lastWeekday": weekday(snap["until"]),
        "streak": str(snap["streak"]), "streakFrom": day_words(snap["streak_from"]) if snap["streak_from"] else "—",
        "endDay": day_words(snap["until"]), "weekendHours": fix1(facts["weekendHours"]),
        "questions": str(snap["questions"]), "autonomy": fix1(snap["autonomy"]) if snap["autonomy"] is not None else "—",
        "steps": amount(steps), "stepsPer": fix1(steps / tasks["created"]) if tasks["created"] else "—",
        "tokens": amount(tokens["total"]), "input": amount(tokens["input"]), "output": amount(tokens["output"]),
        "cache": percent(tokens["cache_ratio"]) if tokens["cache_ratio"] is not None else "—",
        "speed": f"{tokens['speed']:.0f}" if tokens["speed"] is not None else "—",
        "engine1": first["name"], "engine2": second["name"],
        "engine1Share": percent(first["share"]) if finite(first["share"]) else "—",
        "engine2Share": percent(second["share"]) if finite(second["share"]) else "—",
    }
    return facts, words


def allowed(entry, facts) -> bool:
    """``entry``（文案或徽章）的 ``when`` 是否全部成立；右值以 ``$`` 开头时取同名的数。"""
    for field, op, value in entry["when"]:
        a = facts.get(field)
        b = facts.get(value[1:]) if isinstance(value, str) else value
        if not (finite(a) and finite(b) and OPS[op](a, b)):
            return False
    return True


def fill(text, words) -> str:
    """把 ``{占位符}`` 换成 ``words`` 里的写法，再按中文排版留空格：中文和数字之间一个空格，两个中文之间不留。"""
    def put(match):
        if match[1] not in words:
            raise KeyError(f"文案占位符 {match[1]} 没有对应的数")
        return words[match[1]]
    text = PLACEHOLDER.sub(put, text)
    text = re.sub(rf"([{CJK}]) +([{CJK}])", r"\1\2", text)
    text = re.sub(rf"([{CJK}])([0-9])", r"\1 \2", text)
    return re.sub(rf"([0-9%])([{CJK}])", r"\1 \2", text)


def headline(metric, facts, words) -> tuple:
    """大数字和它的单位。"""
    if metric == "tokens":
        number, unit = amount(facts["tokens"]).rpartition(" ")[::2] if facts["tokens"] >= 1e4 else (words["tokens"], "")
        return number, (unit + " Token").strip()
    if metric == "steps":
        number, _, unit = amount(facts["steps"]).partition(" ")
        return number, (unit + "次调用") if unit else "次调用"
    # 这三样只在文案条件保证有数时才会选上（缓存率、跑通率、头号引擎的占比可能是 None），不能先全算一遍。
    if metric == "cache":
        return fix1(facts["cacheRatio"] * 100), "% 命中"
    if metric == "success":
        return fix1(facts["success"] * 100), "% 跑通"
    if metric == "engine":
        return f"{facts['engine1Share'] * 100:.0f}", f"% 走 {words['engine1']}"
    units = {"workdays": "个工作日", "hours": "小时", "peak": "个任务同跑", "done": "轮", "created": "轮", "night": "小时",
             "autonomy": "轮问一次", "ratio": "倍并行", "streak": "天没断"}
    return words[metric], units[metric]


def eligible(facts) -> list:
    """这一期能用的文案。"""
    return [entry for entry in copy_bank()["templates"] if allowed(entry, facts)]


def badge_for(template, facts) -> dict | None:
    """和文案 ``template`` 最搭的一枚徽章：同题材加 3，特别章加 2，夜班口吻配夜班章再加 5；一枚都不够格时 None。"""
    def score(entry):
        night = template["voice"] == "夜班闲聊" and entry["metric"] == "night"
        return 3 * (entry["metric"] == template["metric"]) + 2 * (entry["tier"] == "special") + 5 * night
    found = [entry for entry in copy_bank()["badges"] if allowed(entry, facts)]
    return max(found, key=score) if found else None


def fnv(*parts) -> int:
    """32 位 FNV-1a，逐个 UTF-16 码元算（和网页的 charCodeAt 一样）。"""
    value = 2166136261
    data = "/".join(parts).encode("utf-16-le")
    for i in range(0, len(data), 2):
        value = ((value ^ (data[i] | data[i + 1] << 8)) * 16777619) & 0xFFFFFFFF
    return value


def choose(items, key, minor, day, period, recent, seed) -> dict:
    """从 ``items`` 挑一个：排开 ``recent``（最近几期，新的在前）用过的 ``key``，再避开上一期同 ``minor``（组或口吻）的。"""
    pool = list(items)
    if not seed:
        for past in recent:
            rest = [item for item in pool if item["id"] != past.get(key)]
            if not rest:
                break
            pool = rest
    if recent:
        other = [item for item in pool if item[minor] != recent[0].get(minor)]
        pool = other or pool
    return pool[fnv(day, period, key, seed) % len(pool)]


def pick(day, period, facts, history=(), seed="") -> dict | None:
    """``day``（本地日期 ``2026-12-12``）的 ``period`` 用哪套色盘和文案：{date, period, palette, copy, group, voice}。
    ``history`` 是之前自动挑过的（同样的字典，任意顺序）：同一天同周期挑过且文案还够格就原样用。``seed``：手动重抽的种子，
    只能是字母、数字、下划线和连字符。没有一句文案够格时 None。"""
    if seed and not SEED.fullmatch(seed):
        raise ValueError("种子只能是 1 到 32 个字母、数字、下划线或连字符")
    texts = eligible(facts)
    if not texts:
        return None
    ids = {entry["id"] for entry in texts}
    colors = {entry["id"] for entry in palettes()}
    if not seed:
        for kept in history:
            if (kept.get("date"), kept.get("period")) == (day, period) and kept.get("copy") in ids and kept.get("palette") in colors:
                return dict(kept)
    recent = sorted((h for h in history if h.get("period") == period and str(h.get("date") or "") < day),
                    key=lambda h: h["date"], reverse=True)[:RECENT]
    color = choose(palettes(), "palette", "group", day, period, [{"palette": h.get("palette"), "group": h.get("group")}
                                                                   for h in recent], seed)
    text = choose(texts, "copy", "voice", day, period, [{"copy": h.get("copy"), "voice": h.get("voice")} for h in recent], seed)
    return {"date": day, "period": period, "palette": color["id"], "copy": text["id"], "group": color["group"],
            "voice": text["voice"]}


def edition(snap, palette_id, copy_id) -> dict:
    """一期的成稿：色盘和填好数的文字。文案 ``copy_id`` 这一期不够格时抛 ValueError。"""
    facts, words = snap["facts"], snap["words"]
    palette = next((p for p in palettes() if p["id"] == palette_id), None)
    template = next((t for t in copy_bank()["templates"] if t["id"] == copy_id), None)
    if palette is None or template is None:
        raise ValueError(f"没有这套色盘或文案：{palette_id} {copy_id}")
    if not allowed(template, facts):
        raise ValueError(f"文案 {copy_id} 和这一期的数对不上")
    number, unit = headline(template["metric"], facts, words)
    badge = badge_for(template, facts)
    return {"palette": dict(palette), "copy": copy_id, "voice": template["voice"], "metric": template["metric"],
            "title": fill(template["title"], words), "number": number, "unit": fill(unit, words),
            "subtitle": fill(template["subtitle"], words), "note": fill(template["comment"], words),
            "badge": {"name": badge["name"], "why": fill(badge["why"], words)} if badge else None}
