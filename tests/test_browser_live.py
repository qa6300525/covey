"""常驻浏览器 with a real headless Chromium (service/browser_host.py, docs/browser.md), against pages served here: a topic's
Harness opens, reads, types, clicks across pages and tabs; a click that submits or sends waits for the owner's yes or no;
the owner takes a page over at once while the Harness only waits; topics run side by side on pages of their own sharing the
login's cookies; the page limit, the profile lock held by another program, a Chromium that dies, an extension's one-shot
read, and the page as acked JPEG frames. The service runs as its own process under the interpreter that has Playwright,
with short waits. The 网页签 both ways (scripts/browser_live_check.py): the 直连实时通道 from a real browser, 看进度 through the
Bridge's side, the 请人接手提醒."""
from __future__ import annotations

import concurrent.futures
import contextlib
import fcntl
import http.server
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from covey.core import browser_client, browser_drive, browser_env
from covey.service import browser_host
from support import INHERITED_DATA_HOME, REPO

# The interpreter with Playwright: the shell's data root has it where the test's own (a temporary one) does not; only read.
PYTHON = browser_env.playwright_python() or (browser_env.playwright_python(home=Path(INHERITED_DATA_HOME)) if INHERITED_DATA_HOME else None)
BROWSERS = browser_env.browsers_dir().is_dir()
HEAD = '<!doctype html><html><head><meta charset="utf-8"><title>{title}</title></head><body>'
PAGES = {
    "/": ("测试首页", '<h1>测试站点</h1><button onclick="out.innerText=\'点过了\'">普通按钮</button><div id="out">还没点</div>'
                   '<a href="/form" target="_blank">新窗口打开表单</a><input type="search" placeholder="搜索">'),
    "/form": ("表单页", '<form action="/done"><input name="msg" placeholder="写点什么"><button type="submit">提交</button></form>'
                     '<div contenteditable="true" aria-label="消息输入框" style="min-height:20px"></div>'),
    "/done": ("提交成功", "<h1>提交成功</h1>"),
    "/chat": ("聊天", '<input placeholder="说点什么" onkeydown="if (event.key === \'Enter\') out.innerText = \'发出去了\'">'
                   '<div id="out">还没发</div>'),
    "/set": ("设 cookie", "<script>document.cookie='shared=yes; path=/'</script><p>设好了</p>"),
    "/show": ("看 cookie", "<p id=c></p><script>c.innerText='cookie:' + document.cookie</script>"),
    "/keys": ("按键", '<button onclick="out.innerText=\'删掉了\'">删除</button><div id="out">还在</div>'
                    '<form action="/done"><input name="msg" value="空格"><button type="submit">提交</button></form>'),
    # The words a click by text looks for are in the page's role=main container too, whose middle has nothing to click.
    "/panel": ("面板", '<div role="main" style="width:900px;height:600px;position:relative"><h2>面板</h2>'
                     '<button style="position:absolute;left:0;bottom:0" onclick="out.innerText=\'展开了\'">展开详情</button>'
                     '</div><div id="out">没展开</div>'),
    "/loop": ("卡住", "<p>马上卡住</p><script>setTimeout(() => { for (;;) {} }, 800)</script>"),
}


class Pages(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        title, body = PAGES.get(self.path.split("?")[0], ("没有", "<p>404</p>"))
        data = (HEAD.format(title=title) + body + "</body></html>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


SHORT = {"HOLD": 3, "BUSY_WAIT": 2, "PROFILE_WAIT": 2, "MAX_TOPICS": 3, "JS_SECONDS": 2}  # The service's waits, short.
LEASE = 1  # The Harness's hold on a page after its last call (core/browser_drive.py HARNESS_LEASE).
LAUNCH = """
import asyncio, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from covey.core import browser_drive, browser_env
from covey.service import browser_host
for name, value in {short}.items():
    setattr(browser_host, name, value)
browser_drive.HARNESS_LEASE = {lease}
browser_env.apply()
sys.exit(asyncio.run(browser_host.serve_async(Path(sys.argv[2]))))
"""


@unittest.skipUnless(PYTHON and BROWSERS, "no Playwright with its browser here")
class LiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.site.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.site.shutdown()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "web-browser"
        browser_client.service_dir(self.home).mkdir(parents=True)
        self.log = open(browser_client.service_dir(self.home) / "test.log", "ab")
        self.addCleanup(self.log.close)
        locks = Path(tmp.name) / "locks"  # A Bridge's host-local lock root (docs/runtime-locks.md) in the service's environment.
        locks.mkdir(mode=0o700)
        self.service = subprocess.Popen([PYTHON, "-B", "-c", LAUNCH.format(short=SHORT, lease=LEASE), str(REPO), str(self.home)],
                                        env={**os.environ, "COVEY_LOCK_ROOT": str(locks)},
                                        stdout=self.log, stderr=self.log, start_new_session=True)
        self.addCleanup(self.stop)
        self.pool = concurrent.futures.ThreadPoolExecutor(8)
        self.addCleanup(self.pool.shutdown)
        deadline = time.monotonic() + 20
        while True:
            try:
                browser_client.ping(self.home)
                break
            except browser_client.Unreachable:
                if time.monotonic() > deadline or self.service.poll() is not None:
                    self.fail("the service did not start: " + (browser_client.service_dir(self.home) / "test.log").read_text()[-2000:])
                time.sleep(0.1)

    def stop(self):
        with contextlib.suppress(OSError):
            browser_client.call(self.home, {"cmd": "stop"}, timeout=10)
        try:
            self.service.wait(30)
        except subprocess.TimeoutExpired:
            os.killpg(self.service.pid, signal.SIGKILL)
            self.service.wait()

    def call(self, request, timeout=60):
        return browser_client.call(self.home, request, timeout=timeout)

    def tool(self, topic, name, **args):
        return self.call({"cmd": "tool", "topic": topic, "name": name, "args": args})

    def later(self, topic, name, **args):
        return self.pool.submit(self.tool, topic, name, **args)

    def human(self, topic, action, **fields):
        return self.call({"cmd": "human", "topic": topic, "action": action, **fields})

    def requests(self, topic, wait=5):
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            for row in self.call({"cmd": "pages"})["pages"]:
                if row["topic"] == topic and row["drive"]["requests"]:
                    return row["drive"]["requests"]
            time.sleep(0.1)
        self.fail("no request showed")

    def chromiums(self):
        """The pids of the service's Chromium (its browser process, not the renderers) on this test's profile."""
        found = []
        for proc in Path("/proc").iterdir():
            with contextlib.suppress(OSError, ValueError):
                args = (proc / "cmdline").read_bytes().split(b"\0")
                if str(self.home).encode() in b" ".join(args) and not any(arg.startswith(b"--type=") for arg in args) \
                        and b"headless" in args[0]:
                    found.append(int(proc.name))
        return found

    def ref(self, text, label):
        line = next(line for line in text.splitlines() if label in line and line.startswith("["))
        return line[1:line.index("]")]

    def test_a_harness_works_through_pages_and_the_owner_confirms_what_changes_data(self):
        opened = self.tool("A", "browser_open", url=self.base + "/")
        self.assertTrue(opened["ok"], opened)
        self.assertIn('button "普通按钮"', opened["text"])
        self.assertIn("点了", self.tool("A", "browser_click", text="普通按钮")["text"])
        self.assertIn("点过了", self.tool("A", "browser_snapshot")["text"])

        moved = self.tool("A", "browser_click", ref=self.ref(opened["text"], "新窗口打开表单"))
        self.assertIn("打开了新标签页", moved["text"])
        self.assertTrue(moved["url"].endswith("/form"))
        form = self.tool("A", "browser_snapshot")["text"]
        self.assertIn("输入了", self.tool("A", "browser_type", ref=self.ref(form, "写点什么"), text="你好")["text"])

        clicking = self.later("A", "browser_click", ref=self.ref(form, "提交"))
        request = self.requests("A")[0]
        self.assertEqual(request["kind"], "confirm")
        self.assertIn("提交", request["reason"])
        self.assertFalse(clicking.done())  # Nothing was clicked before the owner says yes.
        self.human("A", "answer", request=request["id"], decision="approve", note="可以")
        done = clicking.result(30)
        self.assertTrue(done["ok"], done)
        self.assertIn("用户附言：可以", done["text"])
        self.assertIn("/done?msg=", done["url"])

        self.tool("A", "browser_open", url=self.base + "/form")
        form = self.tool("A", "browser_snapshot")["text"]
        sending = self.later("A", "browser_type", ref=self.ref(form, "消息输入框"), text="hi", submit=True)
        request = self.requests("A")[0]
        self.human("A", "answer", request=request["id"], decision="deny", note="先别发")
        refused = sending.result(30)
        self.assertEqual(refused["code"], "denied")
        self.assertIn("先别发", refused["text"])

        shot = self.tool("A", "browser_screenshot")
        self.assertTrue(Path(shot["data"]["path"]).read_bytes().startswith(b"\x89PNG"))
        self.assertEqual(self.tool("A", "browser_wait", text="不会出现的字", seconds=1)["code"], "wait_timeout")
        self.assertTrue(self.tool("A", "browser_close")["ok"])
        self.assertEqual(self.call({"cmd": "pages"})["pages"], [])
        self.assertEqual(self.tool("A", "browser_snapshot")["code"], "no_page")

    def test_the_owner_drives_at_once_and_the_harness_waits_for_the_page_back(self):
        self.tool("A", "browser_open", url=self.base + "/")
        self.assertEqual(self.human("A", "takeover")["drive"]["state"], browser_drive.HUMAN)
        started = time.monotonic()
        busy = self.tool("A", "browser_snapshot")
        self.assertEqual(busy["code"], "human_driving")
        self.assertGreaterEqual(time.monotonic() - started, SHORT["BUSY_WAIT"] - 0.2)

        # The owner works on the page, then gives it back while a Harness call waits for it.
        self.assertTrue(self.human("A", "input", events=[{"type": "key", "key": "Tab"}])["ok"])
        waiting = self.later("A", "browser_snapshot")
        time.sleep(0.5)
        self.assertFalse(waiting.done())
        self.human("A", "release", note="好了")
        self.assertTrue(waiting.result(30)["ok"])

        # 请人接手: not answered within one call, then the owner takes over, works and gives the page back.
        asked = self.tool("A", "browser_ask_human", reason="请扫码登录")
        self.assertEqual(asked["code"], "waiting")
        self.human("A", "takeover")
        again = self.later("A", "browser_ask_human", request=asked["data"]["request"])
        time.sleep(0.3)
        self.human("A", "release", note="码扫好了")
        back = again.result(30)
        self.assertTrue(back["ok"], back)
        self.assertIn("码扫好了", back["text"])

    def test_topics_side_by_side_share_the_login_and_the_page_limit_holds(self):
        opened = list(self.pool.map(lambda pair: self.tool(pair[0], "browser_open", url=self.base + pair[1]),
                                    [("A", "/set"), ("B", "/"), ("C", "/form")]))
        self.assertTrue(all(row["ok"] for row in opened), opened)
        self.assertIn("cookie:shared=yes", self.tool("B", "browser_open", url=self.base + "/show")["text"])
        self.assertEqual(len(self.call({"cmd": "pages"})["pages"]), 3)

        self.human("B", "takeover")
        self.tool("C", "browser_snapshot")  # A is now the least recently used page.
        self.assertEqual(self.tool("D", "browser_open", url=self.base + "/")["code"], "too_many_pages")  # All in use.
        time.sleep(LEASE + 1.5)  # The Harness's hold on A and C runs out: they are free.
        self.assertTrue(self.tool("D", "browser_open", url=self.base + "/")["ok"])
        gone = self.tool("A", "browser_snapshot")
        self.assertEqual(gone["code"], "no_page")
        self.assertIn("别的话题要开网页", gone["text"])
        self.human("C", "takeover")
        self.human("D", "takeover")
        self.assertEqual(self.tool("E", "browser_open", url=self.base + "/")["code"], "too_many_pages")

    def test_the_profile_is_shared_with_other_programs(self):
        read = self.call({"cmd": "oneshot", "url": self.base + "/", "wait_text": "普通按钮", "timeout": 10,
                          "shot_path": str(self.home / "one.png")})
        self.assertTrue(read["ok"], read)
        self.assertEqual(read["page"]["title"], "测试首页")
        self.assertTrue((self.home / "one.png").is_file())

        # While its Chromium runs the service holds the profile's lock file itself, the file the extension's one-shot
        # commands flock, whatever lock root the service's environment names.
        self.tool("A", "browser_open", url=self.base + "/")
        fd = os.open(self.home / browser_client.PROFILE_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        with self.assertRaises(BlockingIOError):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        # A login being saved: the service gives the profile up, its pages go, and it takes the profile again afterwards.
        self.assertEqual(self.call({"cmd": "release", "hold": 30})["closed"], 1)
        self.assertEqual(self.call({"cmd": "ping"})["browser"], "held")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # Free now: the service let it go.
        self.call({"cmd": "resume"})
        self.assertEqual(self.tool("A", "browser_open", url=self.base + "/")["code"], "profile_busy")
        threading.Timer(0.5, os.close, (fd,)).start()  # Another program lets go while the service waits for it.
        self.assertTrue(self.tool("A", "browser_open", url=self.base + "/")["ok"])

        # Chromium dies: the topic hears it once and the next open starts it again.
        killed = self.chromiums()
        for pid in killed:
            os.kill(pid, signal.SIGKILL)
        self.assertEqual(len(killed), 1)
        deadline = time.monotonic() + 10
        while self.call({"cmd": "ping"})["browser"] != "off" and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertIn("浏览器意外退出过", self.tool("A", "browser_snapshot")["text"])
        self.assertTrue(self.tool("A", "browser_open", url=self.base + "/")["ok"])

    def test_a_yes_acts_once_on_the_element_the_owner_saw(self):
        # The page moved on while the owner was asked: the yes does nothing on the page there now.
        self.tool("A", "browser_open", url=self.base + "/form")
        clicking = self.later("A", "browser_click", ref=self.ref(self.tool("A", "browser_snapshot")["text"], "提交"))
        request = self.requests("A")[0]
        self.assertTrue(self.tool("A", "browser_open", url=self.base + "/")["ok"])
        self.human("A", "answer", request=request["id"], decision="approve")
        moved = clicking.result(30)
        self.assertEqual(moved["code"], "page_changed", moved)
        self.assertNotIn("点过了", self.tool("A", "browser_snapshot")["text"])

        # Two calls wait on one request: one of them acts, the other is told it was done.
        self.tool("A", "browser_open", url=self.base + "/form")
        form = self.tool("A", "browser_snapshot")["text"]
        self.tool("A", "browser_type", ref=self.ref(form, "写点什么"), text="一次")
        first = self.tool("A", "browser_click", ref=self.ref(form, "提交"))  # Nobody answers within the call.
        self.assertEqual(first["code"], "waiting")
        both = [self.later("A", "browser_ask_human", request=first["data"]["request"]) for _ in range(2)]
        time.sleep(0.3)
        self.human("A", "answer", request=first["data"]["request"], decision="approve")
        results = sorted((future.result(30) for future in both), key=lambda row: bool(row["ok"]))
        self.assertEqual(results[0]["code"], "settled", results)
        self.assertTrue(results[1]["ok"], results)
        self.assertIn("/done?msg=", results[1]["url"])

        # Enter in a chat box with no form around it sends: it waits for a yes too.
        self.tool("A", "browser_open", url=self.base + "/chat")
        chat = self.tool("A", "browser_snapshot")["text"]
        sending = self.later("A", "browser_type", ref=self.ref(chat, "说点什么"), text="hi", submit=True)
        request = self.requests("A")[0]
        self.assertIn("输入框", request["reason"])
        self.human("A", "answer", request=request["id"], decision="deny")
        self.assertEqual(sending.result(30)["code"], "denied")
        self.assertIn("还没发", self.tool("A", "browser_snapshot")["text"])

    def test_enter_and_space_on_a_button_ask_as_a_click_would(self):
        keys = self.tool("A", "browser_open", url=self.base + "/keys")["text"]
        # Enter on a button outside any form that deletes.
        pressing = self.later("A", "browser_press", key="Enter", ref=self.ref(keys, "删除"))
        request = self.requests("A")[0]
        self.assertIn("按回车", request["reason"])
        self.human("A", "answer", request=request["id"], decision="deny")
        self.assertEqual(pressing.result(30)["code"], "denied")
        # Space on a form's submit button.
        pressing = self.later("A", "browser_press", key="Space", ref=self.ref(keys, "提交"))
        request = self.requests("A")[0]
        self.assertIn("按空格", request["reason"])
        self.human("A", "answer", request=request["id"], decision="deny")
        self.assertEqual(pressing.result(30)["code"], "denied")
        page = self.tool("A", "browser_snapshot")
        self.assertIn("还在", page["text"])
        self.assertTrue(page["url"].endswith("/keys"), page)

    def test_a_click_by_text_hits_the_button_not_the_container_around_it(self):
        self.tool("A", "browser_open", url=self.base + "/panel")
        self.assertIn("点了", self.tool("A", "browser_click", text="展开详情")["text"])
        self.assertIn("展开了", self.tool("A", "browser_snapshot")["text"])

    def test_a_page_whose_script_never_yields_is_given_up_and_can_be_closed(self):
        self.assertTrue(self.tool("A", "browser_open", url=self.base + "/loop")["ok"])
        time.sleep(1.5)  # Its script loops from now on.
        started = time.monotonic()
        hung = self.tool("A", "browser_snapshot")
        self.assertEqual(hung["code"], "page_hung", hung)
        self.assertLess(time.monotonic() - started, SHORT["JS_SECONDS"] + 5)
        # The topic's lock went with the call: the next one is not ``busy`` behind it, and the page closes.
        self.assertEqual(self.tool("A", "browser_snapshot")["code"], "page_hung")
        self.assertTrue(self.tool("A", "browser_close")["ok"])
        self.assertEqual(self.call({"cmd": "pages"})["pages"], [])
        self.assertTrue(self.tool("A", "browser_open", url=self.base + "/")["ok"])

    def test_a_call_queued_behind_another_waits_once_the_owner_takes_over(self):
        self.tool("A", "browser_open", url=self.base + "/")
        busy = self.later("A", "browser_wait", text="不会出现的字", seconds=1.5)
        time.sleep(0.2)
        queued = self.later("A", "browser_click", text="普通按钮")  # Behind the wait, before the owner takes over.
        time.sleep(0.2)
        self.human("A", "takeover")
        self.assertEqual(busy.result(30)["code"], "wait_timeout")
        self.assertEqual(queued.result(30)["code"], "human_driving")
        self.human("A", "release")
        self.assertIn("还没点", self.tool("A", "browser_snapshot")["text"])

    def test_giving_the_profile_up_while_chromium_starts_closes_it_first(self):
        self.assertEqual(self.call({"cmd": "ping"})["browser"], "off")
        opening = self.later("A", "browser_open", url=self.base + "/")
        time.sleep(0.05)  # Chromium is starting.
        self.call({"cmd": "release", "hold": 5})
        opening.result(30)
        deadline = time.monotonic() + 5
        while self.chromiums() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.chromiums(), [])  # No Chromium on the profile once it is given up.
        fd = os.open(self.home / browser_client.PROFILE_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.call({"cmd": "resume"})

        # A call waiting on the owner hears at once that its page went.
        self.tool("A", "browser_open", url=self.base + "/")
        asking = self.later("A", "browser_ask_human", reason="请扫码登录")
        self.requests("A")
        started = time.monotonic()
        self.call({"cmd": "release", "hold": 1})
        refused = asking.result(30)
        self.assertEqual(refused["code"], "denied")
        self.assertIn("登录资料更新过", refused["text"])
        self.assertLess(time.monotonic() - started, SHORT["HOLD"])

    def test_frames_wait_for_acks(self):
        self.tool("A", "browser_open", url=self.base + "/")
        sock = browser_client.connect(self.home, {"cmd": "frames", "topic": "A", "quality": 50})
        self.addCleanup(sock.close)
        frames, lines = [], __import__("queue").Queue()
        reader = sock.makefile("r", encoding="utf-8")
        threading.Thread(target=lambda: [lines.put(json.loads(line)) for line in reader], daemon=True).start()

        def take(wait):
            with contextlib.suppress(Exception):
                while True:
                    frames.append(lines.get(timeout=wait))

        self.human("A", "takeover")
        for dy in (60, 60, 60, 60):  # Changes on the page while no frame is acked.
            self.human("A", "input", events=[{"type": "wheel", "x": 100, "y": 100, "dy": dy}])
            time.sleep(0.15)
        self.human("A", "release")
        self.tool("A", "browser_click", text="普通按钮")
        take(1.0)
        self.assertGreaterEqual(len(frames), 1)
        self.assertLessEqual(len(frames), browser_host.FRAMES_AHEAD)
        self.assertTrue(frames[0]["data"].startswith("/9j/"))  # A JPEG.
        for frame in frames:
            sock.sendall((json.dumps({"ack": frame["frame"]}) + "\n").encode())
        before = len(frames)
        self.tool("A", "browser_open", url=self.base + "/form")
        take(1.5)
        self.assertGreater(len(frames), before)
        sock.shutdown(socket.SHUT_WR)



@unittest.skipUnless(PYTHON and BROWSERS, "no Playwright with its browser here")
class WebTabTest(unittest.TestCase):
    def test_the_web_tab_both_ways_with_a_real_browser(self):
        """scripts/browser_live_check.py: a 网页签 in a headless browser of its own on the 直连实时通道 (frames acked, two on the
        way at most, none while the page stands still; takeover, a click on the picture, whole Chinese text, select all and copy
        back, giving back with a note, a 请人接手 answered; tickets reused, expired or from another origin refused), 看进度 through
        app/web/web_browser.py against a stand-in page, and the 请人接手提醒's picture and link."""
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "results.json"
            done = subprocess.run([sys.executable, "-B", str(REPO / "scripts" / "browser_live_check.py"), "--python", PYTHON,
                                   "--tmp", tmp, "--out", str(out)], capture_output=True, text=True, timeout=400)
            self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
            steps = json.loads(out.read_text())["steps"]
            self.assertGreaterEqual(len(steps), 25)
            self.assertTrue(all(step["ok"] for step in steps))


if __name__ == "__main__":
    unittest.main()
