"""用量战报 v2 的文案：128 条精写库（assets/usage_report/v2/copy_bank.json：64 条图上短句、64 条发群配文）怎么挑、
怎么填，辅助模型现写的短评交出去什么、回来怎么验。

一条文案能用（``fits``），要周期对得上、``when`` 的每个条件都成立、用到的每个占位符这一期都有数。降级藏起来的数
（app/panels/report_data.py ``figures`` 的 ``hidden``：凌晨不到 2 小时、峰值不到 2、没有问题卡、连跑不到 2 天……）在
``words`` 里是 None，用到它的句子就不出现，所以图上说的数一定是这一期算出来、也值得说的；做完 0 轮时 ``{done}`` 也是
None，不说“跑完 0 轮”。周报刚用不满 7 天时，写“七”“一周”的句子带 ``days == 7`` 的条件，写“近 7 天”的用 ``{days}``
按实际天数填。日报的句子按这一期是哪天把“今天”“昨天”换成对的说法（``DAY_WORDS``）。挑的时候排开最近 14 天用过的，
都用过了挑最久没用的那条（``choose``）。

短评只把脱敏的几样数交给辅助模型（``quip_input``，字段是文案库 ``input_fields_only`` 列的），回来的一句要过字数、emoji、
禁用词（含感叹号）和“数字都出自给的数”几道检查（``quip_checked``），不过就不用。只用标准库。"""
from __future__ import annotations

import functools
import json
import operator
import re

from covey.core.report_motifs import ASSETS

PLACEHOLDER = re.compile(r"\{(\w+)\}")
CJK = "一-鿿"
OPS = {"==": operator.eq, ">=": operator.ge, ">": operator.gt, "<": operator.lt, "<=": operator.le}
PERIOD_OF = {"daily": "daily", "7d": "weekly_7d"}  # 文案库里的周期写法 → 战报的周期。
NIGHT_HOURS = 7  # 凌晨按 0–7 点算，同 app/panels/report_data.py NIGHT_END。
NOON = 12  # “午饭前”是 7–12 点：凌晨那段算睡后加班，不算上午。
OTHER_ENGINE = "其他引擎"  # 同 app/panels/report_data.py OTHER_ENGINE：说不出是哪家，不能当主力或双引擎里的一家。
DUAL_SHARE = 0.3  # 第二个工具的工时占到三成才算“双引擎”。
# 日报句子里的“今天”“昨天”按这一期是哪天换成对的说法：今天实时、昨天的收版、更早一天的收版（周一早上看上周五）。
DAY_WORDS = {
    "today": {"昨天": "今天", "昨日": "今日"},
    "yesterday": {"今天": "昨天", "今日": "昨日", "昨晚": "前一晚"},
    "earlier": {"今天": "那天", "今日": "当日", "昨天": "那天", "昨日": "当日", "昨晚": "前一晚"},
}
DAY_WORD = re.compile("今天|今日|昨天|昨日|昨晚")
# emoji 和当表情用的符号：⭐、‼、⁉、箭头、▶ 这类几何图形、⌚ 这类技术符号，连同变体选择符和零宽连接符。
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u25A0-\u25FF\u2190-\u21FF\u2300-\u23FF"
                   "\u203C\u2049\u2122\u2139\u3030\u303D\u3297\u3299\u200D\u20E3\uFE0F]")
NUMBER = re.compile(r"\d+(?:\.\d+)?")
# 短评里不出自给的数也能写的：凌晨 0 到 7 点、问 1 次、一天 8 小时、24 小时。
PLAIN_NUMBERS = frozenset({"0", "1", "7", "8", "24"})


@functools.lru_cache(maxsize=1)
def bank() -> dict:
    """文案库：``poster_templates``、``share_captions``、``assist_live_quip``、``anti_repeat_window_days``。"""
    return json.loads((ASSETS / "copy_bank.json").read_text(encoding="utf-8"))


def percent(value) -> str:
    """0.963 → 96.3%，整数不带 .0。"""
    text = f"{value * 100:.1f}"
    return text.removesuffix(".0") + "%"


def one(value) -> str:
    """留一位小数，整数不带 .0：60 小时、7.5 个工作日。"""
    return f"{value:.1f}".removesuffix(".0")


def every(value) -> str:
    """每几轮问 1 次：十轮以上写整数，以下留一位小数（整数不带 .0）。"""
    return str(round(value)) if value >= 10 else f"{value:.1f}".removesuffix(".0")


def dotted(date) -> str:
    """``2026-12-09`` → 12.09。"""
    return date[5:].replace("-", ".")


def facts_words(figures, period) -> tuple:
    """一期的数（app/panels/report_data.py ``figures`` 的结果，或带着同样几个键的 v2 数据）里文案能用的：``facts`` 给条件比，
    ``words`` 填占位符。降级藏起来的和没有的数在 ``words`` 里是 None。"""
    m, hourly, hidden = figures["metrics"], figures["series"]["hourly"], set(figures["hidden"])
    tools, total = m["tools"], sum(hourly)
    dual = (len(tools) > 1 and tools[1]["share"] >= DUAL_SHARE
            and OTHER_ENGINE not in (tools[0]["name"], tools[1]["name"]))
    weekly = period == "weekly_7d"
    facts = {
        "hours": m["hours"], "workdays": m["workdays"], "night_hours": m["night_hours"], "peak": m["peak"],
        "done": m["done"], "autonomy": m["ask_every"], "streak": m["streak"],
        "pass_num": None if m["pass_rate"] is None else m["pass_rate"] * 100,
        "best_hours": m["best_day"]["hours"], "dual_engine": int(dual), "questions": m["questions"],
        "weekend_hours": m["weekend_hours"], "night_days": m["night_days"], "active_days": m["active_days"],
        "days": m["days"], "hot_hour": m["hot_hour"],
        "night_cover": sum(1 for hours in hourly[:NIGHT_HOURS] if hours > 0),
        "before_noon": sum(hourly[NIGHT_HOURS:NOON]) / total if total else None,
    }
    hot = m["hot_hour"]
    words = {
        "hours": one(m["hours"]), "workdays": one(m["workdays"]), "done": str(m["done"]) if m["done"] else None,
        "settled": str(m["settled"]) if m["settled"] else None, "days": str(m["days"]),
        "night_hours": None if "night_hours" in hidden else one(m["night_hours"]),
        "peak": None if "peak" in hidden else str(m["peak"]),
        "peak_at": None if "peak" in hidden else m["peak_at"],
        "pass_rate": None if "pass_rate" in hidden else percent(m["pass_rate"]),
        "streak": None if "streak" in hidden else str(m["streak"]),
        "autonomy": None if "ask_every" in hidden else every(m["ask_every"]),
        "top_engine": None if "top_tool" in hidden else m["top_tool"]["name"],
        "engine_summary": "、".join(f"{tool['name']} 占 {percent(tool['share'])}" for tool in tools[:2]) if dual else None,
        "best_day": m["best_day"]["weekday"] if weekly else None,
        "best_hours": one(m["best_day"]["hours"]) if weekly else None,
        "hot_window": None if hot is None else f"{hot:02d}:00–{hot + 1:02d}:00",
        "weekend_hours": one(m["weekend_hours"]), "night_days": str(m["night_days"]),
        "avg_day_hours": one(m["hours"] / m["days"]),
        "date_short": dotted(figures["until"]), "range_short": f"{dotted(figures['since'])}–{dotted(figures['until'])}",
    }
    return facts, words


def texts(entry) -> tuple:
    return tuple(entry[key] for key in ("title", "sub", "text") if key in entry)


def fits(entry, period, facts, words) -> bool:
    """``entry`` 这一期能不能用：周期对、条件都成立、占位符都有数。"""
    if PERIOD_OF[entry["period"]] != period:
        return False
    for field, op, value in entry["when"]:
        if facts[field] is None or not OPS[op](facts[field], value):
            return False
    return all(words[name] is not None for text in texts(entry) for name in PLACEHOLDER.findall(text))


def spaced(text) -> str:
    """中文排版：中文和数字、英文之间留一个空格，两个中文之间不留。"""
    text = re.sub(rf"([{CJK}]) +([{CJK}])", r"\1\2", text)
    text = re.sub(rf"([{CJK}])([0-9A-Za-z])", r"\1 \2", text)
    return re.sub(rf"([0-9A-Za-z%])([{CJK}])", r"\1 \2", text)


def fill(text, words, relation="") -> str:
    """填好一句：先按 ``relation``（today、yesterday、earlier，周报是 ''）换掉“今天”“昨天”，再把占位符换成数。"""
    if relation:
        table = DAY_WORDS[relation]
        text = DAY_WORD.sub(lambda match: table.get(match[0], match[0]), text)
    return spaced(PLACEHOLDER.sub(lambda match: words[match[1]], text))


def choose(entries, used, number, current=None) -> dict | None:
    """从能用的 ``entries`` 里按 [0, 1) 的 ``number`` 挑一条，排开 ``used``（{id: 上次用的时间}，最近 14 天的）；都用过了
    挑最久没用的那条。``current`` 是“换一张”“换一句”时眼前这条，还有别的能挑就不挑回它。一条都没有是 None。"""
    others = [entry for entry in entries if entry["id"] != current] or list(entries)
    fresh = [entry for entry in others if entry["id"] not in used]
    if fresh:
        return fresh[min(int(number * len(fresh)), len(fresh) - 1)]
    return min(others, key=lambda entry: (used[entry["id"]], entry["id"])) if others else None


def fallback(entry) -> bool:
    """保底句：``when`` 只有一条不到 1 小时的工时门槛（“近 7 天协作小结”这类），有别的句子能用时不挑它。"""
    return len(entry["when"]) == 1 and entry["when"][0][:2] == ["hours", ">="] and entry["when"][0][2] < 1


def usable(kind, period, facts, words) -> list:
    """``kind``（poster_templates 或 share_captions）里这一期能用的，按 id 排；有正经句子时不含保底句。"""
    found = sorted((entry for entry in bank()[kind] if fits(entry, period, facts, words)), key=lambda entry: entry["id"])
    return [entry for entry in found if not fallback(entry)] or found


def poster(entry_id, words, relation="") -> dict | None:
    """图上短句 ``entry_id`` 填好数：{id, title, sub}；None 是没有。"""
    entry = next((each for each in bank()["poster_templates"] if each["id"] == entry_id), None)
    if entry is None:
        return None
    return {"id": entry_id, "title": fill(entry["title"], words, relation), "sub": fill(entry["sub"], words, relation)}


def caption(entry_id, words, relation="") -> dict | None:
    """发群配文 ``entry_id`` 填好数：{id, voice, text}；None 是没有。"""
    entry = next((each for each in bank()["share_captions"] if each["id"] == entry_id), None)
    if entry is None:
        return None
    return {"id": entry_id, "voice": entry["voice"], "text": fill(entry["text"], words, relation)}


def repeat_days() -> int:
    return int(bank()["anti_repeat_window_days"])


def quip_input(figures, period) -> dict:
    """交给辅助模型的只有这几样脱敏的数（文案库 ``input_fields_only``）：周期、日期段、工时、轮次这些，降级藏起来的不给；
    没有话题、原话、路径、人名和账号。"""
    _, words = facts_words(figures, period)
    since, until = dotted(figures["since"]), dotted(figures["until"])
    values = {"period": "日报" if period == "daily" else f"近 {figures['metrics']['days']} 天周报",
              "date_range": until if since == until else f"{since}–{until}", **words}
    return {key: values[key] for key in bank()["assist_live_quip"]["input_fields_only"] if values[key] is not None}


def quip_checked(raw, basis) -> tuple:
    """辅助模型回的短评：(整理好的一句, 没过的原因)，过了原因是 ''。只取第一行，去掉两头的引号，按中文排版留空格；
    字数、emoji、禁用词（含感叹号）按文案库 ``post_validation``；句子里的数都要出自 ``basis``（或 PLAIN_NUMBERS）。"""
    rules = bank()["assist_live_quip"]["post_validation"]
    line = next((part.strip() for part in str(raw).splitlines() if part.strip()), "")
    text = spaced(line.strip("\"'“”「」『』 "))
    if not rules["min_chars"] <= len(text) <= rules["max_chars"]:
        return text, f"length:{len(text)}"
    if EMOJI.search(text):
        return text, "emoji"
    banned = next((word for word in rules["banned_words"] if word in text), "")
    if banned:
        return text, f"banned:{banned}"
    given = set(NUMBER.findall(" ".join(str(value) for value in basis.values()))) | PLAIN_NUMBERS
    made_up = [number for number in NUMBER.findall(text) if number not in given]
    return (text, f"number:{made_up[0]}") if made_up else (text, "")
