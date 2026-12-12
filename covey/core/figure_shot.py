"""The screenshots of ``covey figure render`` (core/figure.py), run alone by the interpreter that has Playwright
(core/browser_env.py playwright_python) with ``-I``: standard library and Playwright only, nothing of covey.

It reads one job from stdin, ``{"pages": [{"html", "png"}], "width", "scale", "timeout_ms", "executable"}``, and writes one answer to
stdout, ``{"pages": [{"png", "ok", "error", "warnings"}]}``. Each page is the figure's whole document, served from an
origin no network has (ORIGIN); every other request (another host, a file: URL) is refused, so a figure draws nothing
but what it holds and reads no file of the machine. Its fonts are the machine's (fontconfig: FONTCONFIG_FILE names the
data root's fonts when the machine has none with Chinese, core/figure.py). The shot is the figure's ``.fig`` (the body
when it has none), its outside transparent."""
from __future__ import annotations

import json
import sys

ORIGIN = "https://figure.covey.invalid/"
MIN_TEXT_PX = 11
# What a figure must not do at its width, found once it is drawn: (what, how many) for the warnings.
CHECK = """() => {
  const root = document.querySelector('.fig') || document.body;
  const box = root.getBoundingClientRect();
  let wide = 0, small = 0;
  for (const el of root.querySelectorAll('*')) {
    const r = el.getBoundingClientRect();
    if (r.width && r.right > box.right + 1) wide += 1;
    const own = [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    if (own && parseFloat(getComputedStyle(el).fontSize) < %d) small += 1;
  }
  return {wide, small, root: !!document.querySelector('.fig')};
}""" % MIN_TEXT_PX


def short(text, most=300) -> str:
    """``text``'s first line, cut past ``most`` characters with an ellipsis."""
    line = (str(text).splitlines() or [""])[0]
    return line if len(line) <= most else line[:most - 1] + "…"


def serve(route, pages) -> None:
    url = route.request.url
    if url.startswith(ORIGIN + "page/") and url[len(ORIGIN) + 5:] in pages:
        route.fulfill(status=200, body=pages[url[len(ORIGIN) + 5:]], content_type="text/html; charset=utf-8")
    else:
        route.abort()


def shoot(page, n, png, timeout_ms) -> dict:
    from playwright.sync_api import Error as PlaywrightError  # Only the interpreter that has Playwright runs this.

    errors = []
    page.on("pageerror", lambda exc: errors.append(short(exc)))
    try:
        page.goto(f"{ORIGIN}page/{n}", wait_until="load", timeout=timeout_ms)
        page.evaluate("document.fonts.ready.then(() => 1)")
        page.wait_for_timeout(120)
        found = page.evaluate(CHECK)
        if errors:
            return {"png": png, "ok": False, "error": "图里的脚本报错：" + "；".join(errors[:3]), "warnings": []}
        root = page.locator(".fig").first if found["root"] else page.locator("body")
        root.screenshot(path=png, omit_background=True, timeout=timeout_ms)
    except PlaywrightError as exc:
        return {"png": png, "ok": False, "error": "出图失败：" + short(exc), "warnings": []}
    warnings = []
    if not found["root"]:
        warnings.append("没有 class=\"fig\" 的根元素，截的是整页")
    if found["wide"]:
        warnings.append(f"{found['wide']} 个元素超出了图的右边（手机上会被截掉）")
    if found["small"]:
        warnings.append(f"{found['small']} 处文字小于 {MIN_TEXT_PX}px（手机上看不清）")
    return {"png": png, "ok": True, "error": "", "warnings": warnings}


def main() -> int:
    from playwright.sync_api import sync_playwright

    job = json.load(sys.stdin)
    pages = {str(n): page["html"] for n, page in enumerate(job["pages"])}
    out = []
    with sync_playwright() as play:
        executable = job.get("executable") or ""  # A Chrome or Chromium the machine has (COVEY_BROWSER_EXECUTABLE).
        # Routing takes every request but a WebSocket: no host name resolves, so none of them reaches anywhere either.
        # A proxy that is not there takes what an address goes to (an IP's WebSocket, loopback too), WebRTC no UDP of its own.
        browser = play.chromium.launch(args=["--host-resolver-rules=MAP * ~NOTFOUND", "--proxy-server=http://127.0.0.1:9",
                                             "--proxy-bypass-list=<-loopback>",
                                             "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
                                       **({"executable_path": executable} if executable else {}))
        try:
            context = browser.new_context(viewport={"width": int(job["width"]) + 40, "height": 900},
                                          device_scale_factor=float(job["scale"]), accept_downloads=False,
                                          service_workers="block")
            context.route("**/*", lambda route: serve(route, pages))
            for n, page in enumerate(job["pages"]):
                tab = context.new_page()
                tab.on("popup", lambda popup: popup.close())
                out.append(shoot(tab, n, page["png"], int(job["timeout_ms"])))
                tab.close()
        finally:
            browser.close()
    json.dump({"pages": out}, sys.stdout, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
