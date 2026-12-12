"""The GitHub face of the repo, drawn again from files in it: the share cover (docs/media/brand/social-preview.png),
the framed web showcase images (docs/media/showcase/*.png), and the flow animation in four files
(docs/media/demo/flow-{zh,en}-{light,dark}.gif). The SVGs in docs/media/brand come from scripts/brand_svgs.py.

    <python with Playwright> -B scripts/brand_assets.py social   --out /absolute/docs/media [--browser /absolute/chrome]
    <python with Playwright> -B scripts/brand_assets.py showcase --out /absolute/docs/media [--shots /absolute/shots] [--browser /absolute/chrome]
    <python with Playwright> -B scripts/brand_assets.py panels   --work /absolute/dir        [--browser /absolute/chrome]
    <python with Pillow>     -B scripts/brand_assets.py demo     --out /absolute/docs/media --work /absolute/dir
                                                                [--font /absolute/NotoSansCJK-Regular.ttc]
    --out is the docs/media directory to write into (brand/, showcase/ and demo/ below it); --shots defaults to
    docs/media/screenshots of this checkout.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BG = "#1a1917"
STAGE = {
    "light": ("#f4efe6", "#e3dacb", "#ffffff", "0 12px 32px rgba(60,40,20,.08)"),
    "dark": ("#1a1917", "#2e2c29", "#121316", "0 14px 36px rgba(0,0,0,.38)"),
}
# (slug, light_shot, dark_shot, visible_css_height, bottom_pad) — crop height avoids half-cut lines at the bottom edge.
SHOWCASE_SINGLE = (
    ("project", "11-web-project.png", "11-web-project-dark.png", 830, 0),
    ("workspace", "16-web-workspace-light.png", "16-web-workspace-dark.png", 764, 0),
    ("memory", "15-web-memory-light.png", "15-web-memory-dark.png", 744, 18),
    ("schedules", "17-web-schedules-light.png", "17-web-schedules-dark.png", 830, 0),
)


def mark_svg() -> str:
    return (ROOT / "docs/media/brand/covey-mark.svg").read_text(encoding="utf-8")


def social_html(shots: Path) -> str:
    board = (shots / "10-web-board.png").as_uri()
    phone = (shots / "14-web-phone-topic-dark.png").as_uri()
    return f"""<!doctype html><meta charset=utf-8><style>
*{{box-sizing:border-box}}body{{margin:0;width:1280px;height:640px;overflow:hidden;background:{BG};position:relative;
font-family:-apple-system,"PingFang SC","Noto Sans CJK SC","Microsoft YaHei",sans-serif;color:#ede8e0}}
.brand{{position:absolute;left:56px;top:118px;display:flex;align-items:center;gap:20px}}
.brand svg{{width:78px;height:78px;display:block;border-radius:50%}}
.brand b{{font:700 74px/1 -apple-system,"PingFang SC","Helvetica Neue",sans-serif;letter-spacing:-2px}}
.zh{{position:absolute;left:58px;top:244px;font-size:31px;font-weight:600;letter-spacing:-.2px;width:448px;line-height:1.35}}
.en{{position:absolute;left:58px;top:344px;font:400 19.5px/1.48 -apple-system,"Helvetica Neue",sans-serif;color:#a19a90;width:440px}}
.sub{{position:absolute;left:58px;bottom:56px;font:500 14.5px/1 "SF Mono",ui-monospace,monospace;color:#8c857c}}
.board{{position:absolute;left:536px;top:64px;width:512px;height:320px;border-radius:12px;border:1px solid #32302d;
box-shadow:0 16px 40px rgba(0,0,0,.45);object-fit:cover;object-position:left top}}
.phone{{position:absolute;left:1072px;top:174px;width:160px;height:346px;border-radius:20px;border:1px solid #383632;
box-shadow:0 18px 44px rgba(0,0,0,.55);object-fit:cover;object-position:center top}}
</style>
<img class=board src="{board}" alt="">
<img class=phone src="{phone}" alt="">
<div class=brand>{mark_svg()}<b>Covey</b></div>
<div class=zh>一个人，带一支编程 Agent 队伍</div>
<div class=en>One person, a team of coding agents. Web workbench and Feishu.</div>
<div class=sub>Claude Code · Codex · Antigravity · DeepSeek Harness · ACP</div>"""


def showcase_hero_html(board: Path, phone: Path, theme: str) -> str:
    bg, edge, _, shadow = STAGE[theme]
    return f"""<!doctype html><meta charset=utf-8><style>
*{{box-sizing:border-box}}body{{margin:0;width:1440px;height:744px;overflow:hidden;background:{bg};position:relative}}
.desk{{position:absolute;left:56px;top:56px;width:1012px;height:632px;border-radius:12px;border:1px solid {edge};
box-shadow:{shadow};object-fit:cover;object-position:left top;display:block}}
.mob{{position:absolute;left:1106px;top:86px;width:278px;height:602px;border-radius:26px;border:1px solid {edge};
box-shadow:{shadow};object-fit:cover;object-position:center top;display:block}}
</style>
<img class=desk src="{board.as_uri()}" alt="">
<img class=mob src="{phone.as_uri()}" alt="">"""


def showcase_single_html(shot: Path, theme: str, img_h: int, bottom_pad: int) -> tuple[str, int]:
    bg, edge, surface, shadow = STAGE[theme]
    frame_h = img_h + bottom_pad
    canvas_h = frame_h + 112
    html = f"""<!doctype html><meta charset=utf-8><style>
*{{box-sizing:border-box}}body{{margin:0;width:1440px;height:{canvas_h}px;overflow:hidden;background:{bg};position:relative}}
.frame{{position:absolute;left:56px;top:56px;width:1328px;height:{frame_h}px;border-radius:12px;border:1px solid {edge};
box-shadow:{shadow};overflow:hidden;background:{surface}}}
.frame img{{width:1328px;height:{img_h}px;object-fit:cover;object-position:left top;display:block}}
</style>
<div class=frame><img src="{shot.as_uri()}" alt=""></div>"""
    return html, canvas_h


def make_showcase(out: Path, shots: Path, browser: str | None) -> list[Path]:
    """Render editorial warm-paper / warm-charcoal framed README showcase PNGs."""
    from playwright.sync_api import sync_playwright
    dest_dir = out / "showcase"
    dest_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=browser) if browser else p.chromium.launch()
            for theme in ("light", "dark"):
                board = shots / ("10-web-board-light.png" if theme == "light" else "10-web-board.png")
                phone = shots / f"14-web-phone-topic-{theme}.png"
                html_file = tmp_dir / f"hero-{theme}.html"
                html_file.write_text(showcase_hero_html(board, phone, theme), encoding="utf-8")
                page = b.new_page(viewport={"width": 1440, "height": 744}, device_scale_factor=1.5)
                page.goto(html_file.as_uri())
                page.wait_for_timeout(200)
                dest = dest_dir / f"hero-{theme}.png"
                page.screenshot(path=str(dest))
                page.close()
                written.append(dest)
            for name, light_name, dark_name, img_h, bottom_pad in SHOWCASE_SINGLE:
                for theme, fname in (("light", light_name), ("dark", dark_name)):
                    html_doc, canvas_h = showcase_single_html(shots / fname, theme, img_h, bottom_pad)
                    html_file = tmp_dir / f"{name}-{theme}.html"
                    html_file.write_text(html_doc, encoding="utf-8")
                    page = b.new_page(viewport={"width": 1440, "height": canvas_h}, device_scale_factor=1.5)
                    page.goto(html_file.as_uri())
                    page.wait_for_timeout(200)
                    dest = dest_dir / f"{name}-{theme}.png"
                    page.screenshot(path=str(dest))
                    page.close()
                    written.append(dest)
            b.close()
    return written


def make_social(out: Path, shots: Path, browser: str | None) -> Path:
    from playwright.sync_api import sync_playwright
    dest = out / "brand" / "social-preview.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        page_file = Path(tmp) / "social.html"
        page_file.write_text(social_html(shots), encoding="utf-8")
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=browser) if browser else p.chromium.launch()
            page = b.new_page(viewport={"width": 1280, "height": 640})
            page.goto(page_file.as_uri())
            page.wait_for_timeout(300)
            page.screenshot(path=str(dest))
            b.close()
    try:  # shrink the palette only when the file is over the 1 MB limit of the share cover
        if dest.stat().st_size > 1_000_000:
            from PIL import Image
            Image.open(dest).convert("RGB").quantize(256).save(dest, optimize=True)
    except ImportError:
        pass
    return dest


# ---- the animation -------------------------------------------------------------------------------------------

W, BAR, PANEL_H, PAD = 640, 38, 430, 8
HEIGHT = BAR + PANEL_H + PAD
TITLES = {
    "zh": ["你在私聊里说一句话", "管家接话，开出话题 T7", "T7 遇到分叉，问题卡等你拍板", "点一下选项，就提交了", "结论和产物带回私聊"],
    "en": ["You say one sentence in the chat", "The butler opens topic T7", "T7 hits a fork: a question waits for you",
           "One tap on an option submits it", "The result and artifacts come back"],
}
THEMES = {  # page, text, muted, panel border, accent
    "light": ((255, 255, 255), (31, 35, 41), (110, 119, 129), (208, 215, 222), (75, 82, 224)),
    "dark": ((13, 17, 23), (237, 238, 241), (125, 133, 144), (48, 54, 61), (124, 131, 255)),
}
# What each scene changes on the demo page (docs/demo/index.html) before its panel is shot: the same cards at 1x, one scale.
SCENES = {
    "a": (1, "document.querySelectorAll('#step-1 .page > *').forEach((e, i) => {"
             "if (e.classList.contains('time')) e.style.display = 'none'; else if (i > 0) e.style.visibility = 'hidden'})"),
    "b": (1, "document.querySelectorAll('#step-1 .time, #step-1 .who').forEach(e => e.style.display = 'none')"),
    "c": (2, "document.querySelectorAll('#step-2 .time, #step-2 .who').forEach(e => e.style.display = 'none');"
             "document.querySelectorAll('#step-2 .phead.follow').forEach(e => {"
             "if (e.innerText.includes('怎么回答')) e.parentElement.style.display = 'none'})"),
    "d": (3, "var p = document.querySelector('#step-3 .page');"
             "p.querySelectorAll('.time').forEach(e => e.style.display = 'none'); p.querySelector('.msg').style.display = 'none'"),
}

def make_panels(work: Path, browser: str | None) -> Path:
    """Shoot the four scenes' chat panels (624 x PANEL_H, 1x) from the demo page into work/panels, with the option button's box."""
    from playwright.sync_api import sync_playwright
    dest = work / "panels"
    dest.mkdir(parents=True, exist_ok=True)
    boxes = {}
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=browser) if browser else p.chromium.launch()
        for name, (step, js) in SCENES.items():
            page = b.new_page(viewport={"width": 700, "height": 900})
            page.goto((ROOT / "docs/demo/index.html").as_uri())
            page.add_style_tag(content=f".demo .page{{width:624px;max-width:none;height:{PANEL_H}px;padding:8px 12px 4px;overflow:hidden}}"
                               "#ask-open .btn.pick{box-shadow:none}")  # no option looks chosen before the click
            page.evaluate(f"show({step})")
            page.evaluate(js)
            if name in ("a", "b"):  # the card's second fold (本轮请求) stays out of the frame
                page.evaluate("document.querySelectorAll('#step-1 .phead').forEach(e => {"
                              "if (e.innerText.trim() == '本轮请求') e.parentElement.style.display = 'none'})")
            el = page.query_selector(f"#step-{step} .page")
            el.screenshot(path=str(dest / f"{name}.png"))
            if name == "c":
                r, q = el.bounding_box(), page.query_selector("#ask-open .btn.pick").bounding_box()
                boxes["pick"] = [round(q["x"] - r["x"]), round(q["y"] - r["y"]), round(q["x"] - r["x"] + q["width"]),
                                 round(q["y"] - r["y"] + q["height"])]
            page.close()
        b.close()
    (dest / "boxes.json").write_text(json.dumps(boxes), encoding="utf-8")
    return dest


def make_demo(out: Path, work: Path, font_path: str) -> list[Path]:
    """The four GIFs flow-{zh,en}-{light,dark}.gif from the panels `panels` shot."""
    from PIL import Image, ImageDraw, ImageFont
    ttc = font_path.endswith(".ttc")
    title_font = ImageFont.truetype(font_path, 17, index=2) if ttc else ImageFont.truetype(font_path, 17)
    num_font = ImageFont.truetype(font_path, 16, index=2) if ttc else ImageFont.truetype(font_path, 16)
    small = ImageFont.truetype(font_path, 13, index=2) if ttc else ImageFont.truetype(font_path, 13)
    panels = {k: Image.open(work / "panels" / f"{k}.png").convert("RGB") for k in "abcd"}
    box = json.loads((work / "panels" / "boxes.json").read_text(encoding="utf-8"))["pick"]
    (out / "demo").mkdir(parents=True, exist_ok=True)
    written = []
    for lang in ("zh", "en"):
        for theme, (page_bg, ink, muted, edge, accent) in THEMES.items():
            def scene(img: Image.Image, step: int, text: str, hl: bool = False, cursor: tuple[int, int] | None = None) -> Image.Image:
                fr = Image.new("RGB", (W, HEIGHT), page_bg)
                d = ImageDraw.Draw(fr)
                d.rounded_rectangle((PAD, 7, PAD + 24, 7 + 24), 7, fill=accent)
                d.text((PAD + 12, 19), str(step), font=num_font, fill="white" if theme == "light" else (13, 17, 23), anchor="mm")
                d.text((PAD + 36, 19), text, font=title_font, fill=ink, anchor="lm")
                d.text((W - PAD, 19), "Covey · demo", font=small, fill=muted, anchor="rm")
                im = img.copy()
                if hl:
                    ImageDraw.Draw(im, "RGBA").rounded_rectangle(box, 6, fill=(75, 82, 224, 46), outline=(75, 82, 224), width=2)
                mask = Image.new("L", im.size, 0)
                ImageDraw.Draw(mask).rounded_rectangle((0, 0, im.width - 1, im.height - 1), 12, fill=255)
                fr.paste(im, (PAD, BAR), mask)
                d.rounded_rectangle((PAD - 1, BAR - 1, PAD + im.width, BAR + im.height), 13, outline=edge, width=1)
                if cursor:
                    cx, cy = cursor[0] + PAD, cursor[1] + BAR
                    d.polygon([(cx, cy), (cx, cy + 20), (cx + 5, cy + 15), (cx + 9, cy + 23), (cx + 12, cy + 21), (cx + 8, cy + 14),
                               (cx + 15, cy + 14)], fill=(31, 35, 41), outline="white")
                return fr
            t = TITLES[lang]
            s1, s2 = scene(panels["a"], 1, t[0]), scene(panels["b"], 2, t[1])
            s3 = scene(panels["c"], 3, t[2])
            bx, by = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
            path = [(bx + 260, by + 120), (bx + 150, by + 70), (bx + 60, by + 30), (bx + 10, by + 8)]
            moves = [scene(panels["c"], 3, t[2], cursor=q) for q in path]
            click = scene(panels["c"], 3, t[3], hl=True, cursor=(bx + 10, by + 8))
            s4 = scene(panels["d"], 4, t[4])
            # Step 1 -> 2 is one scene: T7's row appears where it will stay (one half-way frame); the rest are plain cuts.
            frames = [(s1, 1500), (Image.blend(s1, s2, 0.5), 80), (s2, 2200), (s3, 3000)]
            frames += [(m, 120) for m in moves] + [(click, 1100), (s4, 4000)]
            sheet = Image.new("RGB", (W, HEIGHT * 4))
            for k, im in enumerate((s2, s3, click, s4)):
                sheet.paste(im, (0, HEIGHT * k))
            pal = sheet.quantize(colors=192, method=Image.Quantize.FASTOCTREE, kmeans=3)  # orange, red and green keep apart
            quant = [im.quantize(palette=pal, dither=Image.Dither.NONE) for im, _ in frames]
            dest = out / "demo" / f"flow-{lang}-{theme}.gif"
            quant[0].save(dest, save_all=True, append_images=quant[1:], duration=[ms for _, ms in frames], loop=0, optimize=True,
                          disposal=1)
            written.append(dest)
    return written


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["social", "showcase", "panels", "demo"])
    ap.add_argument("--out", help="absolute docs/media directory to write into (social, showcase, demo)")
    ap.add_argument("--work", help="absolute directory the panels are shot into (panels) and read from (demo)")
    ap.add_argument("--shots", default=str(ROOT / "docs/media/screenshots"))
    ap.add_argument("--browser", help="absolute path of a Chromium or headless_shell")
    ap.add_argument("--font", default="/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")
    a = ap.parse_args()
    shots = Path(a.shots)
    if a.what == "panels":
        if not a.work:
            ap.error("panels needs --work")
        print(make_panels(Path(a.work), a.browser))
        return 0
    if not a.out:
        ap.error(f"{a.what} needs --out")
    if a.what == "social":
        written = [make_social(Path(a.out), shots, a.browser)]
    elif a.what == "showcase":
        written = make_showcase(Path(a.out), shots, a.browser)
    else:
        if not a.work:
            ap.error("demo needs --work (the directory panels shot into)")
        written = make_demo(Path(a.out), Path(a.work), a.font)
    for dest in written:
        print(f"{dest} {dest.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
