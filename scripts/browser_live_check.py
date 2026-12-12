#!/usr/bin/env python3
"""直连实时通道和看进度的真实浏览器验证（docs/browser.md 网页签）。

两种用法：

- ``check``（默认）：在一个临时数据根里起常驻浏览器服务（真的 headless shell），本机起一个测试站点和验证页
  （scripts/browser_live_page.html），再开一个无头浏览器当“网页签”，逐项跑：直连 WebSocket 出帧和逐帧确认（慢确认时
  最多 2 帧在路上、页面不变不出帧）、接管、点画面、中文整段发字、全选复制回传、交还附言、请人接手时附言回到 Harness、
  一次性令牌复用 / 过期 / 跨来源被拒；看进度一侧用 Bridge 的 app/web/web_browser.py 对着假的同步接口跑：续约后才传帧、
  页面不变不传、发件操作点击生效、条目里的四态和令牌；请人接手提醒（app/turns/browser_waits.py）拍到页面截图、话里带
  网页签链接。结果写成 JSON（``--out``），退出码 0 是全过。
- ``page``：给正在跑的常驻浏览器发一张令牌，在本机起验证页，打印要在浏览器里打开的地址（经
  ``ssh -N -L <端口>:127.0.0.1:<端口>`` 把通道端口和验证页端口都转到自己电脑上再开），手动试实时画面。

    python3 -B scripts/browser_live_check.py --out /absolute/results.json
    python3 -B scripts/browser_live_check.py page --topic <话题编号>
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import http.server
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from covey.core import browser_client, browser_env  # noqa: E402
from covey.core.browser_drive import clip  # noqa: E402

TOPIC = "c0ffee" * 6  # A topic id as the web page's operations check it (hex, 16 to 128).
PAGE = "browser_live_page.html"
HEAD = '<!doctype html><html><head><meta charset="utf-8"><title>{title}</title></head><body style="margin:0">'
SITE = {
    "/": ("验证站点", '<button id="b" style="position:absolute;left:40px;top:120px;width:200px;height:50px" '
                     'onclick="this.innerText=\'点过了\'">点我</button>'
                     '<input id="i" style="position:absolute;left:40px;top:220px;width:300px;height:30px">'
                     '<p style="position:absolute;left:40px;top:300px">一段可以选中的字</p>'),
    "/anim": ("会动的页", '<div id="n" style="font-size:64px">0</div>'
                         '<script>let k=0;setInterval(()=>{n.innerText=++k},30)</script>'),
    "/still": ("不动的页", "<h1>不动</h1>"),
}
SERVICE = """
import asyncio, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from covey.core import browser_env
from covey.service import browser_host
browser_env.apply()
sys.exit(asyncio.run(browser_host.serve_async(Path(sys.argv[2]))))
"""
# The 网页签 in a headless browser of its own, driven step by step: one JSON command a line on stdin, one answer a line out.
VIEWER = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
from covey.core import browser_env
browser_env.apply()
from playwright.sync_api import sync_playwright
with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1600, "height": 1100})
    def stats():
        return page.evaluate("window.coveyStats || null")
    def until(test, seconds=10):
        end = time.time() + seconds
        while time.time() < end:
            got = stats()
            if got is not None and test(got):
                return got
            time.sleep(0.1)
        return stats()
    def at(x, y):
        box = page.locator("#screen").bounding_box()
        size = (stats() or {}).get("size") or {"w": 1280, "h": 800}
        page.mouse.click(box["x"] + x * box["width"] / size["w"], box["y"] + y * box["height"] / size["h"])
    for line in sys.stdin:
        cmd = json.loads(line)
        out = {}
        try:
            kind = cmd["do"]
            if kind == "open":
                page.goto(cmd["url"].replace("#", f"?n={time.monotonic_ns()}#", 1))  # A new document, not a hash change.
                out = until(lambda s: s.get("frames", 0) >= 1 or s.get("closed"), cmd.get("wait", 10))
            elif kind == "stats":
                out = stats()
            elif kind == "wait":
                key, want = cmd["key"], cmd["value"]
                out = until(lambda s: (s.get("state") or {}).get("drive", {}) and s["state"]["drive"].get("state") == want
                            if key == "drive" else s.get(key) == want, cmd.get("wait", 10))
            elif kind == "click":
                page.click(cmd["selector"])
                out = stats()
            elif kind == "fill":
                page.fill(cmd["selector"], cmd["text"])
                out = stats()
            elif kind == "at":
                at(cmd["x"], cmd["y"])
                out = stats()
            elif kind == "sleep":
                time.sleep(cmd["seconds"])
                out = stats()
            elif kind == "ask":
                out = until(lambda s: bool(((s.get("state") or {}).get("drive") or {}).get("requests")), cmd.get("wait", 10))
            elif kind == "quit":
                break
        except Exception as exc:
            out = {"error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(out, ensure_ascii=False), flush=True)
    browser.close()
"""


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/" + PAGE:
            data, kind = (ROOT / "scripts" / PAGE).read_bytes(), "text/html; charset=utf-8"
        else:
            title, body = SITE.get(path, ("没有", "<p>404</p>"))
            data, kind = (HEAD.format(title=title) + body + "</body></html>").encode(), "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def serve() -> http.server.ThreadingHTTPServer:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Results:
    def __init__(self):
        self.rows = []

    def check(self, name, ok, detail=None):
        self.rows.append({"step": name, "ok": bool(ok), "detail": detail})
        shown = json.dumps(detail, ensure_ascii=False) if detail is not None else ""
        print(f"{'✓' if ok else '✗'} {name}" + (f"  {clip(shown, 300)}" if shown else ""), flush=True)
        return ok

    @property
    def ok(self):
        return all(row["ok"] for row in self.rows)


class Viewer:
    def __init__(self, python, log):
        self.proc = subprocess.Popen([python, "-B", "-c", VIEWER, str(ROOT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=log, text=True, start_new_session=True)

    def __call__(self, **cmd):
        self.proc.stdin.write(json.dumps(cmd, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline() or "null") or {}

    def close(self):
        with contextlib.suppress(Exception):
            self("quit")
        with contextlib.suppress(Exception):
            self.proc.wait(20)
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)


class FakeClient:
    """The web page's /sync as app/web/web_browser.py uses it: what went up is kept."""

    def __init__(self, base_url):
        self.images, self.base_url = [], base_url

    def request(self, method, path, body):
        if path == "/sync/image":
            self.images.append({key: body[key] for key in ("id", "v", "mime", "w", "h", "expires_at")} | {"bytes": len(body["data"])})
        return {"ok": True}

    @contextlib.contextmanager
    def media(self):
        yield

    def settings(self):
        return type("Config", (), {"base_url": self.base_url})()


class FakeSync:
    """What WebBrowser needs of app/web/web_sync.py WebSync, kept in memory."""

    def __init__(self, state_dir, base_url, log):
        self.runtime = type("Runtime", (), {"log": staticmethod(log)})()
        self.env = type("Env", (), {"state_dir": str(state_dir)})()
        self.client = FakeClient(base_url)
        self.items, self.sent, self.backlog_lock, self.n = [], {}, threading.Lock(), 0
        self.ver_clock = type("Clock", (), {"next": lambda _self: int(time.time() * 1000)})()

    def page_says(self, version):
        return True

    def upsert(self, body):
        self.items.extend(body["items"])
        return {"ok": True}

    def mark_sent(self, items):
        for each in items:
            self.sent[(each["type"], each["key"])] = each["rev"]

    @staticmethod
    def why(exc):
        return str(exc)


def start_service(python, home, log):
    browser_client.service_dir(home).mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([python, "-B", "-c", SERVICE, str(ROOT), str(home)], stdout=log, stderr=log, start_new_session=True,
                            env={**os.environ, "COVEY_BROWSER_LIVE_PORT": "0"})
    deadline = time.monotonic() + 30
    while True:
        try:
            return proc, browser_client.ping(home)
        except browser_client.Unreachable:
            if time.monotonic() > deadline or proc.poll() is not None:
                raise SystemExit("常驻浏览器服务没起来，看日志")
            time.sleep(0.2)


def stop_service(proc, home):
    with contextlib.suppress(OSError):
        browser_client.call(home, {"cmd": "stop"}, timeout=10)
    try:
        proc.wait(30)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)


def check(args) -> int:
    python = args.python or browser_env.playwright_python()
    if not python:
        raise SystemExit("找不到装了 Playwright 的 Python：用 --python 指定")
    work = Path(tempfile.mkdtemp(prefix="browser-live-", dir=args.tmp))
    home, results = work / "web-browser", Results()
    log = open(work / "service.log", "ab")
    site = serve()
    base = f"http://127.0.0.1:{site.server_address[1]}"
    origin = base  # The verification page is served by the same server: its origin.
    config = work / "web.json"  # A web config with a page_url, for the reminder's link.
    (work / "web.key").write_text("not-a-real-key")
    config.write_text(json.dumps({"base_url": origin, "key_file": str(work / "web.key"), "page_url": "https://covey.example/app"}))
    os.environ["COVEY_WEB_CONFIG"] = str(config)
    proc, ping = start_service(python, home, log)
    viewer = None
    call = functools.partial(browser_client.call, home)
    try:
        port = ping["live"]["port"]
        results.check("服务起来，直连实时通道只听 127.0.0.1", ping["live"]["on"] and port > 0, ping["live"])
        opened = call({"cmd": "tool", "topic": TOPIC, "name": "browser_open", "args": {"url": base + "/"}})
        results.check("Harness 打开测试站点", opened.get("ok"), opened.get("title"))

        def ticket(ttl=120, origins=(origin,)):
            return call({"cmd": "ticket", "topic": TOPIC, "origins": list(origins), "ttl": ttl})["ticket"]

        viewer = Viewer(python, log)
        got = viewer(do="open", url=f"{origin}/{PAGE}#port={port}&ticket={ticket()}")
        results.check("验证页用一次性令牌连上，收到第一帧", got.get("opened") and got.get("frames", 0) >= 1,
                      {"frames": got.get("frames"), "size": got.get("size"), "renewals": got.get("renewals")})
        got = viewer(do="wait", key="drive", value="harness")
        results.check("收到页面状态（刚打开时它在操作）和标题", ((got.get("state") or {}).get("drive") or {}).get("state") == "harness"
                      and got["state"].get("title") == "验证站点", (got.get("state") or {}).get("title"))
        viewer(do="click", selector="#take")
        got = viewer(do="wait", key="drive", value="human")
        results.check("点「我来接管」后驾驶权到你手里", got["state"]["drive"]["state"] == "human")
        viewer(do="at", x=140, y=145)
        time.sleep(1.0)
        viewer(do="at", x=190, y=235)
        viewer(do="fill", selector="#text", text="中文整段：你好，世界")
        viewer(do="click", selector="#send")
        time.sleep(1.0)
        viewer(do="click", selector="#selectall")
        viewer(do="click", selector="#copy")
        got = viewer(do="wait", key="copied", value="中文整段：你好，世界")
        results.check("全选、复制，选中的字回到网页签", got.get("copied") == "中文整段：你好，世界", got.get("copied"))
        viewer(do="fill", selector="#note", text="登好了")
        viewer(do="click", selector="#give")
        got = viewer(do="wait", key="drive", value="free")
        results.check("交还后驾驶权放开", got["state"]["drive"]["state"] == "free")
        snap = call({"cmd": "tool", "topic": TOPIC, "name": "browser_snapshot", "args": {}})  # Its page is back: it may read.
        results.check("点画面上的按钮生效（Harness 读到“点过了”）", "点过了" in str(snap.get("text")))
        results.check("中文整段文字进了输入框", "中文整段：你好，世界" in str(snap.get("text")), str(snap.get("text"))[-160:])
        results.check("没有请人接手时，交还的附言随 Harness 下一次调用回去", "用户交还页面时说：登好了" in str(snap.get("text")))

        # 请人接手：Harness 等着，网页签接手、附言交还，Harness 拿到附言；同时 Bridge 的提醒拍到截图、带网页签链接。
        asked, told = {}, {}
        waits = reminder(home, told)  # This turn's watch starts before the request comes up.
        waiting = threading.Thread(target=lambda: asked.update(call({"cmd": "tool", "topic": TOPIC, "name": "browser_ask_human",
                                                                     "args": {"reason": "请扫码登录"}}, timeout=130)))
        waiting.start()
        got = viewer(do="ask")
        results.check("网页签看到请你接手和原因", "请扫码登录" in json.dumps(got.get("state"), ensure_ascii=False))
        deadline = time.monotonic() + 15
        while "note" not in told and time.monotonic() < deadline:
            waits.check()
            time.sleep(0.5)
        results.check("请人接手提醒：拍到页面截图，话里带直达网页签的链接",
                      told.get("picture") and "/topics/" + TOPIC + "?tab=browser" in told.get("note", ""), told)
        viewer(do="click", selector="#take")
        viewer(do="wait", key="drive", value="human")
        viewer(do="fill", selector="#note", text="扫好了，继续")
        viewer(do="click", selector="#give")
        waiting.join(30)
        results.check("交还附言作为请人接手的结果回给 Harness", asked.get("ok") and "扫好了，继续" in str(asked.get("text")),
                      asked.get("text"))

        # 令牌：复用、跨来源、过期都被拒。
        got = viewer(do="open", url=f"{origin}/{PAGE}#port={port}&ticket={ticket()}&reuse=1")
        got = viewer(do="sleep", seconds=1.5)
        results.check("同一张令牌再连被拒（一次性）", got.get("reuse") == "refused", got.get("reuse"))
        cross = f"http://localhost:{site.server_address[1]}"
        got = viewer(do="open", url=f"{cross}/{PAGE}#port={port}&ticket={ticket()}", wait=4)
        results.check("别的来源拿着令牌也连不上", got.get("closed") == "refused" and not got.get("opened"), got.get("closed"))
        late = ticket(ttl=5)
        time.sleep(6)
        got = viewer(do="open", url=f"{origin}/{PAGE}#port={port}&ticket={late}", wait=4)
        results.check("过期的令牌连不上", got.get("closed") == "refused" and not got.get("opened"), got.get("closed"))

        # 流控：页面一直在动、网页签每帧 400 毫秒才确认，路上最多 2 帧；页面不动就不出帧。
        call({"cmd": "tool", "topic": TOPIC, "name": "browser_open", "args": {"url": base + "/anim"}})
        viewer(do="open", url=f"{origin}/{PAGE}#port={port}&ticket={ticket()}&slow=400")
        got = viewer(do="sleep", seconds=4)
        results.check("慢确认时路上最多 2 帧，帧照样出", got.get("maxAhead", 9) <= 2 and got.get("frames", 0) >= 4,
                      {"frames": got.get("frames"), "maxAhead": got.get("maxAhead")})
        call({"cmd": "tool", "topic": TOPIC, "name": "browser_open", "args": {"url": base + "/still"}})
        viewer(do="open", url=f"{origin}/{PAGE}#port={port}&ticket={ticket()}")
        first = viewer(do="sleep", seconds=1.5).get("frames", 0)
        later = viewer(do="sleep", seconds=3).get("frames", 0)
        results.check("页面不变不出帧", later == first, {"after_1.5s": first, "after_4.5s": later})
        progress(home, base, results, call, work)
    finally:
        if viewer is not None:
            viewer.close()
        stop_service(proc, home)
        site.shutdown()
        log.close()
    out = {"ok": results.ok, "steps": results.rows, "service_log": str(work / "service.log")}
    if args.out:
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"{'全过' if results.ok else '有没过的'}：{sum(r['ok'] for r in results.rows)}/{len(results.rows)}")
    return 0 if results.ok else 1


def reminder(home, sent):
    """The 请人接手提醒 of a turn on TOPIC (app/turns/browser_waits.py), its send kept in ``sent`` instead of going to Feishu."""
    from covey.app.turns.browser_waits import BrowserWaits

    class Images:
        def send(self, path, note, urgent, mark):
            sent.update(path=str(path), note=note, urgent=urgent, picture=Path(path).read_bytes()[:3] == b"\xff\xd8\xff")

    job = type("Job", (), {"topic_id": TOPIC, "job_id": 1, "message_id": "m", "chat_id": "c"})()
    return BrowserWaits(object(), job, images=Images(), log=lambda line: None, waiting=lambda on: sent.update(waiting=on),
                        home=home)


def progress(home, base, results, call, work) -> None:
    """看进度 through the Bridge's app/web/web_browser.py against a fake page: frames go up only while watched and only when the
    page changed; an operation's click reaches the page; the item says the four words and the ticket."""
    from covey.app.web.web_browser import WebBrowser
    from covey.core.state import write_json
    from covey.core.topics import topic_file

    topic_file(work, TOPIC).parent.mkdir(parents=True, exist_ok=True)
    write_json(topic_file(work, TOPIC), {"chat_id": "oc_check"})  # TOPIC is this Bridge's (its state directory's) topic.
    sync = FakeSync(work, base, lambda line: None)
    browser = WebBrowser(sync, home=home)
    call({"cmd": "tool", "topic": TOPIC, "name": "browser_open", "args": {"url": base + "/"}})
    loop = threading.Thread(target=browser.run, args=(threading.Event(),), daemon=True)
    loop.start()
    time.sleep(3)
    results.check("没人看进度时不传帧", not sync.client.images, len(sync.client.images))
    browser.op(TOPIC, {"action": "watch"})
    deadline = time.monotonic() + 10
    while not sync.client.images and time.monotonic() < deadline:
        time.sleep(0.2)
    results.check("看进度续约后传帧（JPEG，短期过期）", bool(sync.client.images)
                  and sync.client.images[0]["expires_at"] - time.time() <= 700, sync.client.images[:1])
    time.sleep(3)
    before = len(sync.client.images)
    time.sleep(4)
    results.check("页面不变不传帧", len(sync.client.images) == before, {"before": before, "after": len(sync.client.images)})
    browser.op(TOPIC, {"action": "input", "takeover": True, "events": [{"type": "click", "x": 140, "y": 145}]})
    time.sleep(3)
    results.check("点完页面变了，又传了一帧", len(sync.client.images) > before, len(sync.client.images))
    deadline = time.monotonic() + 10
    session = {}
    while time.monotonic() < deadline:
        found = [each for each in sync.items if each["key"] == "browser"]
        session = (found[-1]["data"]["sessions"] or [{}])[0] if found else {}
        if session.get("control") == "human" and session.get("frame"):
            break
        time.sleep(0.3)
    results.check("browser 条目：你在操作、有令牌、最新一帧的图片编号",
                  session.get("control") == "human" and session.get("ticket") and (session.get("frame") or {}).get("image_id")
                  in {image["id"] for image in sync.client.images},
                  {key: session.get(key) for key in ("control", "drive", "viewers", "watched", "frame")})
    browser.op(TOPIC, {"action": "release", "note": "看完了"})
    snap = call({"cmd": "tool", "topic": TOPIC, "name": "browser_snapshot", "args": {}})
    results.check("发件操作的点击送到了页面（先接管），交还附言随 Harness 下一次调用回去",
                  "点过了" in str(snap.get("text")) and "用户交还页面时说：看完了" in str(snap.get("text")))
    deadline = time.monotonic() + 25  # The Harness's read holds the page HARNESS_LEASE seconds (20) after it.
    control = ""
    while time.monotonic() < deadline and control != "watching":
        found = [each for each in sync.items if each["key"] == "browser"]
        control = found[-1]["data"]["sessions"][0]["control"] if found else ""
        time.sleep(0.5)
    results.check("交还、Harness 的租约过后条目回到你在看", control == "watching", control)


def page(args) -> int:
    """The verification page for the service that runs now (``page``)."""
    home = browser_client.home()
    site = serve()
    origin = f"http://127.0.0.1:{site.server_address[1]}"
    got = browser_client.call(home, {"cmd": "ticket", "topic": args.topic, "origins": [origin], "ttl": 600})
    if not got.get("ok"):
        raise SystemExit(f"没拿到令牌：{got.get('error')}")
    print(f"在自己电脑上先转发两个端口：ssh -N -L {got['port']}:127.0.0.1:{got['port']} "
          f"-L {site.server_address[1]}:127.0.0.1:{site.server_address[1]} <开发机>")
    print(f"再打开：{origin}/{PAGE}#port={got['port']}&ticket={got['ticket']}&reconnect=1")
    print("令牌 10 分钟内用一次；Ctrl+C 停掉验证页")
    with contextlib.suppress(KeyboardInterrupt):
        threading.Event().wait()
    site.shutdown()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="直连实时通道和看进度的真实浏览器验证")
    parser.add_argument("mode", nargs="?", choices=("check", "page"), default="check")
    parser.add_argument("--python", help="装了 Playwright 的 Python（默认按数据根找）")
    parser.add_argument("--out", help="check：结果写到这个 JSON 文件")
    parser.add_argument("--tmp", help="check：临时数据根放在这个目录下")
    parser.add_argument("--topic", help="page：话题编号")
    args = parser.parse_args(argv)
    if args.mode == "page":
        if not args.topic:
            parser.error("page 要 --topic")
        return page(args)
    return check(args)


if __name__ == "__main__":
    sys.exit(main())
