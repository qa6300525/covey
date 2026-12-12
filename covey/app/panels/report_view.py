"""用量战报 v2 的一期（``build``）：数、署名和私章、抽中的母题、文案和辅助模型的短评，合成网页和飞书出图共用的一份
脱敏数据（字段见 covey/assets/usage_report/v2/README.md）。

- 署名（``owner_of``）：bot-identity.json 里的中文名 ``owner_name``，默认展示，隐藏姓名时不放进来；``seed`` 是使用者
  open_id 的 SHA-256 前 12 位，只拿来起抽签种子和画私章，推不回原值。
- 抽签记在 ``<状态目录>/usage-report/picks.json`` 的 ``draws``（同一文件的 ``picks`` 是 v1 的）：每期每天一条，同一期
  同一天再算沿用它；“换一张”（``reroll="card"``：母题、配色变体和图上短句）、“换一句”（``"caption"``：发群配文）各追加
  一条，重抽次数加一。新抽排开最近 10 次的母题和上一次的系列（core/report_motifs.py ``draw``）、最近 14 天用过的文案；
  沿用的文案和这一期的数对不上了（周报的数一直在动）就就地重挑。这一期还没有工时时不记。
- 短评（``quip``）：只把脱敏的几样数交给辅助模型（app/assist.py ``REPORT_QUIP``），过了 core/report_copy.py
  ``quip_checked`` 才存进 ``quips.json``，每期每天最多 QUIPS_KEPT 条，连同当时给的数；数变了的旧短评不再放进数据。
  后台每天给日报收版静默预热一条（``warm``，同一期最多试 WARM_TRIES 次），网页和管家要的算用户自己点的。"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

from covey.app import assist
from covey.app.butler import track_judge
from covey.app.butler.track_judge import Failed
from covey.app.panels import report_data
from covey.core import assist as assist_records, report_copy, report_motifs
from covey.core.state import read_for_write, read_object, write_json

FOLDER = "usage-report"
PICKS, QUIPS = "picks.json", "quips.json"
DRAWS_KEPT = 120
QUIPS_KEPT = 3  # 每期每天最多留几条短评。
WARM_TRIES = 2  # 后台预热同一期最多试几次：没开辅助模型、回的句子不过检查都不会一直重试。
TRIES_KEPT = 30
QUIP_SECONDS = 60
SEALS = ("round", "square", "grid")
REROLLS = ("card", "caption")
DRAW_FIELDS = {"period": str, "date_key": str, "nonce": int, "motif": str, "variant": int, "at": int}
# picks.json 的读改写：后台重算、/report 和管家出图可能同时抽（v1 的 ``picks`` 也在这把锁下写）。
picks_lock = threading.Lock()
_quips_lock = threading.Lock()


def folder(state_dir) -> Path:
    return Path(state_dir) / FOLDER


def seal_of(seed) -> dict:
    """私章：圆章、方章、5×5 对称印记三选一（``shape``），和一副左右对称的 5×5 格子（``grid``，每行前三格由种子定，后两格
    照前两格镜像）。同一个人永远同一枚。"""
    bits = int(seed, 16)
    grid = []
    for row in range(5):
        half = [str(bits >> (row * 3 + col) & 1) for col in range(3)]
        grid.append("".join(half + half[1::-1]))
    return {"shape": SEALS[(bits >> 15) % len(SEALS)], "grid": grid}


def owner_of(state_dir, hide_name=False) -> dict:
    """署名：{name, seed, hidden, seal}。``hide_name`` 时 ``name`` 是空的，私章照旧。"""
    identity = read_object(Path(state_dir) / "bot-identity.json")
    name, owner = identity.get("owner_name"), identity.get("owner")
    seed = hashlib.sha256(f"covey-usage-report|{owner if isinstance(owner, str) else ''}".encode()).hexdigest()[:12]
    shown = name.strip() if isinstance(name, str) and not hide_name else ""
    return {"name": shown, "seed": seed, "hidden": bool(hide_name), "seal": seal_of(seed)}


def draws_of(data) -> list:
    """picks.json 里能用的抽签记录：外边界只认字段齐、类型对的，别的不要。"""
    found = data.get("draws")
    if not isinstance(found, list):
        return []
    return [entry for entry in found if isinstance(entry, dict)
            and all(type(entry.get(key)) is kind for key, kind in DRAW_FIELDS.items())
            and all(entry.get(key) is None or isinstance(entry.get(key), str) for key in ("poster", "caption"))]


def settle(draws, owner_seed, period, date_key, facts, words, now, reroll="") -> tuple:
    """这一期这一天用哪一条抽签：(条目, 改过的 draws；没改是 None)。``draws`` 从旧到新。"""
    mine = [entry for entry in draws if (entry["period"], entry["date_key"]) == (period, date_key)]
    kept = mine[-1] if mine else None
    nonce = 0 if kept is None else kept["nonce"] + (1 if reroll else 0)
    numbers = report_motifs.stream(report_motifs.seed(owner_seed, period, date_key, nonce))
    before = draws if reroll or kept is None else [entry for entry in draws if entry is not kept]
    recent = [entry["motif"] for entry in before[-report_motifs.RECENT:]]
    # 隔开的是眼前这张的系列：看过周报再回日报换一张时，draws 的最后一条是周报的，不能拿它当“上一张”。
    anchor = kept if kept is not None else (before[-1] if before else None)
    last = report_motifs.by_id(anchor["motif"]) if anchor else None
    motif, variant = report_motifs.draw(period, numbers, recent, last.series if last else "")
    if kept is not None and reroll != "card" and (same := report_motifs.by_id(kept["motif"])) is not None:
        motif, variant = same, min(kept["variant"], same.variants - 1)
    window = now - report_copy.repeat_days() * 86400
    lately = [entry for entry in draws if entry is not kept and entry["at"] >= window]
    picked = {}
    for field, kind, again in (("poster", "poster_templates", "card"), ("caption", "share_captions", "caption")):
        entries = report_copy.usable(kind, period, facts, words)
        number = next(numbers)
        if kept is not None and reroll != again and kept[field] in {entry["id"] for entry in entries}:
            picked[field] = kept[field]
            continue
        used = {}
        for each in lately:
            used[each[field]] = max(used.get(each[field], 0), each["at"])
        chosen = report_copy.choose(entries, used, number, kept[field] if kept is not None and reroll == again else None)
        picked[field] = chosen["id"] if chosen else None
    entry = {"period": period, "date_key": date_key, "nonce": nonce, "motif": motif.id, "variant": variant, **picked,
             "at": round(now) if kept is None or reroll else kept["at"]}
    if entry == kept:
        return entry, None
    if kept is None or reroll:
        return entry, [*draws, entry][-DRAWS_KEPT:]
    return entry, [entry if each is kept else each for each in draws]


def relation_of(period, live, day, now) -> str:
    """日报句子里的“今天”“昨天”该怎么说：today、yesterday、earlier；周报是 ''。"""
    if period != "daily":
        return ""
    if live:
        return "today"
    return "yesterday" if day == report_data.local(now, -1) else "earlier"


def label_of(period, figures) -> tuple:
    """抬头和脚注：``日报 · 2026.12.12``、``近 7 天周报 · 12.07–12.13*`` 和 ``* 12.13 截至 14:30``（没过完的那天加星号）。"""
    since, until = figures["since"], figures["until"]
    if period == "daily":
        head = f"日报 · {until.replace('-', '.')}"
    else:
        head = f"近 {figures['metrics']['days']} 天周报 · {report_copy.dotted(since)}–{report_copy.dotted(until)}"
    if not figures["partial"]:
        return head, ""
    return head + "*", f"* {report_copy.dotted(until)} 截至 {figures['cutoff']}"


def build(state_dir, period, now, found, live=False, hide_name=False, reroll="") -> dict:
    """一期 v2 的数据。``period`` 是 daily 或 weekly_7d；``live`` 日报看今天实时（今天不到 1 小时退回收版，``fallback``
    说为什么）；``reroll`` 是 card（换一张）或 caption（换一句）。picks.json 读不出抛 Unreadable，不覆盖它。"""
    if period not in report_data.V2_PERIODS or reroll not in ("", *REROLLS):
        raise ValueError(f"没有这一期或这种重抽：{period} {reroll}")
    day, live, fallback = report_data.report_day(now, found, live) if period == "daily" else (None, False, "")
    figures = report_data.figures(period, now, found, day)
    owner = owner_of(state_dir, hide_name)
    facts, words = report_copy.facts_words(figures, period)
    date_key = figures["until"]
    path = folder(state_dir) / PICKS
    with picks_lock:
        data = read_for_write(path)
        entry, draws = settle(draws_of(data), owner["seed"], period, date_key, facts, words, now, reroll)
        if draws is not None and figures["metrics"]["hours"] > 0:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, {**data, "draws": draws})
    motif = report_motifs.by_id(entry["motif"])
    relation = relation_of(period, live, day, now)
    head, footnote = label_of(period, figures)
    view = {
        "v": 2, "period": period, "mode": "live" if figures["partial"] else "complete", "fallback": fallback,
        "date_key": date_key, "since": figures["since"], "until": figures["until"], "partial": figures["partial"],
        "cutoff": figures["cutoff"], "label": head, "footnote": footnote, "generated_at": round(now), "owner": owner,
        "metrics": figures["metrics"], "hidden": figures["hidden"], "no_interrupt": figures["no_interrupt"],
        "series": figures["series"],
        "draw": {"seed": report_motifs.seed(owner["seed"], period, date_key, entry["nonce"]), "nonce": entry["nonce"],
                 "motif": motif.id, "name": motif.name, "series": motif.series,
                 "series_name": report_motifs.series_names()[motif.series], "variant": entry["variant"]},
        "copy": {"poster": report_copy.poster(entry["poster"], words, relation),
                 "caption": report_copy.caption(entry["caption"], words, relation), "quip": None},
    }
    view["copy"]["quip"] = kept_quip(state_dir, view)
    return view


# 短评 --------------------------------------------------------------------------------------------------------------

def quip_key(view) -> str:
    return f"{view['owner']['seed']}|{view['period']}|{view['date_key']}"


def quips_of(data) -> dict:
    """quips.json 读出来的 ``data`` 里能用的：{quips: [{key, basis, text, at}], tries: {key: 次数}}，别的不要。"""
    quips = [entry for entry in data.get("quips", []) if isinstance(entry, dict) and isinstance(entry.get("text"), str)
             and isinstance(entry.get("key"), str) and isinstance(entry.get("basis"), dict)
             and isinstance(entry.get("at"), int)] if isinstance(data.get("quips"), list) else []
    tries = data.get("tries")
    tries = {key: count for key, count in tries.items() if type(count) is int} if isinstance(tries, dict) else {}
    return {"quips": quips, "tries": tries}


def kept_quip(state_dir, view) -> dict | None:
    """这一期这一天最新的一条短评 {text, at}：只认当时给的数和现在一样的。"""
    key, basis = quip_key(view), report_copy.quip_input(view, view["period"])
    found = [entry for entry in quips_of(read_object(folder(state_dir) / QUIPS))["quips"]
             if entry["key"] == key and entry["basis"] == basis]
    return {"text": found[-1]["text"], "at": found[-1]["at"]} if found else None


def quip(state_dir, view, topics, manual=True, log=print) -> dict:
    """给 ``view`` 现写一句短评：{ok: True, text} 存进 quips.json；不成是 {ok: False, why}，用的地方回退到精写库。
    ``manual``：用户自己点的（网页、管家）；后台预热是 False。日志只记原因和字数，不记句子。quips.json 读不出抛
    Unreadable，不覆盖它。"""
    basis = report_copy.quip_input(view, view["period"])
    cwd = Path(state_dir) / "tmp" / "usage-report-quip"
    cwd.mkdir(parents=True, exist_ok=True)
    try:
        raw = assist.ask(assist.REPORT_QUIP, report_copy.bank()["assist_live_quip"]["system_prompt"],
                         json.dumps(basis, ensure_ascii=False), topics=topics, limit=QUIP_SECONDS, cwd=cwd,
                         manual=manual, state=state_dir, log=log)
        text, problem = report_copy.quip_checked(track_judge.answer_text(raw), basis)
    except Failed as exc:
        # assist.ask names the Harness it went through (``via``); a failure read from the answer itself has none.
        log(f"usage report quip failed period={view['period']} reason={exc.reason} via={getattr(exc, 'via', '') or '-'}")
        return {"ok": False, "why": f"辅助模型这次没写出来（{assist_records.words(exc.reason)}），先用精写库的配文"}
    if problem:
        log(f"usage report quip refused period={view['period']} why={problem} chars={len(text)}")
        return {"ok": False, "why": "写出来的这句没过检查，先用精写库的配文"}
    key = quip_key(view)
    with _quips_lock:
        data = quips_of(read_for_write(folder(state_dir) / QUIPS))
        window = time.time() - report_copy.repeat_days() * 86400
        quips = [entry for entry in data["quips"] if entry["at"] >= window]
        mine = [entry for entry in quips if entry["key"] == key][-(QUIPS_KEPT - 1):]
        entry = {"key": key, "basis": basis, "text": text, "at": round(time.time())}
        quips = [each for each in quips if each["key"] != key] + mine + [entry]
        folder(state_dir).mkdir(parents=True, exist_ok=True)
        write_json(folder(state_dir) / QUIPS, {"quips": quips, "tries": data["tries"]})
    log(f"usage report quip kept period={view['period']} chars={len(text)}")
    return {"ok": True, "text": text}


def warm(state_dir, view, topics, log=print) -> bool:
    """后台给 ``view``（日报收版）预热一条短评：有工时、还没有对得上数的短评、这一期试过不到 WARM_TRIES 次才问。问到了是 True。"""
    if view["metrics"]["hours"] < report_data.MIN_DAY_HOURS or view["copy"]["quip"] is not None:
        return False
    key = quip_key(view)
    with _quips_lock:
        data = quips_of(read_for_write(folder(state_dir) / QUIPS))
        if data["tries"].get(key, 0) >= WARM_TRIES:
            return False
        tries = {**data["tries"], key: data["tries"].get(key, 0) + 1}
        folder(state_dir).mkdir(parents=True, exist_ok=True)
        write_json(folder(state_dir) / QUIPS, {"quips": data["quips"], "tries": dict(list(tries.items())[-TRIES_KEPT:])})
    return quip(state_dir, view, topics, manual=False, log=log)["ok"]
