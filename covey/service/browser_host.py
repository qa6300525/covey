"""The 常驻浏览器 (docs/browser.md): one long-lived process the Manager keeps running (service/manager.py ``ensure_browser``),
run as ``bin/covey_browser.py serve --home <data home>/web-browser`` under the interpreter that has Playwright. It alone
opens the login profile (``profile/``) while its Chromium runs, holding the profile's lock (core/browser_client.py
PROFILE_LOCK) for that long; an extension's one-shot reads go through it (``oneshot``) while it runs.

- Chromium (Playwright's headless shell) starts at the first call that needs it and closes BROWSER_IDLE seconds after the
  last page went; a crash of it loses the pages, and the next call starts it again.
- Each topic has a page of its own (``Session``), all sharing the profile's cookies; at most MAX_TOPICS at once (the
  least recently used free one goes for a new topic), each closed PAGE_IDLE seconds after its last use. Pages a topic's
  page opens (``window.open``) become its current page.
- Chromium goes out through the proxy of the service's environment (HTTPS_PROXY, NO_PROXY: ``wanted`` keeps them). A
  navigation that fails leaves Chromium's error page, blank in the headless shell: the topic hears which address failed
  (a redirect's target too) and why in words (``unreachable``), and the page is written over with the same (``explain``).
- Each page has a driver (core/browser_drive.py): the topic's Harness, the owner or nobody. A topic's calls run one at a
  time; a Harness call waits up to BUSY_WAIT seconds for the one before it and for the owner to give the page back, and
  then answers ``busy`` or ``human_driving``. Asking the owner (``ask_human``) and a click or key that changes data
  (``browser_drive.write_reason``) wait for the answer until HOLD seconds after the call began; a yes runs the action on
  the very element the owner was asked about (stamped ``data-covey-confirm``), never on another page.
- Starting and closing Chromium exclude each other (``starting``): the profile's lock is let go only once Chromium is
  closed, and is not taken while the profile is given up (``release``).
- ``state.json`` in the service directory says what each page shows and who drives it, rewritten at each change.

Commands come one JSON line each over the socket (0600, its directory 0700); every answer ends with a line carrying
``"done": true``:

    ping                                version, pid, browser state, pages
    tool {topic, name, args}            a browser tool of a topic (core/browser_mcp.py TOOLS)
    oneshot {url, wait_text, timeout, max_chars, shot_path, eval_js, stop_url, stop_text}
                                        open, read and close one page, for an extension's one-shot commands
    release {hold} / resume             close Chromium and give the profile up for up to ``hold`` seconds (a login being
                                        saved, a logout), then take it again
    pages                               every page: topic, address, title, driver, requests
    human {topic, action, ...}          the owner: takeover, release {note}, answer {request, decision, note}, input {events}
    ticket {topic, origins, ttl}        a ticket for one connection of the 直连实时通道 (service/browser_live.py) to the
                                        topic's page from one of ``origins``, for the Bridge to hand its web page; the
                                        topic's tickets asked for before it are revoked
    snap {topic, quality, width}        the topic's page now as one JPEG (base64), without taking the page: the picture
                                        of the card that asks the owner to take over
    frames {topic, quality, width}      the topic's page as JPEG frames (lines ``{"frame", "data", ...}``) until the client
                                        goes, or until the topic's page closes or another page (a new tab) becomes it
                                        (``ended``); the client acks each with a line ``{"ack": frame}``, at most
                                        FRAMES_AHEAD unacked; no frame while the page does not change
    watch                               a line with the pages at every change, until the client goes
    stop                                the service ends after answering

The 直连实时通道 (service/browser_live.py) listens on 127.0.0.1 in this process too: a 网页签 watches and drives a topic's page
over a WebSocket with a ticket from ``ticket``, through the same ``human`` actions.

asyncio and Playwright's async API; one event loop, so the pages' calls go on side by side.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import fcntl
import functools
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from covey.core import browser_client, browser_drive, browser_env
from covey.service import browser_live
from covey.core import env as cenv
from covey.core.browser_drive import APPROVE, CONFIRM, DENY, FREE, HANDOFF, HUMAN, Drive, clip
from covey.core.state import write_json

LOCK = "service.lock"
LOG = "service.log"
STATE = "state.json"
SHOTS = "shots"
MAX_TOPICS = 6
MAX_POPUPS = 3
ONESHOTS = 3
PAGE_IDLE = 900
BROWSER_IDLE = 600
BUSY_WAIT = 40
HOLD = 110  # From a call's start: what is left of the 145 s its client waits (core/browser_mcp.py CALL_SECONDS) runs a yes.
NAV_MS = 30000
ACTION_MS = 10000
SETTLE_MS = 3000
# A page's script runs on the page's one thread: one that never yields (a loop) leaves every call into the page (a script
# of ours, its title, a key) unanswered, Playwright's evaluate has no timeout of its own, and the topic's lock would stay
# taken. A call into the page gives up after JS_SECONDS; a tool call after CALL_MAX (under the 145 s its client waits,
# core/browser_mcp.py CALL_SECONDS); the owner's input after INPUT_MAX; a one-shot read ONESHOT_SLACK past its own timeout.
JS_SECONDS = 20
CALL_MAX = 140
INPUT_MAX = 60
ONESHOT_SLACK = 120
CLOSE_SECONDS = 10  # A page closed (a hung renderer too: the browser process ends it).
PROFILE_WAIT = 30
RELEASE_MAX = 600
SNAPSHOT_CHARS = 8000
SNAPSHOT_MAX = 20000
OPEN_CHARS = 4000
WAIT_MAX = 60
SHOT_KEEP = 86400
FRAMES_AHEAD = browser_live.FRAMES_AHEAD
SNAP_QUALITY = 70
EVENTS_MAX = 50  # The owner's input events in one ``input``.
TITLE_EVERY = 5  # Seconds between two changes of the view for a title alone (a page that ticks its title).
CACHE_BYTES = 200 * 1024 * 1024
CACHES = ("Default/Cache", "Default/Code Cache", "Default/GPUCache", "Default/Service Worker/CacheStorage",
          "GrShaderCache", "GraphiteDawnCache", "ShaderCache")
VIEWPORT = {"width": 1280, "height": 800}
USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/141.0.0.0 Safari/537.36")
SCHEMES = ("http://", "https://")
ERROR_PAGE = "chrome-error://"  # Where a page whose navigation failed is.
# A failed navigation's net error (Playwright's ``request.failure``) in words, for the topic and for the owner watching
# the 网页签. Through the proxy the common one is the proxy not reaching the site: the browser is not at fault, and
# trying again does not help, which the Harness is better told than left to guess.
NET_ERRORS = {
    "ERR_TUNNEL_CONNECTION_FAILED": "浏览器经代理上网，代理没连通这个网站（被代理拒绝或超时）；浏览器本身没问题，重试多半也一样",
    "ERR_PROXY_CONNECTION_FAILED": "连不上本机设置的代理服务器",
    "ERR_NAME_NOT_RESOLVED": "域名解析不出来",
    "ERR_CONNECTION_REFUSED": "对方拒绝了连接",
    "ERR_CONNECTION_CLOSED": "连接被对方或中途的网络断开了",
    "ERR_CONNECTION_RESET": "连接被对方或中途的网络重置了",
    "ERR_CONNECTION_TIMED_OUT": "连接超时",
    "ERR_TIMED_OUT": "连接超时",
    "ERR_ADDRESS_UNREACHABLE": "这台机器到不了这个地址",
    "ERR_INTERNET_DISCONNECTED": "这台机器没有网络",
    "ERR_SSL_PROTOCOL_ERROR": "加密连接没建立起来",
}
ERROR_HTML = """<!doctype html><meta charset="utf-8"><title>打不开 {host}</title>
<body style="font:15px/1.7 system-ui,sans-serif;color:#222;max-width:640px;margin:14vh auto;padding:0 28px">
<h1 style="font-size:22px;font-weight:600;margin:0 0 12px">打不开 {host}</h1>
<p style="margin:0 0 8px">{reason}</p>
<p style="margin:0 0 28px;color:#777;word-break:break-all">{url}</p>
<p style="color:#999;font-size:13px">这一页是常驻浏览器写的说明，网站本身没有打开。</p>"""
# ``version``: the files of a release a Manager of any release hashes to tell whether the service runs that release's code
# (service/manager.py ``ensure_browser``). Never changed: a deploy does not replace the Manager, which hashes a new release with
# the list of the code it started with; a longer list here reads as other code to every older Manager, which then replaces the
# service again and again. Files added since are in CODE_SOURCES (``code``), which the Managers that know it compare instead.
SOURCES = ("service/browser_host.py", "core/browser_drive.py", "core/browser_client.py")
CODE_SOURCES = SOURCES + ("service/browser_live.py",)
# What the service's process gets of a service's environment (``wanted``): where things are, the proxies, the locale.
BROWSER_ENV_KEYS = frozenset({"PATH", "HOME", "USER", "LANG", "LC_ALL", "TZ", "COVEY_DATA_HOME", browser_env.PYTHON_ENV,
                              browser_env.EXECUTABLE, "PLAYWRIGHT_BROWSERS_PATH", "LD_LIBRARY_PATH", "NO_PROXY", "no_proxy",
                              browser_live.PORT_ENV})
RELEASE = Path(__file__).resolve().parents[2]  # The release (checkout) this code is in.
ENTRY = Path("bin") / "covey_browser.py"

# Numbers what can be clicked or typed into (data-covey-ref) and lists the page as lines: headings, text, and
# ``[n] role "name"`` for those. Hidden parts are skipped; past ``limit`` characters the rest is counted, not listed.
SNAPSHOT_JS = r"""(limit) => {
  const PICK = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=checkbox],' +
    '[role=radio],[role=tab],[role=menuitem],[role=option],[role=switch],[role=combobox],[role=textbox],[role=searchbox],' +
    '[contenteditable=""],[contenteditable=true],[onclick]';
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'HEAD']);
  document.querySelectorAll('[data-covey-ref]').forEach(e => e.removeAttribute('data-covey-ref'));
  const clean = t => (t || '').replace(/\s+/g, ' ').trim();
  const cut = (t, n) => t.length > n ? t.slice(0, n) + '…' : t;
  const lines = []; let size = 0, more = 0, n = 0, text = '';
  const push = line => { if (size + line.length > limit) { more++; return false; } lines.push(line); size += line.length + 1; return true; };
  const flush = () => { if (text) { push(cut(text, 300)); text = ''; } };
  const shown = el => { const s = getComputedStyle(el); if (s.display === 'none' || s.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect(); return r.width > 0 || r.height > 0 || s.display === 'contents'; };
  const nameOf = el => {
    const by = el.getAttribute('aria-labelledby');
    const labelled = by ? by.split(/\s+/).map(id => (document.getElementById(id) || {}).innerText || '').join(' ') : '';
    const label = el.labels && el.labels.length ? el.labels[0].innerText : '';
    return cut(clean(el.getAttribute('aria-label') || labelled || label || el.getAttribute('alt') || el.getAttribute('title') ||
      el.getAttribute('placeholder') || el.innerText || (el.type === 'submit' || el.type === 'button' ? el.value : '') || ''), 80);
  };
  const roleOf = el => el.getAttribute('role') || ({A: 'link', BUTTON: 'button', SELECT: 'select', TEXTAREA: 'textbox',
    SUMMARY: 'button'})[el.tagName] || (el.tagName === 'INPUT' ? (['checkbox', 'radio', 'submit', 'button'].includes(el.type) ?
    (el.type === 'submit' ? 'button' : el.type) : 'textbox') : (el.isContentEditable ? 'textbox' : 'clickable'));
  const walk = node => {
    for (const child of node.childNodes) {
      if (more) return;
      if (child.nodeType === 3) { const t = clean(child.textContent); if (t) text += (text ? ' ' : '') + t; continue; }
      if (child.nodeType !== 1 || SKIP.has(child.tagName.toUpperCase()) || !shown(child)) continue;
      if (child.matches(PICK)) {
        flush(); n += 1;
        const role = roleOf(child), name = nameOf(child);
        let extra = '';
        if (child.tagName === 'INPUT' || child.tagName === 'TEXTAREA') extra = child.type === 'password' ? ' 值=***' : (child.value ? ' 值=' + JSON.stringify(cut(child.value, 60)) : '');
        if (child.tagName === 'SELECT') extra = ' 选中=' + JSON.stringify(cut(clean((child.selectedOptions[0] || {}).text), 40));
        if (child.checked) extra += ' 已勾选';
        if (child.disabled) extra += ' 不可用';
        if (child.tagName === 'A' && child.href && !child.href.startsWith('javascript:')) extra += ' → ' + cut(child.href, 100);
        if (push(`[${n}] ${role} ${JSON.stringify(name)}${extra}`)) child.setAttribute('data-covey-ref', String(n));
        continue;
      }
      if (/^H[1-6]$/.test(child.tagName)) { flush(); push('#'.repeat(+child.tagName[1]) + ' ' + cut(clean(child.innerText), 200)); continue; }
      const block = !getComputedStyle(child).display.startsWith('inline');
      if (block) flush();
      walk(child);
      if (block) flush();
    }
  };
  if (document.body) walk(document.body);
  flush();
  return {lines, more, frames: document.querySelectorAll('iframe').length};
}"""
# What the owner should know of an element before a click or Enter changes data (browser_drive.write_reason).
TARGET_JS = r"""(el) => { el = el || document.activeElement || document.body;
  const clean = t => (t || '').replace(/\s+/g, ' ').trim();
  return {tag: el.tagName.toLowerCase(), type: (el.getAttribute('type') || '').toLowerCase(), role: el.getAttribute('role') || '',
    name: clean(el.getAttribute('aria-label') || el.innerText || el.value || el.getAttribute('placeholder') || el.getAttribute('title') || '').slice(0, 80),
    in_form: !!el.closest('form'), editable: !!(el.isContentEditable || el.tagName === 'TEXTAREA' || el.tagName === 'INPUT'),
    hint: el.getAttribute('enterkeyhint') || ''}; }"""
# Finds the element to click whose name holds ``text`` and numbers it, for a click by text: of the visible ones, those
# holding no other one (a container's innerText holds its buttons' words: a page wrapped in role=main would be clicked in
# its middle, and judged by all its words), the first that can be clicked (SNAPSHOT_JS's PICK and the other roles one
# clicks) before the first other.
FIND_JS = r"""(text) => { const want = text.toLowerCase();
  const all = document.querySelectorAll('a[href],button,input,select,textarea,summary,[role],[onclick],[contenteditable=true]');
  const hits = [];
  for (const el of all) { const r = el.getBoundingClientRect(); if (!r.width || !r.height) continue;
    const name = (el.getAttribute('aria-label') || el.innerText || el.value || el.getAttribute('placeholder') || el.getAttribute('title') || '').toLowerCase();
    if (name.includes(want)) hits.push(el); }
  const inner = hits.filter(el => !hits.some(other => other !== el && el.contains(other)));
  const CLICKS = 'a[href],button,input,select,textarea,summary,[onclick],[contenteditable=true],[role=button],[role=link],' +
    '[role=checkbox],[role=radio],[role=tab],[role=menuitem],[role=menuitemcheckbox],[role=menuitemradio],[role=option],' +
    '[role=switch],[role=combobox],[role=textbox],[role=searchbox],[role=treeitem],[role=gridcell]';
  const el = inner.find(each => each.matches(CLICKS)) || inner[0];
  if (!el) return '';
  const ref = 't' + Math.random().toString(36).slice(2, 8); el.setAttribute('data-covey-ref', ref); return ref; }"""
BODY_TEXT = "document.body ? document.body.innerText : ''"
# Marks the element a confirm request is about (or the focused one, for a key), so a yes acts on it and on nothing else.
STAMP_JS = "([el, id]) => (el || document.activeElement || document.body).setAttribute('data-covey-confirm', id)"
# What is selected: in the focused input or text area (whose selection getSelection() leaves out), else on the page.
SELECTED_JS = r"""() => { const el = document.activeElement;
  if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && typeof el.selectionStart === 'number')
    return el.value.slice(el.selectionStart, el.selectionEnd);
  return String(getSelection() || ''); }"""
EDITS = ("selectAll", "undo", "redo", "delete")  # The page's own edit commands (``cmd`` events); copy and cut read the selection.


@functools.lru_cache(maxsize=8)
def code_version(release: Path = RELEASE, sources: tuple = SOURCES) -> str:
    """What the service's code is in ``release`` (this one by default): a release's files never change."""
    root, digest = Path(release) / "covey", hashlib.sha256()
    for name in sources:
        digest.update(name.encode() + b"\0" + (root / name).read_bytes())
    return digest.hexdigest()[:12]


def runs_other_code(answer: dict, release: Path) -> bool:
    """Whether the service that gave ``answer`` (its ``ping``) runs other code than ``release``'s: by ``code`` (all its files)
    when it says one, by ``version`` (SOURCES) when it is a service from before ``code``."""
    if answer.get("code"):
        return answer["code"] != code_version(release, CODE_SOURCES)
    return answer.get("version") != code_version(release)


def log(text: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}", file=sys.stderr, flush=True)


class Failure(Exception):
    """A tool call that cannot go on, as the Harness reads it: ``code`` for its program, the message for the model."""

    def __init__(self, message: str, code: str = "failed"):
        super().__init__(message)
        self.code = code


HUNG = "网页 {seconds} 秒没有响应（页面脚本可能卡死了），这一步没有做完；可以 browser_close 关掉后重新打开"


async def within(awaitable, seconds: float | None = None):
    """``awaitable``, a call into a page (its script, its title, a key, input), given up after ``seconds`` (JS_SECONDS)."""
    seconds = JS_SECONDS if seconds is None else seconds
    try:
        return await asyncio.wait_for(awaitable, seconds)
    except asyncio.TimeoutError:
        raise Failure(HUNG.format(seconds=round(seconds)), "page_hung") from None


async def glance(awaitable, seconds: float):
    """``awaitable``'s result, or TimeoutError past ``seconds`` with the call left to end on its own rather than cancelled:
    Playwright waits for the page's answer with ``asyncio.wait``, which does not pass a cancel on, so a cancelled call's
    answer that comes later as an error (``Execution context was destroyed`` once a navigation ends) is logged as a Future
    exception never retrieved. For a read nothing else waits on (the title ``Host.look`` asks for every second)."""
    task = asyncio.ensure_future(awaitable)
    task.add_done_callback(lambda ended: ended.cancelled() or ended.exception())
    done, _ = await asyncio.wait({task}, timeout=seconds)
    if not done:
        raise asyncio.TimeoutError
    return task.result()


def net_reason(error: str) -> str:
    """A failed load's ``net::ERR_…`` in words, the code kept after them (what to search for or tell an admin)."""
    code = error.removeprefix("net::")
    words = NET_ERRORS.get(code) or ("网站证书没通过校验" if code.startswith("ERR_CERT_") else "")
    return f"{words}（{error}）" if words else error or "原因不明"


def unreachable(url: str, failed: tuple[str, str] | None, exc: Exception) -> str:
    """What the topic hears when ``url`` did not open: the address that failed (a redirect's target too) and why; with no
    failed request seen (an aborted navigation), Playwright's first line, not its call log."""
    if failed is None:
        return f"打不开 {url}：{clip((str(exc).splitlines() or [type(exc).__name__])[0], 300)}"
    target, reason = failed
    hop = "" if target.rstrip("/") == url.rstrip("/") else f"（{url} 跳转到了这里）"
    return f"打不开 {target}{hop}：{reason}"


class Session:
    """One topic's pages (the last is the current one), driver and recent use."""

    def __init__(self, topic: str):
        self.topic = topic
        self.pages: list = []
        self.drive = Drive()
        self.used = time.monotonic()
        self.lock = asyncio.Lock()  # The topic's calls run one after the other (a model's parallel calls).
        # What acts on the page, one at a time: a Harness call once it drives it (``driving``), a batch of the owner's
        # input. Not ``lock``: a Harness call waiting for the owner to give the page back holds that one while it waits.
        self.acting = asyncio.Lock()
        self.changed = asyncio.Condition()
        self.url, self.title = "", ""  # The current page's as ``tend`` last saw them: a move is a change of the view.
        self.titled = 0.0  # When the title alone last changed the view.
        # Page -> (address, reason) of its main frame's last navigation that failed, until one goes through: what the
        # topic hears (``Tools.t_open``) and what the error page says (``Host.explain``).
        self.failed: dict = {}

    @property
    def page(self):
        return self.pages[-1] if self.pages else None

    async def bump(self) -> None:
        async with self.changed:
            self.changed.notify_all()


class Host:
    """The service's state: the profile lock, Chromium and its pages, the topics' sessions."""

    def __init__(self, home: Path):
        self.home = Path(home)
        self.folder = browser_client.service_dir(self.home)
        self.profile = self.home / browser_client.PROFILE
        self.playwright = None
        self.context = None
        self.profile_fd = None
        self.starting = asyncio.Lock()  # Starting and closing Chromium, one at a time.
        self.opening = asyncio.Lock()  # A topic's new page: the page limit counted once at a time.
        self.closing = False
        self.sessions: dict[str, Session] = {}
        self.lost: dict[str, str] = {}  # Topic -> why its page went, told at its next call.
        self.oneshots = asyncio.Semaphore(ONESHOTS)
        self.running_oneshots = 0
        self.idle_since = time.monotonic()
        # The profile given up (``release``): lease -> until when. Each ``resume`` ends its own lease (the oldest for a client
        # that names none), so one program's resume never takes the profile back from under another's hold.
        self.holds: dict[str, float] = {}
        self.tend_said = ("", 0.0)  # The last error ``tend`` logged and when: the same one again only a minute later.
        self.stopping = asyncio.Event()
        self.version = 0  # Bumped at every change the pages' view shows.
        self.written = -1
        self.changes = asyncio.Condition()
        self.live = None  # The 直连实时通道 (browser_live.LiveServer) once it listens or failed to.

    # The profile and Chromium --------------------------------------------------------------

    @property
    def held_until(self) -> float:
        """When the profile is taken back: the end of the latest hold neither over nor resumed; 0.0 with none."""
        now = time.monotonic()
        for lease, until in list(self.holds.items()):
            if until <= now:
                del self.holds[lease]
        return max(self.holds.values(), default=0.0)

    def hold(self, seconds: float) -> str:
        """Give the profile up for ``seconds``: the lease ``resume`` ends."""
        lease = secrets.token_hex(6)
        self.holds[lease] = time.monotonic() + seconds
        return lease

    def resume(self, lease: str = "") -> bool:
        """End the hold ``lease`` (the oldest still on when '': a client from before leases); whether there was one."""
        if not lease:
            now = time.monotonic()
            lease = next((each for each, until in self.holds.items() if until > now), "")
        return self.holds.pop(lease, None) is not None

    def browser_state(self) -> str:
        if self.held_until > time.monotonic():
            return "held"
        return "on" if self.context is not None else "off"

    async def changed(self) -> None:
        self.version += 1
        async with self.changes:
            self.changes.notify_all()

    async def take_profile(self) -> None:
        """Hold the profile's lock, waiting up to PROFILE_WAIT seconds for a one-shot command or a login being saved."""
        self.home.mkdir(parents=True, exist_ok=True)
        os.chmod(self.home, 0o700)
        # The file itself, never a host-local lock root's copy (core/file_lock.py open_lock): the extension's one-shot
        # commands flock this very file, and a lock on another file keeps nobody out.
        fd = os.open(self.home / browser_client.PROFILE_LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        deadline = time.monotonic() + PROFILE_WAIT
        while True:
            if self.held_until > time.monotonic():  # Given up while this waited: a login is being saved.
                os.close(fd)
                raise Failure("登录资料正在更新（扫码登录或退出登录），稍后再试", "profile_held")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    os.close(fd)
                    raise Failure("登录资料正被别的程序占用（多半在扫码登录或单次读网页），稍后再试", "profile_busy") from None
                await asyncio.sleep(0.5)
        self.profile_fd = fd

    def drop_profile(self) -> None:
        if self.profile_fd is not None:
            os.close(self.profile_fd)  # Closing the descriptor ends the flock.
            self.profile_fd = None

    async def held_off(self) -> None:
        """Wait for the profile to be given back (``resume``, or its hold running out) when that is due within BUSY_WAIT
        seconds; Failure ``profile_held`` when it is not. Waits holding no lock: ``release``, ``resume`` and ``stop`` go on."""
        deadline = time.monotonic() + BUSY_WAIT
        while True:
            now = time.monotonic()
            wait = self.held_until - now
            if wait <= 0:
                return
            if wait > deadline - now:
                raise Failure("登录资料正在更新（扫码登录或退出登录），稍后再试", "profile_held")
            async with self.changes:  # ``resume`` says it is a change.
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self.changes.wait(), wait)

    async def browser(self):
        """The running Chromium's context, started when there is none (not while the profile is given up)."""
        if self.context is not None:
            return self.context
        await self.held_off()
        async with self.starting:
            if self.context is not None:
                return self.context
            await self.take_profile()  # Given up again since: ``profile_held``.
            try:
                started = time.monotonic()
                if self.playwright is None:
                    from playwright.async_api import async_playwright
                    self.playwright = await async_playwright().start()
                self.profile.mkdir(parents=True, exist_ok=True)
                os.chmod(self.profile, 0o700)
                for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):  # Left by a Chromium that died.
                    with contextlib.suppress(OSError):
                        (self.profile / name).unlink()
                executable = cenv.get(browser_env.EXECUTABLE, "")
                self.context = await self.playwright.chromium.launch_persistent_context(
                    str(self.profile), headless=True, viewport=VIEWPORT, locale="zh-CN", timezone_id="Asia/Shanghai",
                    user_agent=USER_AGENT, args=["--disable-blink-features=AutomationControlled", "--disable-dev-shm-usage"],
                    **({"executable_path": executable} if executable and Path(executable).is_file() else {}))
            except BaseException:
                self.drop_profile()
                raise
            self.context.on("page", self.on_page)
            self.context.on("close", self.on_context_close)
            for page in list(self.context.pages):  # The blank tab a persistent context opens with.
                await page.close()
            self.idle_since = time.monotonic()  # Not closed as idle before the page it was started for opens.
            log(f"chromium started in {time.monotonic() - started:.1f}s")
            await self.changed()
            return self.context

    async def close_browser(self, why: str) -> int:
        """Close Chromium and give the profile up once it is closed (never while it starts or closes); the topics whose
        pages went hear ``why`` at their next call, and their calls waiting on the owner hear it now."""
        async with self.starting:
            count = sum(len(session.pages) for session in self.sessions.values())
            self.drop_sessions(list(self.sessions), why)
            context, self.context = self.context, None
            if context is not None:
                self.closing = True
                try:
                    await context.close()
                except Exception as exc:  # noqa: BLE001 - it may be gone already; the profile is given up all the same
                    log(f"chromium close: {type(exc).__name__}: {clip(exc, 300)}")
                finally:
                    self.closing = False
            with contextlib.suppress(OSError):
                prune_caches(self.profile)  # Under the lock: another program's Chromium may be using them right after.
            self.drop_profile()
        log(f"chromium closed ({why}), {count} pages")
        await self.changed()
        return count

    def drop_sessions(self, topics, why: str) -> None:
        """The sessions of ``topics`` gone (their pages closed or closing): ``why`` kept for their next call, the requests
        waiting on the owner refused, their waiters woken. The change count only grows: a gone session's adds to the host's."""
        for topic in topics:
            session = self.sessions.pop(topic, None)
            if session is None:
                continue
            if why:
                self.lost[topic] = why
            session.drive.refuse_all(why or "页面已关闭")
            self.version += session.drive.version + 1
            asyncio.ensure_future(session.bump())

    def on_context_close(self, _context) -> None:
        if self.closing or self.context is None:
            return
        log("chromium went away")
        self.drop_sessions(list(self.sessions), "浏览器意外退出过，之前的网页没了")
        self.context = None
        self.drop_profile()
        asyncio.ensure_future(self.changed())

    def on_page(self, page) -> None:
        asyncio.ensure_future(self.adopt(page))

    async def adopt(self, page) -> None:
        """A page a topic's page opened (``window.open``, a link to a new tab) becomes that topic's current page."""
        try:
            opener = await page.opener()
        except Exception:  # noqa: BLE001 - closed already
            return
        if opener is None:
            return  # One the service opened itself.
        for session in self.sessions.values():
            if opener in session.pages:
                session.pages.append(page)
                self.watch(session, page)
                while len(session.pages) > MAX_POPUPS + 1:
                    await session.pages.pop(0).close()
                session.drive.version += 1
                await self.changed()
                return
        with contextlib.suppress(Exception):
            await page.close()  # Opened by a one-shot read's page or a page closed since: nobody would ever close it.

    def watch(self, session: Session, page) -> None:
        """``page``, one of ``session``'s: its close and its main frame's failed navigations followed."""
        page.on("close", functools.partial(self.on_page_close, session))
        page.on("requestfailed", functools.partial(self.on_request_failed, session, page))
        page.on("framenavigated", functools.partial(self.on_navigated, session, page))

    def on_page_close(self, session: Session, page) -> None:
        session.failed.pop(page, None)
        if page in session.pages:
            session.pages.remove(page)
            asyncio.ensure_future(self.changed())

    @staticmethod
    def on_request_failed(session: Session, page, request) -> None:
        # Comes before the navigation's own error (``goto`` raising) and before the error page commits.
        if request.is_navigation_request() and request.frame == page.main_frame:
            session.failed[page] = (request.url, net_reason(request.failure or ""))

    def on_navigated(self, session: Session, page, frame) -> None:
        if frame != page.main_frame:
            return
        if not frame.url.startswith(ERROR_PAGE):
            session.failed.pop(page, None)
        elif page in session.failed:
            asyncio.ensure_future(self.explain(session, page))

    async def explain(self, session: Session, page) -> None:
        """The headless shell draws Chromium's error page blank: written over with the address that failed and why, for
        the owner watching the 网页签 and the topic's next read. After the call or the owner's input acting on the page
        (``acting``), and only if the page still shows that error. Writing it is no navigation: no ``framenavigated``."""
        async with session.acting:
            failed = session.failed.get(page)
            if failed is None or page.is_closed() or not page.url.startswith(ERROR_PAGE):
                return
            url, reason = failed
            body = ERROR_HTML.format(host=html.escape(urlsplit(url).hostname or url), reason=html.escape(reason),
                                     url=html.escape(url))
            try:
                await within(page.set_content(body))
            except Exception as exc:  # noqa: BLE001 - the page moved on or closed meanwhile; nothing waits on this
                log(f"topic {session.topic[:12]}: error page not written: {type(exc).__name__}: {clip(exc, 200)}")

    # Topics ----------------------------------------------------------------------------------

    async def session(self, topic: str, create: bool = False) -> Session:
        found = self.sessions.get(topic)
        if found is not None and found.page is not None:
            return found
        if not create:
            why = self.lost.pop(topic, "")
            raise Failure(f"{why}，先用 browser_open 重新打开" if why else "这个话题还没有打开的网页，先用 browser_open 打开", "no_page")
        async with self.opening:
            found = self.sessions.get(topic)
            if found is not None and found.page is not None:
                return found  # Opened by a call of the topic that went first.
            if found is None and len(self.sessions) >= MAX_TOPICS:
                # Only a page nobody is on: not the owner's, not one waiting for their answer, not one a call runs on.
                free = [s for s in self.sessions.values() if s.drive.state == FREE and not s.drive.pending()
                        and not s.lock.locked()]
                if not free:
                    raise Failure(f"同时打开的网页已经有 {MAX_TOPICS} 个，而且都在用；等别的话题用完再试", "too_many_pages")
                oldest = min(free, key=lambda s: s.used)
                await self.close_session(oldest.topic, "别的话题要开网页，这个话题闲置最久的网页被关掉了")
            context = await self.browser()
            page = await context.new_page()
            session = self.sessions.setdefault(topic, Session(topic))
            session.pages.append(page)
            self.watch(session, page)
            self.lost.pop(topic, None)
        await self.changed()
        return session

    async def close_session(self, topic: str, why: str = "") -> None:
        session = self.sessions.get(topic)
        if session is None:
            return
        self.drop_sessions([topic], why)
        for page in list(session.pages):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(page.close(), CLOSE_SECONDS)
        await self.changed()

    # Housekeeping ----------------------------------------------------------------------------

    async def tend(self) -> None:
        """Every second: drivers' time (leases, the owner idle), idle pages and Chromium closed, the state file. A round
        that fails (network storage that errs for a moment, a page gone mid-round) is logged and the next goes on: the
        leases, the owner's time and the idle closing stop with this loop."""
        while not self.stopping.is_set():
            try:
                await self.tend_once()
            except Exception as exc:  # noqa: BLE001 - logged; the next round goes on
                said, now = f"{type(exc).__name__}: {clip(exc, 300)}", time.monotonic()
                if said != self.tend_said[0] or now - self.tend_said[1] >= 60:
                    log(f"tend: {said}")
                    self.tend_said = (said, now)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.stopping.wait(), 1)

    async def tend_once(self) -> None:
        now = time.monotonic()
        for session in list(self.sessions.values()):
            await self.look(session)
            event = session.drive.tick()
            if event:
                log(f"topic {session.topic[:12]}: {event}")
                await session.bump()
                await self.changed()
            if (now - session.used > PAGE_IDLE and session.drive.state != HUMAN and not session.drive.pending()
                    and not session.lock.locked() and self.sessions.get(session.topic) is session):
                await self.close_session(session.topic, f"网页闲置超过 {PAGE_IDLE // 60} 分钟被关掉了")
        busy = self.sessions or self.running_oneshots
        if busy:
            self.idle_since = now
        elif self.context is not None and now - self.idle_since > BROWSER_IDLE:
            await self.close_browser("浏览器闲置关掉过")
        if self.written != self.version + sum(s.drive.version for s in self.sessions.values()):
            self.write_state()

    async def look(self, session: Session) -> None:
        """The current page's address and title: a change bumps the view (a link followed, a page that set its title)."""
        page = session.page
        if page is None:
            return
        title = session.title
        with contextlib.suppress(Exception):  # A page between documents, or closing.
            title = await glance(page.title(), 1)
        moved = page.url != session.url
        if moved or (title != session.title and time.monotonic() - session.titled >= TITLE_EVERY):
            session.url, session.title, session.titled = page.url, title, time.monotonic()
            await self.changed()

    def view(self) -> dict:
        rows = []
        for session in self.sessions.values():
            page = session.page
            rows.append({"topic": session.topic, "url": page.url if page else "", "title": session.title, "pages": len(session.pages),
                         "idle": round(time.monotonic() - session.used), "drive": session.drive.view()})
        return {"pid": os.getpid(), "version": code_version(), "code": code_version(sources=CODE_SOURCES),
                "browser": self.browser_state(), "pages": rows,
                "oneshots": self.running_oneshots, "at": time.time(),
                "live": self.live.view() if self.live is not None else {"port": 0, "on": False}}

    def write_state(self) -> None:
        self.written = self.version + sum(s.drive.version for s in self.sessions.values())
        try:
            write_json(self.folder / STATE, self.view(), ensure_ascii=False)
        except OSError as exc:
            log(f"state not written: {exc}")
        cutoff = time.time() - SHOT_KEEP
        shots = self.folder / SHOTS
        try:
            found = [*shots.glob("*.png"), *shots.glob("*.jpg")] if shots.is_dir() else ()
        except OSError as exc:  # The folder unreadable for a moment: swept at the next change.
            log(f"shots not swept: {exc}")
            found = ()
        for shot in found:
            with contextlib.suppress(OSError):
                if shot.stat().st_mtime < cutoff:
                    shot.unlink()


def prune_caches(profile: Path, cap: int = CACHE_BYTES) -> int:
    """Past ``cap`` bytes of rebuildable caches, remove them (never cookies or storage); bytes removed."""
    found = []
    for name in CACHES:
        folder = profile / name
        if folder.is_dir() and not folder.is_symlink():
            size = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file() and not path.is_symlink())
            found.append((folder, size))
    total = sum(size for _, size in found)
    if total < cap:
        return 0
    for folder, _ in found:
        shutil.rmtree(folder, ignore_errors=True)
    return total


def check_url(url: str) -> str:
    url = str(url or "").strip()
    if not url.startswith(SCHEMES) or any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise Failure("网址要以 http:// 或 https:// 开头，不能有空白", "bad_url")
    return url


def number(args: dict, key: str, default: float, low: float, high: float) -> float:
    value = args.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Failure(f"{key} 要是数字", "bad_args")
    return max(low, min(high, float(value)))


class Tools:
    """The browser tools of the topics (core/browser_mcp.py TOOLS) on ``host``."""

    def __init__(self, host: Host):
        self.host = host

    async def call(self, topic: str, name: str, args: dict) -> dict:
        handler = getattr(self, "t_" + name.removeprefix("browser_"), None)
        if not topic or handler is None or not name.startswith("browser_"):
            return {"ok": False, "code": "bad_args", "text": f"没有这个浏览器工具：{name}"}
        try:
            # Cancelled past CALL_MAX: ``driving`` lets the page and the topic's lock go on the way out.
            result = await within(handler(topic, args), CALL_MAX)
        except Failure as exc:
            if exc.code == "page_hung":
                log(f"tool {name} topic {topic[:12]}: {exc}")
            result = {"ok": False, "code": exc.code, "text": str(exc)}
        except Exception as exc:  # noqa: BLE001 - the model hears what went wrong; the service goes on
            log(f"tool {name} topic {topic[:12]}: {type(exc).__name__}: {clip(exc, 300)}")
            result = {"ok": False, "code": "browser_error", "text": f"浏览器操作出错：{clip(exc, 400)}"}
        session = self.host.sessions.get(topic)
        note = session.drive.take_note() if session is not None else ""
        if note:  # The owner gave the page back with words and no handoff took them.
            result["text"] = f"用户交还页面时说：{note}\n" + str(result.get("text") or "")
        return result

    # Holding the page ----------------------------------------------------------------------------

    def still_open(self, session: Session) -> None:
        """Failure ``no_page`` once the topic's session went, or its every page closed (one that ran ``window.close()``)."""
        if self.host.sessions.get(session.topic) is not session or session.page is None:
            raise Failure(f"{self.host.lost.get(session.topic) or '页面已经关掉了'}，先用 browser_open 重新打开", "no_page")

    @contextlib.asynccontextmanager
    async def driving(self, session: Session):
        """The topic's Harness drives the page for one call: after the topic's call before it (``busy``), and with the
        owner not driving, looked at once this call's turn has come (``human_driving``)."""
        deadline = time.monotonic() + BUSY_WAIT
        try:
            await asyncio.wait_for(session.lock.acquire(), BUSY_WAIT)
        except asyncio.TimeoutError:
            raise Failure(f"这个话题上一步浏览器操作 {BUSY_WAIT} 秒还没做完；等它做完再试", "busy") from None
        try:
            async with session.changed:
                while True:
                    self.still_open(session)
                    if session.drive.harness_take():
                        break
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise Failure("用户正在操作这个页面，还没交还给你；等一会儿再试，或用 browser_ask_human 说明你在等什么",
                                      "human_driving")
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(session.changed.wait(), left)
            try:
                await self.host.changed()
                async with session.acting:  # A batch of the owner's input sent before they gave the page back ends first.
                    self.still_open(session)
                    yield session.page
            finally:
                session.used = time.monotonic()
                session.drive.harness_done()
        finally:
            session.lock.release()

    async def settled(self, session: Session, request, started: float) -> dict:
        """Wait for ``request``'s answer until HOLD seconds after the call began (``started``): its decision and note."""
        deadline = started + HOLD
        async with session.changed:
            while not request.decision:
                left = deadline - time.monotonic()
                if left <= 0 or self.host.sessions.get(session.topic) is not session:
                    break
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(session.changed.wait(), left)
        return {"decision": request.decision, "note": request.note}

    async def held(self, session: Session, request, started: float) -> dict:
        """A request's outcome as the Harness reads it; a confirm request approved runs its held action, once: the one
        call that claims it (two waiting on it never both act), and only once the owner no longer drives the page."""
        got = await self.settled(session, request, started)
        waiting = {"ok": False, "code": "waiting", "data": {"request": request.id}}
        if not got["decision"]:
            what = "确认" if request.kind == CONFIRM else "接手"
            return {**waiting, "text": f"还在等用户{what}（请求 {request.id}）。别重复操作，接着调 browser_ask_human 带上 request={request.id} 继续等。"}
        if request.kind == CONFIRM and got["decision"] == APPROVE and session.drive.state == HUMAN:
            return {**waiting, "text": f"用户同意了，但页面还在用户手里；等用户交还后带 request={request.id} 再调 browser_ask_human，那时再做这一步。"}
        if not session.drive.claim(request.id):
            return {"ok": False, "code": "settled", "text": f"请求 {request.id} 已经由另一次调用处理过了，别重复操作"}
        note = f"用户附言：{got['note']}" if got["note"] else "用户没有附言"
        if got["decision"] == DENY:
            return {"ok": False, "code": "denied", "text": f"用户没有同意（{request.reason}）。{note}"}
        if request.kind == HANDOFF:
            return {"ok": True, "text": f"用户处理完了，页面交还给你。{note}", "data": {"note": got["note"]}}
        done = await self.call(session.topic, request.action["name"], {**request.action["args"], "_confirmed": request})
        done["text"] = f"用户同意了（{request.reason}）。{note}\n" + str(done.get("text") or "")
        return done

    async def confirmed(self, session: Session, page, name: str, args: dict, kind: str, target):
        """None when the action may go on (it does not change data, or the owner said yes to it); else the confirm
        request put on the page, the element it is about stamped and the page and address kept."""
        if args.get("_confirmed") is not None:
            return None
        reason = browser_drive.write_reason(kind, await within(page.evaluate(TARGET_JS, target)))
        if not reason:
            return None
        clean = {key: value for key, value in args.items() if not key.startswith("_")}
        request = session.drive.ask(CONFIRM, reason, {"name": name, "args": clean, "page": page, "url": page.url})
        await within(page.evaluate(STAMP_JS, [target, request.id]))
        log(f"topic {session.topic[:12]}: confirm {request.id} {reason}")
        await self.host.changed()
        return request

    async def element(self, page, args: dict):
        request = args.get("_confirmed")
        if request is not None:  # The owner said yes to one element: that one, on the page and address they saw.
            if page is not request.action["page"] or page.url != request.action["url"]:
                raise Failure("用户同意时的页面已经变了（换了标签页或地址），这一步没有做；重新 browser_snapshot 后再操作",
                              "page_changed")
            locator = page.locator(f'[data-covey-confirm="{request.id}"]').first
            if await within(locator.count()) == 0:
                raise Failure("用户同意的那个元素已经不在页面上了，这一步没有做；重新 browser_snapshot 后再操作", "stale_ref")
            return locator
        ref = str(args.get("ref") or "").strip()
        text = str(args.get("text") or "").strip() if not ref else ""
        if not ref and not text:
            raise Failure("要给 ref（browser_snapshot 列出的编号）或 text", "bad_args")
        if text:
            ref = await within(page.evaluate(FIND_JS, text))
            if not ref:
                raise Failure(f"页面上找不到写着“{text}”的可点元素，先 browser_snapshot 看看", "not_found")
        if not re.fullmatch(r"[A-Za-z0-9]{1,12}", ref):
            raise Failure(f"ref 要是 browser_snapshot 列出的编号，不是“{clip(ref, 20)}”", "bad_args")
        locator = page.locator(f'[data-covey-ref="{ref}"]').first
        if await within(locator.count()) == 0:
            raise Failure(f"编号 {ref} 找不到了（页面变了），先 browser_snapshot 重新读", "stale_ref")
        return locator

    async def after_action(self, session: Session, page, before: str) -> dict:
        """Where the action left the topic: the page it acted on, or the new one it opened (``Host.adopt``)."""
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("domcontentloaded", timeout=SETTLE_MS)
        await asyncio.sleep(0.5)  # A new tab is adopted on its own task.
        current = session.page or page
        with contextlib.suppress(Exception):
            await current.wait_for_load_state("domcontentloaded", timeout=SETTLE_MS)
        moved = "打开了新标签页" if current is not page else "页面跳到了新地址" if current.url != before else ""
        return {"ok": True, "url": current.url, "title": await within(current.title()), "moved": moved}

    @staticmethod
    def said(result: dict, verb: str) -> dict:
        moved = result.pop("moved")
        result["text"] = f"{verb}{'，' + moved if moved else ''}。现在：{result['title'] or '（无标题）'} {result['url']}"
        return result

    # The tools ----------------------------------------------------------------------------------

    async def t_open(self, topic, args):
        url = check_url(args.get("url"))
        session = await self.host.session(topic, create=True)
        async with self.driving(session) as page:
            note = ""
            session.failed.pop(page, None)  # Only this navigation's failure is told.
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=NAV_MS)
            except Exception as exc:  # noqa: BLE001 - a slow page still shows what it has
                if "Timeout" not in type(exc).__name__:
                    raise Failure(unreachable(url, session.failed.get(page), exc), "nav_error") from None
                note = "（页面 30 秒没加载完，下面是已经出来的部分）"
            with contextlib.suppress(Exception):
                await page.wait_for_load_state("load", timeout=SETTLE_MS)
            shot = await self.snapshot_text(page, OPEN_CHARS)
        return {"ok": True, "url": page.url, "title": await within(page.title()), "text": f"打开了{note}\n{shot}"}

    async def snapshot_text(self, page, limit: int) -> str:
        got = await within(page.evaluate(SNAPSHOT_JS, limit))
        lines = [f"页面：{await within(page.title()) or '（无标题）'} {page.url}", *got["lines"]]
        if got["more"]:
            lines.append("…（后面还有内容没列出：滚动后再读，或调大 max_chars）")
        if got["frames"]:
            lines.append(f"（页面里有 {got['frames']} 个内嵌框，里面的内容没列出）")
        return "\n".join(lines)

    async def t_snapshot(self, topic, args):
        session = await self.host.session(topic)
        limit = int(number(args, "max_chars", SNAPSHOT_CHARS, 500, SNAPSHOT_MAX))
        async with self.driving(session) as page:
            return {"ok": True, "url": page.url, "text": await self.snapshot_text(page, limit)}

    async def t_click(self, topic, args):
        started = time.monotonic()
        session = await self.host.session(topic)
        async with self.driving(session) as page:
            locator = await self.element(page, args)
            request = await self.confirmed(session, page, "browser_click", args, "click", await locator.element_handle())
            if request is None:
                before = page.url
                await locator.click(timeout=ACTION_MS, button="right" if args.get("button") == "right" else "left",
                                    click_count=2 if args.get("double") else 1)
                return self.said(await self.after_action(session, page, before), "点了")
        return await self.held(session, request, started)

    async def t_type(self, topic, args):
        started = time.monotonic()
        session = await self.host.session(topic)
        text = args.get("text")
        if not isinstance(text, str):
            raise Failure("text 要是字符串", "bad_args")
        submit = bool(args.get("submit"))
        async with self.driving(session) as page:
            locator = await self.element(page, args)
            handle = await locator.element_handle()
            request = await self.confirmed(session, page, "browser_type", args, "submit", handle) if submit else None
            if request is None:
                before = page.url
                editable = await within(handle.evaluate("el => el.isContentEditable"))
                if editable or args.get("clear") is False:
                    await locator.click(timeout=ACTION_MS)
                    if editable and args.get("clear") is not False:
                        await within(page.keyboard.press("Control+A"))
                        await within(page.keyboard.press("Delete"))
                    await within(page.keyboard.insert_text(text))
                else:
                    await locator.fill(text, timeout=ACTION_MS)
                if submit:
                    await locator.press("Enter", timeout=ACTION_MS)
                return self.said(await self.after_action(session, page, before), "输入了" + ("并按了回车" if submit else ""))
        return await self.held(session, request, started)

    async def t_press(self, topic, args):
        started = time.monotonic()
        session = await self.host.session(topic)
        key = str(args.get("key") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9+_ ]{1,40}|.", key):
            raise Failure("key 要像 Enter、Escape、Tab、Control+A 这样", "bad_args")
        action = browser_drive.key_action(key)  # Enter and Space do to a button what a click does: asked the same way.
        async with self.driving(session) as page:
            on_one = args.get("ref") or args.get("_confirmed") is not None  # A yes acts on the element it was about.
            target = await (await self.element(page, args)).element_handle() if on_one else None
            request = await self.confirmed(session, page, "browser_press", args, action, target) if action else None
            if request is None:
                before = page.url
                if target is not None:
                    await target.focus()
                await within(page.keyboard.press(key))
                return self.said(await self.after_action(session, page, before), f"按了 {key}")
        return await self.held(session, request, started)

    async def t_scroll(self, topic, args):
        session = await self.host.session(topic)
        dy = number(args, "dy", 600, -20000, 20000)
        async with self.driving(session) as page:
            if args.get("ref"):
                await (await self.element(page, args)).scroll_into_view_if_needed(timeout=ACTION_MS)
            else:
                size = page.viewport_size or VIEWPORT
                await within(page.mouse.move(size["width"] / 2, size["height"] / 2))
                await within(page.mouse.wheel(0, dy))
            await asyncio.sleep(0.4)
            where = await within(page.evaluate(
                "[Math.round(scrollY), Math.max(0, document.documentElement.scrollHeight - innerHeight)]"))
        return {"ok": True, "text": f"滚动了，现在在 {where[0]}/{where[1]} 像素处"}

    async def t_screenshot(self, topic, args):
        session = await self.host.session(topic)
        folder = self.host.folder / SHOTS
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = folder / f"{re.sub(r'[^A-Za-z0-9]', '', topic)[:12]}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}.png"
        async with self.driving(session) as page:
            await page.screenshot(path=str(path), full_page=bool(args.get("full")), timeout=ACTION_MS * 2)
        return {"ok": True, "data": {"path": str(path)}, "text": f"截图存在 {path}（用你的看图工具打开）"}

    async def t_wait(self, topic, args):
        session = await self.host.session(topic)
        seconds = number(args, "seconds", 5, 0, WAIT_MAX)
        text, gone = str(args.get("text") or ""), str(args.get("gone") or "")
        async with self.driving(session) as page:
            deadline = time.monotonic() + seconds
            while True:
                body = ""
                with contextlib.suppress(Exception):
                    body = await within(page.evaluate(BODY_TEXT))
                if (text and text in body) or (gone and gone not in body):
                    return {"ok": True, "text": f"等到了（{'出现“' + text + '”' if text else '“' + gone + '”消失了'}）"}
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.5)
        if text or gone:
            return {"ok": False, "code": "wait_timeout", "text": f"等了 {seconds:.0f} 秒没等到"}
        return {"ok": True, "text": f"等了 {seconds:.0f} 秒"}

    async def t_close(self, topic, args):
        if topic not in self.host.sessions:
            return {"ok": True, "text": "这个话题没有打开的网页"}
        session = self.host.sessions[topic]
        async with self.driving(session):
            pass
        await self.host.close_session(topic)
        return {"ok": True, "text": "网页关掉了"}

    async def t_ask_human(self, topic, args):
        started = time.monotonic()
        session = await self.host.session(topic)
        request_id = str(args.get("request") or "").strip()
        if request_id:
            request = session.drive.requests.get(request_id)
            if request is None:
                raise Failure(f"没有请求 {request_id}（可能已经处理过）", "bad_args")
            return await self.held(session, request, started)
        reason = " ".join(str(args.get("reason") or "").split())
        if not reason:
            raise Failure("要写 reason：请用户做什么、为什么（比如“扫码登录”“输入验证码”）", "bad_args")
        request = session.drive.ask(HANDOFF, reason)
        log(f"topic {topic[:12]}: handoff {request.id} {clip(reason, 80)}")
        await self.host.changed()
        return await self.held(session, request, started)


class Service:
    """The socket's commands on ``host`` and ``tools``."""

    def __init__(self, host: Host):
        self.host, self.tools = host, Tools(host)

    async def answer(self, reader, writer) -> None:
        async def say(payload: dict) -> None:
            writer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
            await writer.drain()

        try:
            request = json.loads((await reader.readline()) or b"null")
            if not isinstance(request, dict):
                return
            cmd = str(request.get("cmd") or "")
            handler = getattr(self, "c_" + cmd, None)
            if handler is None:
                await say({"ok": False, "error": f"没有这个命令：{cmd}", "done": True})
                return
            try:
                result = await handler(request, reader, say)
            except Failure as exc:
                result = {"ok": False, "code": exc.code, "error": str(exc)}
            except (ConnectionError, asyncio.IncompleteReadError):
                raise
            except Exception as exc:  # noqa: BLE001 - the client hears it (a page closed under an input, ...); the service goes on
                log(f"command {cmd}: {type(exc).__name__}: {clip(exc, 300)}")
                result = {"ok": False, "code": "error", "error": clip(exc, 400)}
            await say({**result, "done": True})
        except (ConnectionError, asyncio.IncompleteReadError, ValueError):
            pass  # The client went away, or sent no JSON.
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def c_ping(self, request, reader, say):
        host = self.host
        return {"ok": True, "version": code_version(), "code": code_version(sources=CODE_SOURCES), "pid": os.getpid(),
                "browser": host.browser_state(),
                "pages": sum(len(s.pages) for s in host.sessions.values()), "topics": len(host.sessions),
                "busy": bool(host.sessions or host.running_oneshots),
                "live": host.live.view() if host.live is not None else {"port": 0, "on": False}}

    async def c_tool(self, request, reader, say):
        args = request.get("args") if isinstance(request.get("args"), dict) else {}
        args = {key: value for key, value in args.items() if not str(key).startswith("_")}  # _confirmed is the owner's yes alone.
        return await self.tools.call(str(request.get("topic") or ""), str(request.get("name") or ""), args)

    async def c_pages(self, request, reader, say):
        return {"ok": True, **self.host.view()}

    async def c_stop(self, request, reader, say):
        self.host.stopping.set()
        return {"ok": True}

    async def c_release(self, request, reader, say):
        hold = number(request, "hold", 120, 1, RELEASE_MAX)
        host = self.host
        lease = host.hold(hold)
        closed = await host.close_browser("登录资料更新过（扫码登录或退出登录），之前的网页关掉了")
        return {"ok": True, "closed": closed, "hold": hold, "lease": lease}

    async def c_resume(self, request, reader, say):
        """End the hold ``lease`` that ``release`` answered (the oldest one for a client that names none): the profile is
        taken again once no other program's hold is left."""
        ended = self.host.resume(str(request.get("lease") or ""))
        await self.host.changed()
        return {"ok": True, "ended": ended, "held": self.host.browser_state() == "held"}

    async def c_oneshot(self, request, reader, say):
        """Open, read and close one page, as an extension's one-shot read wants it (its fields as its own command had them),
        given up ONESHOT_SLACK seconds past its ``timeout`` (a page whose script never yields answers nothing)."""
        url = check_url(request.get("url"))
        timeout = number(request, "timeout", 30, 1, 600)
        try:
            return await asyncio.wait_for(self.oneshot(request, url, timeout), timeout + ONESHOT_SLACK)
        except asyncio.TimeoutError:
            log(f"oneshot {clip(url, 80)}: no answer in {timeout + ONESHOT_SLACK:.0f}s")
            return {"ok": False, "code": "page_hung", "message": HUNG.format(seconds=round(timeout + ONESHOT_SLACK))}

    async def oneshot(self, request, url: str, timeout: float) -> dict:
        host = self.host
        stop_url = [str(mark).lower() for mark in request.get("stop_url") or ()]
        stop_text = [str(mark).lower() for mark in request.get("stop_text") or ()]
        wait_text = str(request.get("wait_text") or "")
        async with host.oneshots:
            host.running_oneshots += 1
            page = None
            try:
                page = await (await host.browser()).new_page()
                try:
                    await page.goto(url, wait_until="commit", timeout=60000)
                except Exception as exc:  # noqa: BLE001 - its caller tells a certificate's refusal from the rest
                    return {"ok": False, "code": "nav_error", "message": clip(exc, 400)}

                def stopped(text: str) -> bool:
                    return any(mark in page.url.lower() for mark in stop_url) or any(mark in text.lower() for mark in stop_text)

                notes, text = [], ""
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    with contextlib.suppress(Exception):
                        text = await page.evaluate(BODY_TEXT)
                    if stopped(text) or (wait_text and wait_text in text) or (not wait_text and len(text) > 300):
                        break
                    await asyncio.sleep(1)
                else:
                    if wait_text:
                        notes.append(f"没等到“{wait_text}”，按当前内容读")
                last, settle = -1, time.monotonic() + 12
                while time.monotonic() < settle and not stopped(text):
                    await asyncio.sleep(1.5)
                    size = -1
                    with contextlib.suppress(Exception):
                        size = await page.evaluate("document.body ? document.body.innerText.length : 0")
                    if size == last:
                        break
                    last = size
                with contextlib.suppress(Exception):
                    text = await page.evaluate(BODY_TEXT)
                result = {"ok": True, "notes": notes, "page": {"title": await page.title(), "url": page.url,
                                                               "text": text[: int(number(request, "max_chars", 30000, 1, 10 ** 7))],
                                                               "js": True}}
                if request.get("eval_js"):
                    result["eval"] = await page.evaluate(str(request["eval_js"]))
                if request.get("shot_path"):
                    await asyncio.sleep(2)
                    await page.screenshot(path=str(request["shot_path"]), full_page=False)
                    result["shot"] = {"path": str(request["shot_path"])}
                return result
            except Failure as exc:
                return {"ok": False, "code": exc.code, "message": str(exc)}
            except Exception as exc:  # noqa: BLE001 - its caller says it as its own command said a failed read
                return {"ok": False, "code": "error", "message": clip(exc, 400)}
            finally:
                host.running_oneshots -= 1
                host.idle_since = time.monotonic()
                if page is not None:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(page.close(), CLOSE_SECONDS)

    async def c_human(self, request, reader, say):
        """The owner's side of a page from the socket (the Bridge's 看进度 operations): ``human``."""
        return await self.human(str(request.get("topic") or ""), str(request.get("action") or ""), request)

    async def human(self, topic: str, action: str, fields: dict) -> dict:
        """The owner's side of a topic's page, from the socket or a 网页签's live connection (service/browser_live.py): take
        it, give it back with a note, answer a request, send input (``takeover`` in ``fields`` takes it first)."""
        host = self.host
        session = host.sessions.get(topic)
        if session is None or session.page is None:
            return {"ok": False, "code": "no_page", "error": "这个话题没有打开的网页"}
        drive = session.drive
        if action == "takeover":
            drive.takeover()
        elif action == "release":
            drive.release(str(fields.get("note") or ""))
        elif action == "answer":
            try:
                drive.answer(str(fields.get("request") or ""), str(fields.get("decision") or ""), str(fields.get("note") or ""))
            except ValueError as exc:
                return {"ok": False, "code": "bad_args", "error": str(exc)}
        elif action == "input":
            if not drive.touch():
                if not fields.get("takeover"):
                    return {"ok": False, "code": "not_driving", "error": "先接手这个页面再操作"}
                drive.takeover()
                await host.changed()
            # After the Harness's step under way (taking over stops the next, not the one running) and the owner's batch
            # before; the page as it is then (one that closed itself leaves none).
            async with session.acting:
                if session.page is None:
                    return {"ok": False, "code": "no_page", "error": "这个话题的网页已经关掉了"}
                done = await within(self.input(session.page, fields.get("events") or []), INPUT_MAX)
            session.used = time.monotonic()
            await session.bump()
            return {"ok": True, **done}
        else:
            return {"ok": False, "code": "bad_args", "error": f"没有这个动作：{action}"}
        session.used = time.monotonic()
        await session.bump()
        await host.changed()
        return {"ok": True, "drive": drive.view()}

    async def c_ticket(self, request, reader, say):
        """A ticket of the 直连实时通道 for one connection to ``topic``'s page from one of ``origins`` (browser_live.Tickets)."""
        live = self.host.live
        if live is None or live.server is None:
            return {"ok": False, "code": "no_live", "error": "直连实时通道没有在监听" + (f"：{live.error}" if live and live.error else "")}
        try:
            token, expires = live.tickets.issue(str(request.get("topic") or ""), request.get("origins") or (),
                                                number(request, "ttl", browser_live.TICKET_TTL, 5, browser_live.TICKET_MAX))
        except ValueError as exc:
            return {"ok": False, "code": "bad_args", "error": str(exc)}
        await self.host.changed()
        return {"ok": True, "ticket": token, "expires_at": round(expires), "port": live.port}

    async def c_snap(self, request, reader, say):
        """The topic's page now as one JPEG, read as a viewer (the drive stays whose it is)."""
        session = self.host.sessions.get(str(request.get("topic") or ""))
        if session is None or session.page is None:
            return {"ok": False, "code": "no_page", "error": "这个话题没有打开的网页"}
        page = session.page
        data = await page.screenshot(type="jpeg", quality=int(number(request, "quality", SNAP_QUALITY, 10, 95)),
                                     timeout=ACTION_MS * 2)
        return {"ok": True, "data": base64.b64encode(data).decode(), "url": page.url, "title": await within(page.title()),
                "width": (page.viewport_size or VIEWPORT)["width"], "height": (page.viewport_size or VIEWPORT)["height"]}

    async def input(self, page, events) -> dict:
        """The owner's input events on ``page`` in order; what a copy or a cut took, when one did."""
        copied = None
        if not isinstance(events, list) or not all(isinstance(event, dict) for event in events):
            raise Failure("events 要是一列对象", "bad_args")
        if len(events) > EVENTS_MAX:
            raise Failure(f"一次最多送 {EVENTS_MAX} 个事件", "bad_args")
        for event in events:
            kind = event.get("type")
            x, y = number(event, "x", 0, -10 ** 5, 10 ** 5), number(event, "y", 0, -10 ** 5, 10 ** 5)
            button = "right" if event.get("button") == "right" else "middle" if event.get("button") == "middle" else "left"
            if kind == "move":
                await page.mouse.move(x, y)
            elif kind in ("down", "up"):
                await page.mouse.move(x, y)
                await (page.mouse.down if kind == "down" else page.mouse.up)(button=button)
            elif kind == "click":
                await page.mouse.click(x, y, button=button, click_count=int(event.get("count") or 1))
            elif kind == "wheel":
                await page.mouse.move(x, y)
                await page.mouse.wheel(float(event.get("dx") or 0), float(event.get("dy") or 0))
            elif kind in ("key", "keydown", "keyup"):
                # The page runs on Linux: a Mac's ⌘ shortcuts (Meta+A, Meta+Z ...) are its Control ones.
                key = re.sub(r"\bMeta(?=\+)", "Control", str(event.get("key") or ""))
                await {"key": page.keyboard.press, "keydown": page.keyboard.down, "keyup": page.keyboard.up}[kind](key)
            elif kind == "text":
                await page.keyboard.insert_text(str(event.get("text") or ""))
            elif kind in ("copy", "cut"):
                copied = await page.evaluate(SELECTED_JS)
                if kind == "cut" and copied:
                    await page.evaluate("document.execCommand('delete')")
            elif kind == "cmd":
                name = str(event.get("name") or "")
                if name not in EDITS:
                    raise Failure(f"cmd 只能是 {'、'.join(EDITS)}、copy、cut 由各自的事件做", "bad_args")
                await page.evaluate("(name) => document.execCommand(name)", name)
            elif kind == "go":
                await page.goto(check_url(event.get("url")), wait_until="commit", timeout=NAV_MS)
            elif kind in ("back", "forward", "reload"):
                await {"back": page.go_back, "forward": page.go_forward, "reload": page.reload}[kind](timeout=NAV_MS)
            elif kind == "resize":
                await page.set_viewport_size({"width": int(number(event, "width", 1280, 320, 3840)),
                                              "height": int(number(event, "height", 800, 240, 2160))})
        return {"url": page.url, **({"copied": copied} if copied is not None else {})}

    async def c_frames(self, request, reader, say):
        """The topic's current page as JPEG frames while the client stays; each acked by the client, FRAMES_AHEAD at most."""
        host = self.host
        session = host.sessions.get(str(request.get("topic") or ""))
        if session is None or session.page is None or host.context is None:
            return {"ok": False, "error": "这个话题没有打开的网页"}
        page = session.page
        ended = asyncio.Event()
        # One writer for the frames, in their order: each its own ``say`` would drain the connection side by side, and one
        # still on its way would come after the last line. At most FRAMES_AHEAD wait in it (the client acks each).
        outbox: asyncio.Queue = asyncio.Queue()

        async def send() -> None:
            while True:
                await say(await outbox.get())

        cast = browser_live.Screencast(
            host.context, page, lambda seq, data, meta: outbox.put_nowait({"frame": seq, "data": data, "meta": meta}),
            quality=int(number(request, "quality", 60, 10, 95)), width=int(number(request, "width", 1280, 160, 3840)),
            height=int(number(request, "height", 800, 120, 2160)))
        page.once("close", lambda _page: ended.set())
        why = "client"
        sending = asyncio.ensure_future(send())
        reading = asyncio.ensure_future(reader.readline())
        try:
            await cast.start()
            while True:
                if ended.is_set():
                    why = "page_closed"
                    break
                if host.sessions.get(session.topic) is not session or session.page is not page:
                    why = "page_changed"  # A new tab became the topic's page: the client asks for its frames anew.
                    break
                done, _ = await asyncio.wait({reading, sending}, timeout=0.5, return_when=asyncio.FIRST_COMPLETED)
                if sending in done:
                    break  # Writing failed: the client went away.
                if not done:
                    continue
                line = reading.result()
                if not line:
                    break  # The client went away.
                reading = asyncio.ensure_future(reader.readline())
                with contextlib.suppress(ValueError, AttributeError, TypeError):
                    await cast.ack(json.loads(line).get("ack"))
        finally:
            reading.cancel()
            await cast.stop()
            sending.cancel()  # Frames not written yet are dropped: the last line comes next.
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await sending
        if sending.done() and not sending.cancelled() and sending.exception() is not None:
            raise ConnectionError("frames not written")  # Nobody to answer.
        return {"ok": True, "frames": cast.seq, "ended": why}

    async def c_watch(self, request, reader, say):
        """A line with the pages now and at each change, until the client goes."""
        host = self.host
        gone = asyncio.ensure_future(reader.read())  # Ends when the client closes its side.
        seen = None
        try:
            while not gone.done():
                current = host.version + sum(s.drive.version for s in host.sessions.values())
                if current != seen:
                    seen = current
                    await say({"event": "pages", **host.view()})
                async with host.changes:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(host.changes.wait(), 1)
        finally:
            gone.cancel()
        return {"ok": True}


def locked(folder: Path):
    """The single-instance lock of the service directory (its descriptor), None when another service keeps it. The
    file itself, whatever lock root the environment names: a service started by hand and the Manager's see one lock."""
    fd = os.open(folder / LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


async def serve_async(home: Path) -> int:
    host = Host(home)
    folder = host.folder
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    fd = locked(folder)
    if fd is None:
        log(f"another service holds {folder / LOCK}")
        return 1
    service = Service(host)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, host.stopping.set)
    path = folder / browser_client.SOCKET
    with browser_client.short(path) as name:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name)  # Left by a service that died; the lock says none runs.
        mask = os.umask(0o177)
        try:
            server = await asyncio.start_unix_server(service.answer, path=name, limit=16 * 1024 * 1024)
        finally:
            os.umask(mask)
    log(f"serving pid={os.getpid()} version={code_version()} code={code_version(sources=CODE_SOURCES)}")
    host.live = browser_live.LiveServer(service, log)
    await host.live.start(browser_live.port_of())
    tending = asyncio.ensure_future(host.tend())

    def tend_ended(task) -> None:
        """``tend`` logs and goes on past a round's error: should it end anyway, the service ends with it (the Manager starts
        it again) rather than run on with no leases, no idle closing and no state file."""
        if task.cancelled() or host.stopping.is_set():
            return
        error = task.exception()
        log(f"tend ended: {type(error).__name__ if error else 'no error'}: {clip(error, 300)}; stopping")
        host.stopping.set()

    tending.add_done_callback(tend_ended)
    try:
        await host.stopping.wait()
    finally:
        server.close()
        await host.live.close()
        tending.cancel()
        await host.close_browser("常驻浏览器重启过，之前的网页没了")
        if host.playwright is not None:
            with contextlib.suppress(Exception):
                await host.playwright.stop()
        path.unlink(missing_ok=True)
        (folder / STATE).unlink(missing_ok=True)
        os.close(fd)
        log("stopped")
    return 0


def wanted(root: Path, environ, service_environment) -> dict | None:
    """What the Manager of ``root`` keeps running (service/manager.py ``ensure_browser``): ``{python, home, env,
    release}`` for the first service meant to run whose data home has an interpreter with Playwright
    (core/browser_env.py), else None. ``service_environment(base, saved)`` is the environment a service gets; the
    browser's is the part of it a browser needs (no setting or token of the services). ``release`` is the one the
    service's command runs: a deploy changes it and the Manager, which a deploy does not replace, follows
    (``bridge_release``)."""
    from covey.core.state import read_json

    for path in sorted((Path(root) / "services").glob("*.json")):
        manifest = read_json(path, None)
        if not isinstance(manifest, dict) or manifest.get("desired_state") != "running":
            continue
        env = service_environment(environ, manifest.get("environment") or {})
        override = str(cenv.get("COVEY_DATA_HOME", "", env)).strip()
        data = Path(override).expanduser() if override else None
        python = browser_env.playwright_python(env, home=data)
        if python is None:
            continue
        kept = {name: value for name, value in env.items() if name in BROWSER_ENV_KEYS or name.upper().endswith("_PROXY")}
        return {"python": python, "home": browser_client.home(data), "env": kept,
                "release": bridge_release(manifest.get("command"))}
    return None


def bridge_release(command) -> Path:
    """The release a service's command runs (the folder above its ``bin/covey_bridge.py``) when it has the service;
    else this one."""
    for arg in command if isinstance(command, list) else ():
        path = Path(str(arg))
        if path.name == "covey_bridge.py" and path.parent.name == "bin":
            release = path.parent.parent
            if (release / ENTRY).is_file():
                return release
    return RELEASE


def start(python: str, home: Path, env: dict | None = None, release: Path = RELEASE):
    """``serve`` on ``home`` from ``release`` in a session of its own (a Manager or Bridge restart leaves it running), its
    output appended to the service log. The Popen."""
    folder = browser_client.service_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    fd = os.open(folder / LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        return subprocess.Popen([python, "-B", str(Path(release) / ENTRY), "serve", "--home", str(home)], env=env,
                                stdin=subprocess.DEVNULL, stdout=fd, stderr=fd, start_new_session=True)
    finally:
        os.close(fd)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="covey_browser.py", description="常驻浏览器（docs/browser.md）")
    parser.add_argument("command", choices=("serve", "status", "stop"))
    parser.add_argument("--home", type=Path, help="浏览器的目录（默认 <数据根>/web-browser）")
    args = parser.parse_args(argv)
    home = args.home or browser_client.home()
    if args.command == "serve":
        browser_env.apply()
        return asyncio.run(serve_async(home))
    try:
        answer = browser_client.call(home, {"cmd": "pages" if args.command == "status" else "stop"}, timeout=10)
    except browser_client.Unreachable:
        print("常驻浏览器没在运行")
        return 1
    print(json.dumps(answer, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
