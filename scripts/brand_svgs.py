"""The SVGs of the repo's face, written from the code below: the mark (docs/media/brand/covey-mark.svg), the hero
banners (hero-{zh,en}-{dark,light}.svg) and the architecture diagrams (workflow-{zh,en}-{dark,light}.svg).

    python3 -B scripts/brand_svgs.py [/absolute/out/dir]      # default: docs/media/brand of this checkout

Change a word or a colour here and run it again; do not edit the SVGs by hand, the four variants of each must stay
alike. Text is SVG text in the reader's system fonts (no font files, no external references), so GitHub shows it in
an <img>. Demo data only. scripts/brand_assets.py draws the PNG cover and the GIF from these and the card sketches.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SANS = '-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC",sans-serif'
MONO = '"SF Mono",ui-monospace,"DejaVu Sans Mono",Menlo,Consolas,monospace'

# Shared double-quail vector geometry (same source shapes and colours as scripts/brand_icons.py).
_Q_BODY = (
    "M76 38C96 36 110 46 114 58C118 66 128 67 138 69C160 75 176 92 182 116L198 132L184 140"
    "C172 172 140 190 102 190C60 190 30 166 30 130C30 106 40 90 50 80C46 76 45 72 46 69L30 64L47 57"
    "C51 46 62 39 76 38Z"
)
_Q_STEM = "M80 39C80 28 76 19 68 13"
_Q_TUFT = "M68 13C59 5 45 9 47 19C49 28 63 27 68 13Z"
_Q_WING = "M96 112C122 100 154 110 166 134C142 150 112 146 96 112Z"

# Quiet editorial palette inspired by paper/ink minimalism paired with Covey's warm quail accent.
T = {
    "light": dict(
        bg="#ffffff",
        box="#f7f7f5",
        inner="#ffffff",
        frame="#1f2329",
        stroke="#dcdcd7",
        stroke2="#c8c8c2",
        core_bg="#fbf5ec",
        core_stroke="#e2c6a1",
        accent="#9a5624",
        accent_soft="#f4e6d4",
        text="#18181b",
        text2="#4b4b46",
        muted="#787872",
        arrow="#8a8a83",
        blue="#2461d6",
        green="#168a55",
        orange="#b45309",
    ),
    "dark": dict(
        bg="#0d1117",
        box="#151921",
        inner="#11151c",
        frame="#c9d1d9",
        stroke="#2b313c",
        stroke2="#3a4250",
        core_bg="#1d1812",
        core_stroke="#5c4329",
        accent="#e2a86e",
        accent_soft="#2d2217",
        text="#eef0f3",
        text2="#b8bec8",
        muted="#868d9a",
        arrow="#6e7684",
        blue="#58a6ff",
        green="#3dd68c",
        orange="#e2a86e",
    ),
}


def _quail(fill: str, line: str, wing: str = "", eye: str = "", edge: str = "") -> str:
    parts = []
    if edge:
        parts += [
            f'<path d="{_Q_BODY}" fill="{edge}" stroke="{edge}" stroke-width="7" stroke-linejoin="round"/>',
            f'<path d="{_Q_STEM}" fill="none" stroke="{edge}" stroke-width="11" stroke-linecap="round"/>',
            f'<path d="{_Q_TUFT}" fill="{edge}" stroke="{edge}" stroke-width="6" stroke-linejoin="round"/>',
        ]
    parts += [
        f'<path d="{_Q_BODY}" fill="{fill}"/>',
        f'<path d="{_Q_STEM}" fill="none" stroke="{line}" stroke-width="5" stroke-linecap="round"/>',
        f'<path d="{_Q_TUFT}" fill="{line}"/>',
    ]
    if wing:
        parts.append(f'<path d="{_Q_WING}" fill="{wing}"/>')
    if eye:
        parts.append(f'<circle cx="68" cy="62" r="4.5" fill="{eye}"/>')
    return "".join(parts)


def mark_svg() -> str:
    """The standalone circular double-quail brand mark (512x512 viewBox)."""
    cream = "#f4ecdf"
    defs = (
        '<linearGradient id="cv-front" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#a06a45"/><stop offset="1" stop-color="#6f4329"/></linearGradient>'
        '<linearGradient id="cv-back" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#e2bf96"/><stop offset="1" stop-color="#c9996b"/></linearGradient>'
        '<clipPath id="cv-disc"><circle cx="256" cy="256" r="256"/></clipPath>'
    )
    birds = (
        f'<g transform="translate(164 52) scale(1.45)">{_quail("url(#cv-back)", "#d9b088")}</g>'
        f'<g transform="translate(10 96) scale(1.92)">'
        f'{_quail("url(#cv-front)", "#8a5a3b", wing="#b07d54", eye="#2b1b12", edge=cream)}</g>'
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512" role="img" aria-label="Covey">'
        f'<defs>{defs}</defs><circle cx="256" cy="256" r="256" fill="{cream}"/>'
        f'<g clip-path="url(#cv-disc)">{birds}</g></svg>\n'
    )


def mark_group(x: float, y: float, size: float, uid: str) -> str:
    """Embed the circular double-quail mark at (x, y) scaled to size x size."""
    k = size / 512.0
    cream = "#f4ecdf"
    gf, gb, cp = f"cvf{uid}", f"cvb{uid}", f"cvc{uid}"
    defs = (
        f'<linearGradient id="{gf}" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#a06a45"/><stop offset="1" stop-color="#6f4329"/></linearGradient>'
        f'<linearGradient id="{gb}" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#e2bf96"/><stop offset="1" stop-color="#c9996b"/></linearGradient>'
        f'<clipPath id="{cp}"><circle cx="256" cy="256" r="256"/></clipPath>'
    )
    birds = (
        f'<g transform="translate(164 52) scale(1.45)">{_quail(f"url(#{gb})", "#d9b088")}</g>'
        f'<g transform="translate(10 96) scale(1.92)">'
        f'{_quail(f"url(#{gf})", "#8a5a3b", wing="#b07d54", eye="#2b1b12", edge=cream)}</g>'
    )
    return (
        f'<g transform="translate({x} {y}) scale({k:.6f})"><defs>{defs}</defs>'
        f'<circle cx="256" cy="256" r="256" fill="{cream}"/><g clip-path="url(#{cp})">{birds}</g></g>'
    )


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def txt(x: float, y: float, s: str, size: float, fill: str, weight: int = 400, anchor: str = "start",
        font: str = SANS, extra: str = "") -> str:
    return (
        f'<text x="{x}" y="{y}" font-family=\'{font}\' font-size="{size}" font-weight="{weight}" '
        f'fill="{fill}" text-anchor="{anchor}" {extra}>{esc(s)}</text>'
    )


def rect(x: float, y: float, w: float, h: float, r: float, fill: str, stroke: str | None = None,
         sw: float = 1.1, extra: str = "") -> str:
    st = f' stroke="{stroke}" stroke-width="{sw}"' if stroke else ""
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}"{st} {extra}/>'


# ---------------- hero ----------------


def hero(lang: str, th: str) -> str:
    c = T[th]
    zh = lang == "zh"
    W, H = 1200, 320
    tag = "一个人，带一支编程 Agent 队伍" if zh else "One person, a whole team of coding agents"
    sub = (
        "网页工作台与多端渠道 · 管家与专项负责人 · 分层记忆 · 统一主目录 · 定时回看 · 插件生态"
        if zh
        else "Web workbench & channels · Butler & leads · Scoped memory · Unified home · Revisits · Plugins & devices"
    )
    chips = (
        ["Claude Code", "Codex", "Antigravity", "dsh", "ACP"]
        if zh
        else ["Claude Code", "Codex", "Antigravity", "dsh", "ACP"]
    )
    s = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        f'role="img" aria-label="Covey: {esc(tag)}">'
    ]
    s.append(rect(0.5, 0.5, W - 1, H - 1, 18, c["bg"], c["stroke"], 1.2))
    s.append(mark_group(72, 66, 96, f"h{lang}{th}"))
    s.append(txt(192, 134, "Covey", 72, c["text"], 700, extra='letter-spacing="-1.5"'))
    s.append(txt(74, 204, tag, 30 if zh else 28, c["text"], 600))
    s.append(txt(74, 240, sub, 16 if zh else 14.5, c["muted"], 400))

    cx = 74
    for label in chips:
        w = int(len(label) * 7.8 + 24)
        s.append(rect(cx, 260, w, 28, 14, c["box"], c["stroke"], 1.0))
        s.append(txt(cx + w / 2, 279, label, 13, c["text2"], 500, "middle", MONO))
        cx += w + 10

    # Right preview card: three minimalist state pills matching Covey's real board language.
    rx, ry = 830, 44
    s.append(rect(rx, ry, 308, 232, 14, c["box"], c["stroke"], 1.1))
    s.append(txt(rx + 20, ry + 32, "看板 · 此刻" if zh else "Board · Now", 14, c["muted"], 600))
    rows = [
        ("T7", "等你" if zh else "Waiting", c["orange"], "登录后跳到哪里？" if zh else "Where to go after login?"),
        ("T8", "在做" if zh else "Running", c["blue"], "补订单接口集成测试" if zh else "Order API integration tests"),
        ("T6", "有结果" if zh else "Result", c["green"], "依赖升级完成，回归全过" if zh else "Dependencies upgraded, green"),
    ]
    for i, (tid, st_word, col, title) in enumerate(rows):
        yy = ry + 50 + i * 56
        s.append(rect(rx + 16, yy, 276, 46, 10, c["inner"], c["stroke"], 1.0))
        s.append(rect(rx + 26, yy + 12, 34, 22, 6, c["accent_soft"]))
        s.append(txt(rx + 43, yy + 27, tid, 12.5, c["accent"], 700, "middle", MONO))
        s.append(txt(rx + 70, yy + 27, title, 13.5 if zh else 12.5, c["text"], 500))
        s.append(f'<circle cx="{rx + 276}" cy="{yy + 23}" r="4.5" fill="{col}"/>')
    s.append("</svg>\n")
    return "\n".join(s)


# ---------------- architecture (workflow-*-*.svg) ----------------


def workflow(lang: str, th: str) -> str:
    """Compact widescreen editorial architecture diagram (960x468, ~2.05:1) matching the showcase stage."""
    zh = lang == "zh"
    L = (lambda a, b: a) if zh else (lambda a, b: b)
    pal = (
        dict(
            board="#f7f3ec",
            zone="#fbf8f3",
            card="#ffffff",
            stroke="#e6ded1",
            text="#2b2722",
            muted="#7a7065",
            accent="#c2643a",
            arrow="#8c8175",
        )
        if th == "light"
        else dict(
            board="#1d1c1a",
            zone="#22211e",
            card="#272623",
            stroke="#383632",
            text="#ede8e0",
            muted="#a19a90",
            accent="#d9814f",
            arrow="#928b82",
        )
    )
    W, H = 960, 468
    title = L("Covey 怎么运转", "How Covey works")
    s = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        f'role="img" aria-label="{esc(title)}">'
        f"<title>{esc(title)}</title>"
    ]
    s.append(
        "<defs>"
        f'<marker id="arr" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">'
        f'<path d="M0,1 L9,5 L0,9 z" fill="{pal["arrow"]}"/></marker>'
        f'<marker id="arra" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">'
        f'<path d="M0,1 L9,5 L0,9 z" fill="{pal["accent"]}"/></marker>'
        "</defs>"
    )
    s.append(rect(0.5, 0.5, W - 1, H - 1, 16, pal["board"], pal["stroke"], 1.0))

    def card(x: float, y: float, w: float, h: float, head: str, sub: str, accent: bool = False) -> None:
        stroke = pal["accent"] if accent else pal["stroke"]
        sw = 1.6 if accent else 1.0
        s.append(rect(x, y, w, h, 10, pal["card"], stroke, sw))
        s.append(txt(x + 18, y + (26 if h <= 60 else 28), head, 14.5, pal["text"], 600))
        s.append(txt(x + 18, y + (46 if h <= 60 else 49), sub, 12, pal["muted"]))

    def tier_label(y: float, label: str) -> None:
        s.append(
            f'<text x="38" y="{y}" font-family=\'{SANS}\' font-size="11.5" font-weight="600" '
            f'letter-spacing="0.08em" fill="{pal["muted"]}">{esc(label)}</text>'
        )

    def arrow(d: str, accent: bool = False, dash: bool = False) -> None:
        col = pal["accent"] if accent else pal["arrow"]
        mk = "arra" if accent else "arr"
        ds = ' stroke-dasharray="3.5 3.5"' if dash else ""
        s.append(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="1.25"{ds} marker-end="url(#{mk})"/>')

    # Tier 1: Entry (shared bidirectional zone wrapping Web + optional messaging channels)
    tier_label(70, L("入口", "ENTRY"))
    s.append(rect(96, 26, 768, 80, 12, pal["zone"], pal["stroke"], 1.0))
    card(112, 36, 356, 60, L("网页工作台", "Web workbench"), L("看全局、管设置，免飞书即可独立启动", "Desk board & settings, works stand-alone"))
    card(492, 36, 356, 60, L("消息渠道", "Messaging channels"), L("可选接入飞书、微信 1v1，手机上提醒、拍板", "Optional Feishu & WeChat 1:1 on your phone"))

    # Centered side-by-side bidirectional arrows between Entry and Team
    arrow("M460,108 V148", accent=True)
    s.append(txt(446, 132, L("说一句话", "Say one line"), 12, pal["accent"], 500, anchor="end"))
    arrow("M500,148 V108", accent=True)
    s.append(txt(514, 132, L("要拍板才找你", "Back to you for decisions"), 12, pal["accent"], 500))

    # Tier 2: Team
    tier_label(254, L("队伍", "TEAM"))
    s.append(rect(96, 152, 768, 198, 12, pal["zone"], pal["stroke"], 1.0))

    card(112, 190, 206, 64, L("管家", "Butler"), L("接话、派活", "Takes it, hands it out"), accent=True)
    card(378, 190, 206, 64, L("专项负责人", "Project lead"), L("拆活、盯到底", "Splits it, sees it through"))

    # Stacked ghost cards behind Topics xN
    s.append(rect(654, 198, 194, 62, 10, pal["zone"], pal["stroke"], 0.9))
    s.append(rect(649, 194, 194, 62, 10, pal["zone"], pal["stroke"], 1.0))
    card(644, 190, 194, 64, L("话题 ×N", "Topics ×N"), L("各干各的", "Each on its own"))

    arrow("M320,222 H374")
    arrow("M586,222 H640")
    arrow("M215,188 C215,168 741,168 741,187", dash=True)
    s.append(txt(480, 169, L("小事直派", "Small jobs go direct"), 11, pal["muted"], 500, anchor="middle"))

    card(112, 276, 356, 58, L("记忆", "Memory"), L("有出处、要审核", "Sourced, reviewed"))
    card(492, 276, 356, 58, L("回看", "Revisits"), L("到点或条件满足再看", "On time or on a condition"))

    # Arrow: Team -> Run
    arrow("M480,352 V384")
    s.append(txt(494, 372, L("从主目录出发", "From one home directory"), 12, pal["muted"], 500))

    # Tier 3: Run
    tier_label(422, L("执行", "RUN"))
    s.append(rect(96, 388, 768, 58, 12, pal["card"], pal["stroke"], 1.0))
    s.append(
        txt(480, 413, "Claude Code · Codex · Antigravity · DeepSeek Harness · ACP", 14 if zh else 13.5, pal["text"], 600, anchor="middle")
    )
    s.append(txt(480, 434, L("本机 · 远端设备 · 标准插件扩展", "This machine · remote devices · plugins"), 12, pal["muted"], anchor="middle"))

    s.append("</svg>\n")
    return "\n".join(s)


def write_all(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for lang in ("zh", "en"):
        for th in ("dark", "light"):
            (out / f"hero-{lang}-{th}.svg").write_text(hero(lang, th), encoding="utf-8")
            (out / f"workflow-{lang}-{th}.svg").write_text(workflow(lang, th), encoding="utf-8")
    (out / "covey-mark.svg").write_text(mark_svg(), encoding="utf-8")


def main() -> int:
    write_all(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs/media/brand")
    return 0


if __name__ == "__main__":
    sys.exit(main())
