"""用量战报：每 15 分钟静默把六个周期的脱敏快照算好存起来（网页打开就有，不往飞书发任何东西），飞书里发 /report（可跟
今日、昨日、本周、上周、7天、30天）或叫管家“发本周战报”时，现出一张 2 倍高清海报发到当前会话，方便转发。

数从 app/panels/report_data.py 来，色盘和文案从 core/report_style.py 挑（同一天同一周期不变，相邻几期不撞色撞词），版式是
assets/usage_report/poster.js：Bridge 把它和数据放进一页，用图解同一套隔离的无头 Chromium（core/figure.py ``shoot``）
按 900 宽、2 倍截成 1800 × 3360 的 PNG。网页工坊读同样的快照、同样的 JSON 和同一个 poster.js。

存在 ``<状态目录>/usage-report/``：``latest.json``（六期的快照、挑中的样式和成稿，网页的 ``usage_report`` 条目原样推它）、
``picks.json``（自动挑过的样式，排开最近几期用）、``png/``（出过的图，留最近 PNG_KEPT 张）。"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from covey.app.butler.butler_env import reply
from covey.app.panels import report_data
from covey.app.panels.bot_menu import slash_text
from covey.core import browser_env, figure, report_style
from covey.core.loops import every
from covey.core.state import Unreadable, read_for_write, read_object, write_json

FOLDER = "usage-report"
LATEST, PICKS, PNG = "latest.json", "picks.json", "png"
TICK = 900  # 十五分钟重算一次：今天的数在动，昨天和上周的不动，一次读完六期不到一秒（Bridge 里记录已在内存）。
PICKS_KEPT = 120
PNG_KEPT = 30
WIDTH, SCALE, HEIGHT = 900, 2, 1680  # assets/usage_report/poster.js 的 W、SCALE、H。
RENDER_SECONDS = 90
POSTER = report_style.ASSETS / "poster.js"
# 选样式时同一天的“昨天”沿用那天日报挑中的样式，“上周”沿用上周日的周报：同一期的图换个入口看还是那张。
PICK_AS = {"yesterday": "today", "last_week": "week"}
COMMAND = re.compile(r"/(?:report|战报)(?:\s+(\S+))?", re.IGNORECASE)
HELP = "战报的周期写今日、昨日、本周、上周、7天或30天，比如 /report 本周。"
_render_lock = threading.Lock()  # 同一时刻只起一个 Chromium：连着发几次 /report 排队出图。
_picks_lock = threading.Lock()  # picks.json 的读改写：后台重算和 /report、管家出图可能同时挑样式。


def folder(state_dir) -> Path:
    return Path(state_dir) / FOLDER


def period_of(text) -> str | None:
    """``/report``、``/战报`` 加可选的周期：周期名（没写是今天）；命令对、周期认不出是 ''；不是这个命令是 None。"""
    found = COMMAND.fullmatch(str(text or "").strip())
    if found is None:
        return None
    return report_data.ALIASES.get((found[1] or "today").lower(), "")


def build(period, now, found, picks, seed="") -> dict:
    """一期：快照、挑中的样式和成稿。``picks``：自动挑过的样式（新挑的追加进去，给了 ``seed`` 时不记）。"""
    snap = report_data.snapshot(period, now, found)
    key = PICK_AS.get(period, period)
    day = snap["until"] if key != period else time.strftime("%Y-%m-%d", time.localtime(now))
    chosen = report_style.pick(day, key, snap["facts"], picks, seed)
    if chosen is None:
        return {"snap": snap, "pick": None, "edition": None}
    if not seed and not any((p.get("date"), p.get("period")) == (day, key) and p.get("copy") == chosen["copy"] for p in picks):
        picks[:] = [p for p in picks if (p.get("date"), p.get("period")) != (day, key)] + [chosen]
    return {"snap": snap, "pick": chosen, "edition": report_style.edition(snap, chosen["palette"], chosen["copy"])}


def refresh(state_dir, now=None, log=None) -> dict:
    """六期都算一遍，写进 ``latest.json``（网页推它），新挑的样式记进 ``picks.json``。写下的内容。"""
    now = time.time() if now is None else now
    found = report_data.scan(state_dir, now, log=log)
    latest = {"v": 1, "generated_at": round(now), "periods": styled(state_dir, now, found, report_data.PERIODS)}
    write_json(folder(state_dir) / LATEST, latest)
    return latest


def styled(state_dir, now, found, periods, seed="") -> dict:
    """``periods`` 各自 ``build``，排开 ``picks.json`` 里最近用过的样式；新挑的写回去。picks.json 读不出抛 Unreadable，不覆盖它。"""
    path = folder(state_dir) / PICKS
    with _picks_lock:
        kept = read_for_write(path).get("picks")
        picks = kept if isinstance(kept, list) else []
        before = list(picks)
        built = {period: build(period, now, found, picks, seed) for period in periods}
        if picks != before:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, {"picks": picks[-PICKS_KEPT:]})
    return built


def cached(state_dir) -> dict:
    """``latest.json``：网页的 ``usage_report`` 条目（docs/web.md）；还没算过是 {}。"""
    return read_object(folder(state_dir) / LATEST)


def page(report) -> str:
    """出图的整页：海报脚本、这一期的数据，画在 ``.fig`` 里的画布上（core/figure_shot.py 截它）。"""
    data = json.dumps({"snap": report["snap"], "edition": report["edition"]}, ensure_ascii=False).replace("</", "<\\/")
    return ("<!doctype html><html><head><meta charset=\"utf-8\"><style>html,body{margin:0;background:transparent}"
            f".fig{{width:{WIDTH}px;height:{HEIGHT}px}}canvas{{display:block;width:{WIDTH}px;height:{HEIGHT}px}}</style>"
            "</head><body><div class=\"fig\"><canvas id=\"poster\"></canvas></div>"
            f"<script>{POSTER.read_text(encoding='utf-8')}</script>"
            f"<script>const DATA={data};CoveyPoster.draw(document.getElementById('poster'),DATA.snap,DATA.edition);</script>"
            "</body></html>")


def png_size(path) -> tuple:
    """PNG 文件头里的宽和高；不是 PNG 是 (0, 0)。"""
    with open(path, "rb") as file:
        head = file.read(24)  # The signature and the IHDR chunk's width and height: nothing else of the picture is read.
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return 0, 0
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def render(state_dir, report, data_root=None) -> Path:
    """把一期画成 PNG，存在 ``png/`` 里：同一期同一截止时刻同一套样式出过就直接用。出不了图抛 figure.FigureError。"""
    from covey.core.paths import data_home

    snap, pick = report["snap"], report["pick"]
    if report["edition"] is None:
        raise figure.FigureError("这一期还没有可统计的工时，没出图")
    out = folder(state_dir) / PNG
    out.mkdir(parents=True, exist_ok=True)
    png = out / f"{snap['period']}-{snap['until']}-{snap['cutoff'].replace(':', '')}-{pick['palette']}-{pick['copy']}.png"
    if png.is_file() and png_size(png) == (WIDTH * SCALE, HEIGHT * SCALE):
        return png
    python = browser_env.playwright_python()
    if python is None:
        raise figure.FigureError("这台机器没有装 Playwright 的 Python，出不了战报图")
    root = Path(data_home() if data_root is None else data_root)
    fonts = figure.font_folder(root)
    with _render_lock:
        found = figure.shoot([{"html": page(report), "png": str(png)}], figure.fontconfig(fonts) if fonts else None,
                             python, RENDER_SECONDS, width=WIDTH, scale=SCALE)
    if not found or not found[0].get("ok"):
        raise figure.FigureError(found[0]["error"] if found else "出图的浏览器没有回结果")
    if png_size(png) != (WIDTH * SCALE, HEIGHT * SCALE):
        raise figure.FigureError(f"出的图尺寸不对：{png_size(png)}")
    for old in sorted(out.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)[PNG_KEPT:]:
        old.unlink(missing_ok=True)
    return png


def make(state_dir, period, seed="", log=None) -> tuple:
    """现算一期并出图：(PNG, 这一期)。自动挑的样式记进 ``picks.json``。"""
    now = time.time()
    report = styled(state_dir, now, report_data.scan(state_dir, now, log=log), (period,), seed)[period]
    return render(state_dir, report), report


def caption(report) -> str:
    """出图失败时、或管家工具回给模型的一句：这一期的标题和大数字。"""
    ed = report["edition"]
    return f"{ed['title']} {ed['number']}{ed['unit']}" if ed else "这一期还没有可统计的工时"


class UsageReport:
    """后台线程按 TICK 重算快照；``handle_event`` 接飞书的 /report。"""

    def __init__(self, runtime, messenger, voice):
        self.runtime, self.messenger, self.voice = runtime, messenger, voice

    def threads(self):
        """静默重算快照的线程（app/unified.py worker_targets），不发任何消息。"""
        return (("usage-report", lambda ctx: every(self.runtime, TICK, self.tick, args=(ctx,), isolate="usage-report")),)

    def tick(self, ctx):
        began = time.monotonic()
        latest = refresh(ctx.state_dir, log=self.runtime.log)
        self.runtime.log(f"usage report cached periods={len(latest['periods'])} took={time.monotonic() - began:.1f}s")

    def handle_event(self, ctx, event, admitted, personal_group=False) -> bool:
        """用户在私聊或自己的群里顶层发 /report [周期]：起一个线程出图发回去，消息不再往下走。别的消息返回 False。"""
        if not getattr(admitted, "owner", False) or (admitted.group and not personal_group):
            return False
        period = period_of(slash_text(event))
        chat_id, source = str(event.get("chat_id") or ""), str(event.get("message_id") or "")
        if period is None or not chat_id or not source:
            return False
        threading.Thread(target=self.reply, args=(ctx, chat_id, period, source), name="usage-report-send", daemon=True).start()
        return True

    def reply(self, ctx, chat_id, period, source):
        key = f"usage-report-{source}"
        if not period:
            self.messenger.send_text(ctx.profile, chat_id, HELP, self.voice.safe_key(key))
            return
        try:
            png, report = make(ctx.state_dir, period, log=self.runtime.log)
        except (figure.FigureError, Unreadable) as exc:
            self.runtime.log(f"usage report not drawn period={period}: {exc}")
            self.messenger.send_text(ctx.profile, chat_id, f"战报图没出来：{exc}", self.voice.safe_key(key))
            return
        sent = self.messenger.send_image(ctx.profile, chat_id, png, key, voice=self.voice)
        self.runtime.log(f"usage report sent period={period} message={sent[-8:] if sent else '-'}")


def send_tool(env, request) -> dict:
    """管家工具 ``usage_report_send``：出一期的战报图发到管家这一轮的会话。``period`` 默认今天，``seed`` 换一套样式。"""
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道用户的私聊，发不了图。")
    period = report_data.ALIASES.get(str(request.args.get("period") or "today").strip().lower(), "")
    if not period:
        return reply(False, HELP)
    seed = str(request.args.get("seed") or "").strip()
    try:
        png, report = make(env.state_dir, period, seed=seed, log=env.runtime.log)
    except (figure.FigureError, Unreadable, ValueError) as exc:
        return reply(False, f"战报图没出来：{exc}")
    sent = env.messenger.send_image(env.profile, chat, png, f"usage-report-{request.id}", voice=env.voice)
    if not sent:
        return reply(False, "战报图画好了，发到飞书时没成功。", png=str(png))
    pick = report["pick"]
    return reply(True, f"已把战报图发到这个会话：{caption(report)}（色盘 {pick['palette']}，文案 {pick['copy']}）。"
                       "图已经在会话里了，回复里不用再贴。", period=period, message_id=sent)


TOOLS = {"usage_report_send": send_tool}
