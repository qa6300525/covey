"""Covey 的鹌鹑：品牌标志、网页和手机主屏幕的图标、管家头像，都从下面同一只鹌鹑画出来（SVG），再渲成要用的 PNG。

    python3 -B scripts/brand_icons.py                     # 写 SVG（不用浏览器）
    python3 -B scripts/brand_icons.py --check             # 只核对仓库里的 SVG 和这里画的一样，不一样退出 1
    <装了 Playwright 的 python> -B scripts/brand_icons.py --png [--browser /absolute/chrome]   # 写 SVG 再渲 PNG

写出的文件（改鹌鹑、配色或构图只改这里，再跑一遍；不手改这些文件）：

- web/client/src/cv/brand/covey.svg   网页侧栏品牌位：奶油圆底上两只叠着的鹌鹑
- web/client/public/favicon.svg       浏览器标签页图标，同一张
- web/client/public/favicon.png       64 px，不认 SVG 图标的地方用
- web/client/public/apple-touch-icon.png  180 px 方图、不透明（iPhone 把透明处画成黑色），加到主屏幕用
- web/client/public/icon-192.png、icon-512.png  manifest 的图标（purpose any），方图、不透明
- web/client/public/icon-maskable-512.png       manifest 的 maskable 图标：安卓按圆、方、水滴裁，鸟都在中间 80% 里
- covey/assets/avatars/butler.svg、butler.png  管家头像：靛色圆底上一只系领结的白色鹌鹑（PNG 480 px，飞书卡片和网页用）

主体要大：两只鹌鹑占圆的约四分之三（原来不到一半），在 16~28 px 的地方也看得出是鸟。
"""
from __future__ import annotations

import argparse
import base64
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 一只朝左的鹌鹑（200×200 的格子里）：圆滚滚的身子和头连成一笔，左边小喙，右下一截短尾巴；头顶一根弯冠羽，末端一滴羽毛向前卷。
BODY = ("M76 38C96 36 110 46 114 58C118 66 128 67 138 69C160 75 176 92 182 116L198 132L184 140"
        "C172 172 140 190 102 190C60 190 30 166 30 130C30 106 40 90 50 80C46 76 45 72 46 69L30 64L47 57"
        "C51 46 62 39 76 38Z")
STEM = "M80 39C80 28 76 19 68 13"
TUFT = "M68 13C59 5 45 9 47 19C49 28 63 27 68 13Z"
WING = "M96 112C122 100 154 110 166 134C142 150 112 146 96 112Z"
EYE = (68, 62, 4.5)

CREAM = "#f4ecdf"
FRONT = ("#a06a45", "#6f4329")  # 前面那只，上浅下深
FRONT_LINE = "#8a5a3b"
FRONT_WING = "#b07d54"
BACK = ("#e2bf96", "#c9996b")  # 后面那只
BACK_LINE = "#d9b088"
INK = "#2b1b12"
INDIGO = ("#5a61e6", "#7d84f8")  # 管家的圆底，和原来那张同一组靛色
BUTLER_WING = "#e4e6fb"
BOW = "#23286e"
BEAK = "#f3c08a"


def quail(fill, line, wing=None, eye=None, edge=None, edge_width=7.0) -> str:
    """一只鹌鹑的 SVG 片段（还在 200 格子里，外面套 transform 放到位置上）；edge 是先描的一圈底色，把它和后面的分开。"""
    parts = []
    if edge:
        parts += [f'<path d="{BODY}" fill="{edge}" stroke="{edge}" stroke-width="{edge_width}" stroke-linejoin="round"/>',
                  f'<path d="{STEM}" fill="none" stroke="{edge}" stroke-width="{edge_width + 4}" stroke-linecap="round"/>',
                  f'<path d="{TUFT}" fill="{edge}" stroke="{edge}" stroke-width="{edge_width - 1}" stroke-linejoin="round"/>']
    parts += [f'<path d="{BODY}" fill="{fill}"/>',
              f'<path d="{STEM}" fill="none" stroke="{line}" stroke-width="5" stroke-linecap="round"/>',
              f'<path d="{TUFT}" fill="{line}"/>']
    if wing:
        parts.append(f'<path d="{WING}" fill="{wing}"/>')
    if eye:
        x, y, r = EYE
        parts.append(f'<circle cx="{x}" cy="{y}" r="{r}" fill="{eye}"/>')
    return "".join(parts)


def gradient(uid, colours, diagonal=False) -> str:
    a, b = colours
    end = 'x2="1" y2="1"' if diagonal else 'x2="0" y2="1"'
    return f'<linearGradient id="{uid}" x1="0" y1="0" {end}><stop offset="0" stop-color="{a}"/><stop offset="1" stop-color="{b}"/></linearGradient>'


def pair(scale=1.0) -> str:
    """两只叠着的鹌鹑，放在 512 格子里、以中心为准缩放 ``scale``：后面那只浅、小、偏右上，前面那只深、大、偏左下。"""
    birds = (f'<g transform="translate(164 52) scale(1.45)">{quail("url(#cv-back)", BACK_LINE)}</g>'
             f'<g transform="translate(10 96) scale(1.92)">'
             f'{quail("url(#cv-front)", FRONT_LINE, wing=FRONT_WING, eye=INK, edge=CREAM)}</g>')
    if scale != 1.0:
        birds = f'<g transform="translate(256 256) scale({scale}) translate(-256 -256)">{birds}</g>'
    return birds


def svg(body, defs="", label="Covey") -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" role="img" aria-label="{label}">'
            f'<defs>{defs}</defs>{body}</svg>\n')


def brand_mark() -> str:
    """侧栏品牌位和浏览器标签页：奶油圆底，圆外透明。"""
    defs = (gradient("cv-front", FRONT) + gradient("cv-back", BACK)
            + '<clipPath id="cv-disc"><circle cx="256" cy="256" r="256"/></clipPath>')
    return svg(f'<circle cx="256" cy="256" r="256" fill="{CREAM}"/><g clip-path="url(#cv-disc)">{pair()}</g>', defs)


def app_icon(scale=1.0) -> str:
    """主屏幕和 manifest：奶油方图铺满、不透明（系统自己裁圆角）；maskable 那张缩到中间 80% 里。"""
    defs = gradient("cv-front", FRONT) + gradient("cv-back", BACK)
    return svg(f'<rect width="512" height="512" fill="{CREAM}"/>{pair(scale)}', defs)


def butler() -> str:
    """管家头像：靛色渐变圆底，一只朝右的白鹌鹑，脖子上一个深靛色领结；圆外透明。"""
    defs = (gradient("cv-indigo", INDIGO, diagonal=True)
            + '<clipPath id="cv-disc"><circle cx="256" cy="256" r="256"/></clipPath>')
    bow = (f'<g fill="{BOW}"><path d="M74 100L52 89L52 111Z"/><path d="M74 100L96 89L96 111Z"/>'
           '<circle cx="74" cy="100" r="5.5"/></g>')
    beak = f'<path d="M47 57L30 64L46 69Z" fill="{BEAK}"/>'
    bird = quail("#ffffff", "#ffffff", wing=BUTLER_WING, eye=BOW) + beak + bow
    # 朝右：左右翻过来；占圆的约八成
    body = (f'<circle cx="256" cy="256" r="256" fill="url(#cv-indigo)"/>'
            f'<g clip-path="url(#cv-disc)"><g transform="translate(470 56) scale(-1.96 1.96)">{bird}</g></g>')
    return svg(body, defs, label="管家")


SVGS = {
    "web/client/src/cv/brand/covey.svg": brand_mark,
    "web/client/public/favicon.svg": brand_mark,
    "covey/assets/avatars/butler.svg": butler,
}
# (文件, 画哪张, 边长 px, 要不要透明)
PNGS = (
    ("web/client/public/favicon.png", brand_mark, 64, True),
    ("web/client/public/apple-touch-icon.png", app_icon, 180, False),
    ("web/client/public/icon-192.png", app_icon, 192, False),
    ("web/client/public/icon-512.png", app_icon, 512, False),
    ("web/client/public/icon-maskable-512.png", lambda: app_icon(0.8), 512, False),
    ("covey/assets/avatars/butler.png", butler, 480, True),
)


def write_svgs(root: Path) -> list[str]:
    changed = []
    for rel, draw in SVGS.items():
        path = root / rel
        text = draw()
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
            changed.append(rel)
    return changed


def stale(root: Path) -> list[str]:
    return [rel for rel, draw in SVGS.items() if not (root / rel).is_file() or (root / rel).read_text(encoding="utf-8") != draw()]


def render_pngs(root: Path, browser: str | None) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        chromium = pw.chromium.launch(**({"executable_path": browser} if browser else {}))
        try:
            for rel, draw, size, alpha in PNGS:
                page = chromium.new_page(viewport={"width": size, "height": size}, device_scale_factor=1)
                data = base64.b64encode(draw().encode("utf-8")).decode("ascii")
                page.set_content('<html><body style="margin:0;background:transparent">'
                                 f'<img src="data:image/svg+xml;base64,{data}" width="{size}" height="{size}" style="display:block">'
                                 '</body></html>')
                page.wait_for_function("document.images[0].complete")
                shot = page.screenshot(omit_background=alpha, clip={"x": 0, "y": 0, "width": size, "height": size})
                page.close()
                (root / rel).write_bytes(shot)
                print(f"{rel}  {size}x{size}  {(root / rel).stat().st_size} B")
        finally:
            chromium.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="只核对仓库里的 SVG，不写")
    parser.add_argument("--png", action="store_true", help="写完 SVG 再用无头 Chromium 渲 PNG（要 Playwright 和 Pillow）")
    parser.add_argument("--browser", help="Chromium 的可执行文件，不给用 Playwright 自带的")
    parser.add_argument("--root", default=str(ROOT), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = Path(args.root)
    if args.check:
        bad = stale(root)
        for rel in bad:
            print(f"{rel} 和 scripts/brand_icons.py 画的不一样：跑 python3 -B scripts/brand_icons.py --png", file=sys.stderr)
        return 1 if bad else 0
    for rel in write_svgs(root):
        print(f"{rel}  写了")
    if args.png:
        render_pngs(root, args.browser)
    return 0


if __name__ == "__main__":
    sys.exit(main())
