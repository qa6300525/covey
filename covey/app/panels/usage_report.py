"""用量战报：每 15 分钟静默把各期的脱敏数据算好存起来（网页打开就有，不往飞书发任何东西）；飞书里发 /report（可跟日报、
今日、周报、换一张、隐藏姓名）或叫管家“发一张周报”时，现出一张 2 倍高清海报发到当前会话，方便转发。

v2 只有日报（默认最近一天收版，可切今日实时）和近 7 天周报两期：数从 app/panels/report_data.py ``figures`` 来，一期的
完整数据（署名和私章、32 套母题按人按天抽签防重、128 条精写文案、辅助模型短评）由 app/panels/report_view.py ``build``
合成。海报模板在 assets/usage_report/v2/：``registry.js`` 定 ``CoveyReport.renderMotif(view, opts)``，``motifs/mNN.js``
每套母题一个文件、自己注册，还没落地的母题先用 m01 画。Bridge 把这些脚本和这一期的数据放进一页，用图解同一套隔离的
无头 Chromium（core/figure.py ``shoot``）按 600 宽、2 倍截成 1200 × 1640 的 PNG；网页读同样的数据、同样的模板。

存在 ``<状态目录>/usage-report/``：``latest.json``（网页的 ``usage_report`` 条目原样推它：``views`` 是 v2 的日报收版、
今日实时、近 7 天周报三份；``periods`` 是 v1 六期，只留给还没换到 v2 的网页工坊）、``picks.json``（v2 的抽签 ``draws``，
v1 的 ``picks``）、``quips.json``（短评）、``png/``（出过的图，留最近 PNG_KEPT 张）。"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import threading
import time
from pathlib import Path

from covey.app.butler.butler_env import reply
from covey.app.panels import report_data, report_view
from covey.app.panels.bot_menu import slash_text
from covey.core import browser_env, figure, report_copy, report_motifs, report_style
from covey.core.loops import every
from covey.core.state import Unreadable, read_for_write, read_object, write_json

FOLDER = report_view.FOLDER
LATEST, PICKS, PNG = "latest.json", report_view.PICKS, "png"
TICK = 900  # 十五分钟重算一次：今天的数在动，收版的不动，一次读完各期不到一秒（Bridge 里记录已在内存）。
PICKS_KEPT = 120
PNG_KEPT = 30
WIDTH, SCALE, HEIGHT = 600, 2, 820  # assets/usage_report/v2/registry.js 的 W、H。
RENDER_SECONDS = 90
TEMPLATES = report_motifs.ASSETS
# latest.json 的 v2 三份：键 → (周期, 是否今日实时)。
VIEWS = {"daily": ("daily", False), "daily_live": ("daily", True), "weekly_7d": ("weekly_7d", False)}
COMMAND = re.compile(r"/(?:report|战报)(?:\s+(.*))?", re.IGNORECASE | re.DOTALL)
# /report 和管家工具后面能跟的词。旧的写法（today、本周、7天……）照旧认，上周、30 天这些不再有。
PERIOD_WORDS = {"日报": "daily", "昨日": "daily", "昨天": "daily", "收版": "daily", "daily": "daily", "yesterday": "daily",
                "周报": "weekly_7d", "本周": "weekly_7d", "这周": "weekly_7d", "7天": "weekly_7d", "七天": "weekly_7d",
                "近7天": "weekly_7d", "week": "weekly_7d", "7d": "weekly_7d", "weekly_7d": "weekly_7d"}
LIVE_WORDS = frozenset({"今日", "今天", "实时", "today", "live"})
REROLL_WORDS = frozenset({"换一张", "换张", "reroll"})
HIDE_WORDS = frozenset({"隐藏姓名", "匿名", "不署名"})
HELP = ("战报只有日报和近 7 天周报：/report 看最近一天的收版，/report 今日 看今天实时，/report 周报 看近 7 天；"
        "后面加“换一张”重抽样式，加“隐藏姓名”不署名。")
_render_lock = threading.Lock()  # 同一时刻只起一个 Chromium：连着发几次 /report 排队出图。


def folder(state_dir) -> Path:
    return report_view.folder(state_dir)


@dataclasses.dataclass(frozen=True)
class Ask:
    """要哪一张：周期（'' 是没认出来）、日报看不看今天实时、换不换一张、隐不隐藏姓名。"""
    period: str = "daily"
    live: bool = False
    reroll: bool = False
    hide_name: bool = False


def asked(text) -> Ask | None:
    """``/report``、``/战报`` 加可选的几个词（顺序随意）：Ask；有词认不出时 ``period`` 是 ''；不是这个命令是 None。"""
    found = COMMAND.fullmatch(str(text or "").strip())
    if found is None:
        return None
    period, live, reroll, hide = "daily", False, False, False
    for word in (found[1] or "").lower().split():
        if word in PERIOD_WORDS:
            period = PERIOD_WORDS[word]
        elif word in LIVE_WORDS:
            period, live = "daily", True
        elif word in REROLL_WORDS:
            reroll = True
        elif word in HIDE_WORDS:
            hide = True
        else:
            return Ask(period="")
    return Ask(period=period, live=live, reroll=reroll, hide_name=hide)


# compat: web UsageReportStudio (v1 six periods) until the v2 studio lands ----------------------------------------------

# v1 选样式时同一天的“昨天”沿用那天日报挑中的样式，“上周”沿用上周日的周报：同一期的图换个入口看还是那张。
PICK_AS = {"yesterday": "today", "last_week": "week"}


def build(period, now, found, picks, seed="") -> dict:
    """v1 一期：快照、挑中的样式和成稿。``picks``：自动挑过的样式（新挑的追加进去，给了 ``seed`` 时不记）。"""
    snap = report_data.snapshot(period, now, found)
    key = PICK_AS.get(period, period)
    day = snap["until"] if key != period else time.strftime("%Y-%m-%d", time.localtime(now))
    chosen = report_style.pick(day, key, snap["facts"], picks, seed)
    if chosen is None:
        return {"snap": snap, "pick": None, "edition": None}
    if not seed and not any((p.get("date"), p.get("period")) == (day, key) and p.get("copy") == chosen["copy"] for p in picks):
        picks[:] = [p for p in picks if (p.get("date"), p.get("period")) != (day, key)] + [chosen]
    return {"snap": snap, "pick": chosen, "edition": report_style.edition(snap, chosen["palette"], chosen["copy"])}


def styled(state_dir, now, found, periods, seed="") -> dict:
    """v1 ``periods`` 各自 ``build``，排开 ``picks.json`` 里最近用过的样式；新挑的写回 ``picks``，同一文件里 v2 的
    ``draws`` 原样留着。picks.json 读不出抛 Unreadable，不覆盖它。"""
    path = folder(state_dir) / PICKS
    with report_view.picks_lock:
        data = read_for_write(path)
        kept = data.get("picks")
        picks = kept if isinstance(kept, list) else []
        before = list(picks)
        built = {period: build(period, now, found, picks, seed) for period in periods}
        if picks != before:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, {**data, "picks": picks[-PICKS_KEPT:]})
    return built


# v2 ----------------------------------------------------------------------------------------------------------------

def views(state_dir, now, found) -> dict:
    """v2 的三份：日报收版、今日实时（今天不到 1 小时时就是收版，带着 ``fallback``）、近 7 天周报。"""
    return {key: report_view.build(state_dir, period, now, found, live=live) for key, (period, live) in VIEWS.items()}


def write_latest(state_dir, now, found) -> dict:
    """各期都算一遍写进 ``latest.json``（网页推它）。写下的内容。"""
    latest = {"v": 2, "generated_at": round(now), "views": views(state_dir, now, found),
              "periods": styled(state_dir, now, found, report_data.PERIODS)}
    write_json(folder(state_dir) / LATEST, latest)
    return latest


def refresh(state_dir, now=None, log=None) -> dict:
    now = time.time() if now is None else now
    return write_latest(state_dir, now, report_data.scan(state_dir, now, log=log))


def cached(state_dir) -> dict:
    """``latest.json``：网页的 ``usage_report`` 条目（docs/web.md）；还没算过是 {}。"""
    return read_object(folder(state_dir) / LATEST)


def templates() -> list:
    """出图的脚本：注册表在前，各套母题按编号。"""
    return [TEMPLATES / "registry.js", *sorted((TEMPLATES / "motifs").glob("m[0-9][0-9].js"))]


def page(view) -> str:
    """出图的整页：模板脚本和这一期的数据，``renderMotif`` 画进 ``.fig``（core/figure_shot.py 截它）。"""
    data = json.dumps(view, ensure_ascii=False).replace("</", "<\\/")
    scripts = "".join(f"<script>{path.read_text(encoding='utf-8')}</script>" for path in templates())
    return ("<!doctype html><html><head><meta charset=\"utf-8\"><style>html,body{margin:0;background:transparent}"
            f".fig{{width:{WIDTH}px;height:{HEIGHT}px;overflow:hidden}}.fig svg{{display:block}}</style></head><body>"
            f"<div class=\"fig\" id=\"poster\"></div>{scripts}"
            f"<script>const VIEW={data};document.getElementById('poster').innerHTML=CoveyReport.renderMotif(VIEW,{{}});</script>"
            "</body></html>")


def png_size(path) -> tuple:
    """PNG 文件头里的宽和高；不是 PNG 是 (0, 0)。"""
    with open(path, "rb") as file:
        head = file.read(24)  # The signature and the IHDR chunk's width and height: nothing else of the picture is read.
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return 0, 0
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def render(state_dir, view, data_root=None) -> Path:
    """把一期画成 PNG，存在 ``png/`` 里：同一页出过就直接用。出不了图抛 figure.FigureError。"""
    from covey.core.paths import data_home

    if not view["metrics"]["hours"]:
        raise figure.FigureError("这一期还没有可统计的工时，没出图")
    html = page(view)
    out = folder(state_dir) / PNG
    out.mkdir(parents=True, exist_ok=True)
    png = out / f"{view['period']}-{view['date_key']}-{hashlib.sha1(html.encode('utf-8')).hexdigest()[:12]}.png"
    if png.is_file() and png_size(png) == (WIDTH * SCALE, HEIGHT * SCALE):
        return png
    python = browser_env.playwright_python()
    if python is None:
        raise figure.FigureError("这台机器没有装 Playwright 的 Python，出不了战报图")
    root = Path(data_home() if data_root is None else data_root)
    fonts = figure.font_folder(root)
    with _render_lock:
        found = figure.shoot([{"html": html, "png": str(png)}], figure.fontconfig(fonts) if fonts else None,
                             python, RENDER_SECONDS, width=WIDTH, scale=SCALE)
    if not found or not found[0].get("ok"):
        raise figure.FigureError(found[0]["error"] if found else "出图的浏览器没有回结果")
    if png_size(png) != (WIDTH * SCALE, HEIGHT * SCALE):
        raise figure.FigureError(f"出的图尺寸不对：{png_size(png)}")
    for old in sorted(out.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)[PNG_KEPT:]:
        old.unlink(missing_ok=True)
    return png


def make(state_dir, ask, log=None) -> tuple:
    """现算一期并出图：(PNG, 这一期)。换一张时顺手重写 latest.json，网页跟着看到新抽的那张。"""
    now = time.time()
    found = report_data.scan(state_dir, now, log=log)
    view = report_view.build(state_dir, ask.period, now, found, live=ask.live, hide_name=ask.hide_name,
                             reroll="card" if ask.reroll else "")
    if ask.reroll:
        write_latest(state_dir, now, found)
    return render(state_dir, view), view


def caption(view) -> str:
    """管家工具回给模型、出图失败时的一句：抬头和大数字。"""
    return f"{view['label']}，AI 累计干活 {report_copy.one(view['metrics']['hours'])} 小时"


class UsageReport:
    """后台线程按 TICK 重算各期、给日报收版预热一句短评；``handle_event`` 接飞书的 /report。"""

    def __init__(self, runtime, messenger, voice, topics):
        self.runtime, self.messenger, self.voice, self.topics = runtime, messenger, voice, topics

    def threads(self):
        """静默重算的线程（app/unified.py worker_targets），不发任何消息。"""
        return (("usage-report", lambda ctx: every(self.runtime, TICK, self.tick, args=(ctx,), isolate="usage-report")),)

    def tick(self, ctx):
        began = time.monotonic()
        latest = refresh(ctx.state_dir, log=self.runtime.log)
        daily = latest["views"]["daily"]
        if report_view.warm(ctx.state_dir, daily, self.topics, log=self.runtime.log):
            daily["copy"]["quip"] = report_view.kept_quip(ctx.state_dir, daily)
            write_json(folder(ctx.state_dir) / LATEST, latest)
        self.runtime.log(f"usage report cached views={len(latest['views'])} took={time.monotonic() - began:.1f}s")

    def handle_event(self, ctx, event, admitted, personal_group=False) -> bool:
        """用户在私聊或自己的群里顶层发 /report …：起一个线程出图发回去，消息不再往下走。别的消息返回 False。"""
        if not getattr(admitted, "owner", False) or (admitted.group and not personal_group):
            return False
        ask = asked(slash_text(event))
        chat_id, source = str(event.get("chat_id") or ""), str(event.get("message_id") or "")
        if ask is None or not chat_id or not source:
            return False
        threading.Thread(target=self.reply, args=(ctx, chat_id, ask, source), name="usage-report-send", daemon=True).start()
        return True

    def reply(self, ctx, chat_id, ask, source):
        key = f"usage-report-{source}"
        if not ask.period:
            self.messenger.send_text(ctx.profile, chat_id, HELP, self.voice.safe_key(key))
            return
        try:
            png, view = make(ctx.state_dir, ask, log=self.runtime.log)
        except (figure.FigureError, Unreadable) as exc:
            self.runtime.log(f"usage report not drawn period={ask.period}: {exc}")
            self.messenger.send_text(ctx.profile, chat_id, f"战报图没出来：{exc}", self.voice.safe_key(key))
            return
        sent = self.messenger.send_image(ctx.profile, chat_id, png, key, voice=self.voice)
        self.runtime.log(f"usage report sent period={ask.period} motif={view['draw']['motif']} "
                         f"message={sent[-8:] if sent else '-'}")


def tool_ask(args) -> Ask:
    """管家工具的参数：``period``（daily、weekly_7d，旧写法 today、week 这些照认）、``live``、``reroll``、``hide_name``。"""
    word = str(args.get("period") or "daily").strip().lower()
    if word not in PERIOD_WORDS and word not in LIVE_WORDS:
        return Ask(period="")
    live = word in LIVE_WORDS or args.get("live") is True
    period = "daily" if word in LIVE_WORDS else PERIOD_WORDS[word]
    return Ask(period=period, live=live and period == "daily", reroll=args.get("reroll") is True,
               hide_name=args.get("hide_name") is True)


def send_tool(env, request) -> dict:
    """管家工具 ``usage_report_send``：出一张战报图发到管家这一轮的会话，回给模型这张的抬头、母题和发群配文。"""
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道用户的私聊，发不了图。")
    ask = tool_ask(request.args)
    if not ask.period:
        return reply(False, HELP)
    try:
        png, view = make(env.state_dir, ask, log=env.runtime.log)
    except (figure.FigureError, Unreadable) as exc:
        return reply(False, f"战报图没出来：{exc}")
    sent = env.messenger.send_image(env.profile, chat, png, f"usage-report-{request.id}", voice=env.voice)
    if not sent:
        return reply(False, "战报图画好了，发到飞书时没成功。", png=str(png))
    words = view["copy"]["quip"] or view["copy"]["caption"]
    line = f"发群配文可以用：{words['text']}" if words else ""
    motif = report_motifs.painted(view["draw"]["motif"])  # 还没有模板的母题画出来是 m01，跟模型说画出来的那套。
    return reply(True, f"已把战报图发到这个会话：{caption(view)}（母题 {motif.name}）。{line}"
                       "图已经在会话里了，回复里不用再贴数。", period=view["period"], message_id=sent)


TOOLS = {"usage_report_send": send_tool}
