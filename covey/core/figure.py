"""``covey figure`` (图解, docs/usage.md 图解): ``guide`` prints how a figure is drawn and put in a reply
(assets/figure/guide.md); ``render`` turns an HTML fragment into the PNG of each of its states and prints the
```figure block that shows them (core/rich_md.py figure, cards/rich_body.py, the web page's RichBody).

A fragment is the figure alone (``<div class="fig">`` and its script). Each state's page is it under the stylesheet
(assets/figure/figure.css) and ``window.FIG`` (the state's value under the ``--vary`` name, and ``theme``), shot by
core/figure_shot.py under the interpreter that has Playwright, away from any network and file. Its Chinese comes from the
machine's fonts, or from the font files under ``<data root>/fonts`` (FONT_FOLDER) through a fontconfig file of its own.
Standard library only."""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from html import escape  # Not xml.sax.saxutils: it imports urllib.request, which a task runner does not load.

from covey.core import browser_env
from covey.core import env as cenv
from covey.core import figure_native
from covey.core.rich_md import MAX_STATES

ASSETS = Path(__file__).resolve().parents[1] / "assets" / "figure"
SHOT = Path(__file__).resolve().with_name("figure_shot.py")
FONT_FOLDER = "fonts"  # Under the data root: a font file that has Chinese, for a machine whose fonts have none.
FONT_SUFFIXES = (".ttf", ".otf", ".ttc")
FONTCONFIG = ".fontconfig"  # In FONT_FOLDER: the fontconfig file that adds it, and its cache.
WIDTH, SCALE = 320, 3  # A phone's card is about 290px wide (docs/cards.md); three pixels each stays sharp on a desktop's.
CANVAS_MAX_BYTES = 48 * 1024  # Max UTF-8 fragment HTML synced to the web sandbox canvas (data contract v89).
MAX_LABEL = 8
PAGE_MS = 15000
SANS = '"Noto Sans SC", "Noto Sans CJK SC", "Source Han Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif'
MONO = '"JetBrains Mono", "DejaVu Sans Mono", "Noto Sans Mono", ui-monospace, monospace'
THEMES = ("light", "dark")
WHOLE_PAGE = re.compile(r"<\s*(!doctype|html|head|body)\b", re.IGNORECASE)
_VARY_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")
LOG = logging.getLogger(__name__)


def mark_of(png) -> Path:
    """The file beside ``png`` that says ``covey figure`` drew it: the sha256 of its bytes."""
    png = Path(png)
    return png.with_name(f".{png.name}.figure")


def canvas_mark_of(png) -> Path:
    """The sidecar beside the default state's ``png`` holding verified responsive HTML for the web sandbox canvas."""
    png = Path(png)
    return png.with_name(f".{png.name}.canvas.json")


def digest(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _verified_digest(path) -> str | None:
    """Return sha256 hex digest if ``path`` is an absolute file matching its ``.figure`` mark, else None."""
    png = Path(path)
    try:
        if not (png.is_absolute() and png.is_file()):
            return None
        expected = mark_of(png).read_text(encoding="utf-8").strip()
        actual = digest(png)
        return actual if expected == actual else None
    except (OSError, UnicodeDecodeError):
        return None


def made(path) -> bool:
    """Whether ``path`` is a picture ``covey figure`` drew and nobody changed since (its ``mark_of`` holds its sha256):
    the only local file a figure uploads (feishu/outgoing_images.py figure_images, app/web/web_collect.py _resolve_figures),
    so a figure cannot carry another file of the machine to Feishu or the page."""
    return _verified_digest(path) is not None


def read_canvas(path) -> dict | None:
    """Verified canvas sidecar bound to ``path`` via matching ``png_sha256`` (and ``made(path)``), or None if absent/invalid."""
    png = Path(path)
    sha = _verified_digest(png)
    if sha is None:
        return None
    sidecar = canvas_mark_of(png)
    if not sidecar.is_file():
        return None
    try:
        raw = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        LOG.warning("忽略损坏的图解源码 %s：%s", sidecar.name, type(exc).__name__)
        return None
    ver = raw.get("v") if isinstance(raw, dict) else None
    if not isinstance(raw, dict) or ver not in (1, 2):
        LOG.warning("忽略格式不符的图解源码 %s", sidecar.name)
        return None
    if str(raw.get("png_sha256") or "") != sha:
        LOG.warning("忽略校验和不匹配的图解源码 %s", sidecar.name)
        return None
    kind = str(raw.get("kind") or "sandbox").strip().lower()
    states = []
    for item in raw.get("states") if isinstance(raw.get("states"), list) else ():
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        value = str(item.get("value") or "").strip()
        if len(label) > MAX_LABEL or len(value) > MAX_LABEL:
            continue
        states.append({"label": label, "value": value})
        if len(states) >= MAX_STATES:
            break
    pick = raw.get("pick")
    pick = pick if isinstance(pick, int) and not isinstance(pick, bool) and 0 <= pick < max(1, len(states)) else 0
    theme = str(raw.get("theme") or "light")
    if theme not in THEMES:
        theme = "light"
    caption = " ".join(str(raw.get("caption") or "").split())
    if len(caption) > 200:
        caption = caption[:199] + "…"
    if kind == "native":
        try:
            spec = figure_native.parse_native_spec(raw.get("spec"), caption_override=caption, max_bytes=CANVAS_MAX_BYTES)
        except ValueError as exc:
            LOG.warning("忽略无效的原生图解规格 %s：%s", sidecar.name, exc)
            return None
        return {
            "kind": "native",
            "caption": spec["caption"],
            "spec": spec,
            "states": states,
            "pick": pick,
            "theme": theme,
        }
    if kind != "sandbox":
        LOG.warning("忽略未知类型的图解源码 %s：%s", sidecar.name, kind)
        return None
    html = raw.get("html")
    if not isinstance(html, str) or not html.strip() or len(html.encode("utf-8")) > CANVAS_MAX_BYTES:
        LOG.warning("忽略空或超限的图解源码 %s", sidecar.name)
        return None
    if WHOLE_PAGE.search(html):
        LOG.warning("忽略含整页标签的图解源码 %s", sidecar.name)
        return None
    vary_name = str(raw.get("vary_name") or "").strip()
    if vary_name and not _VARY_NAME.fullmatch(vary_name):
        vary_name = ""
    return {
        "kind": "sandbox",
        "caption": caption,
        "html": html,
        "vary_name": vary_name,
        "states": states,
        "pick": pick,
        "theme": theme,
    }


def enabled() -> bool:
    """图解默认对所有话题开启（app/prompts.py）。"""
    return True


class FigureError(Exception):
    """What stops a render, in words for the model; ``code`` the command's exit."""

    def __init__(self, words, code=1) -> None:
        super().__init__(words)
        self.code = code


@dataclasses.dataclass(frozen=True)
class State:
    label: str  # "" for a figure of one state.
    value: str
    png: Path


def states_of(fragment, vary="", default="") -> tuple:
    """(states, index of the default) of the fragment at ``fragment``: one per value of ``vary`` (``name=v1,v2``), its
    PNG beside the fragment, or one state without a label."""
    stem = fragment.with_suffix("")
    if not vary:
        if default:
            raise FigureError("--default 要和 --vary 一起用", 2)
        return (State("", "", stem.with_name(stem.name + ".png")),), 0
    name, _, listed = vary.partition("=")
    values = [value.strip() for value in listed.split(",")]
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name.strip()) or not all(values):
        raise FigureError("--vary 写成 名字=值1,值2,…（名字是英文字母、数字、下划线，值不能空）", 2)
    if not 2 <= len(values) <= MAX_STATES:
        raise FigureError(f"--vary 要 2 到 {MAX_STATES} 个值（现在 {len(values)} 个）", 2)
    if len(set(values)) != len(values):
        raise FigureError("--vary 的值有重复", 2)
    long = [value for value in values if len(value) > MAX_LABEL or "|" in value]
    if long:
        raise FigureError(f"--vary 的值就是按钮上的字，最多 {MAX_LABEL} 个字、不能有竖线：{'、'.join(long)}", 2)
    if default and default not in values:
        raise FigureError(f"--default {default} 不在 --vary 的值里", 2)
    states = tuple(State(value, value, stem.with_name(f"{stem.name}-{n}.png")) for n, value in enumerate(values, 1))
    return states, values.index(default) if default else 0


def font_folder(data_root) -> Path | None:
    """``<data root>/fonts`` when it holds a font file (one that has Chinese is put there for figures)."""
    folder = Path(data_root) / FONT_FOLDER
    if folder.is_dir() and any(path.suffix.lower() in FONT_SUFFIXES for path in folder.iterdir()):
        return folder
    return None


def fontconfig(folder) -> Path:
    """A fontconfig file that adds ``folder`` to the machine's fonts, written in it (its cache beside it)."""
    home = folder / FONTCONFIG
    home.mkdir(exist_ok=True)
    conf = home / "fonts.conf"
    text = ('<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n<fontconfig>\n'
            '  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>\n'
            f"  <dir>{escape(str(folder))}</dir>\n  <cachedir>{escape(str(home / 'cache'))}</cachedir>\n</fontconfig>\n")
    if not conf.is_file() or conf.read_text(encoding="utf-8") != text:
        fresh = home / f"fonts.conf.{os.getpid()}"  # Two renders at once never read half a file.
        fresh.write_text(text, encoding="utf-8")
        os.replace(fresh, conf)
    return conf


def system_has_chinese() -> bool:
    """Whether fontconfig knows a font that has Chinese (no fc-list: it cannot be told, so no)."""
    if not shutil.which("fc-list"):
        return False
    try:
        listed = subprocess.run(["fc-list", ":lang=zh", "family"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return bool(listed.stdout.strip())


def page(fragment_text, css, state, name, theme) -> str:
    """The whole document of one state: the stylesheet first, then ``window.FIG``, then the fragment."""
    params = {name: state.value} if name else {}
    script = ("window.FIG = " + json.dumps({**params, "theme": theme}, ensure_ascii=False).replace("</", "<\\/") + ";"
              "window.COVEY_CANVAS = window.COVEY_CANVAS || {select(){}};")
    return ("<!doctype html><html><head><meta charset=\"utf-8\">"
            f"<style>:root {{ --sans: {SANS}; --mono: {MONO}; }}</style><style>{css}</style></head>"
            f"<body class=\"covey-shot\" data-theme=\"{theme}\"><script>{script}</script>\n{fragment_text}\n</body></html>")


def block(caption, states, pick) -> str:
    """The ```figure block of the rendered ``states`` (core/rich_md.py figure)."""
    if len(states) == 1:
        rows = [str(states[0].png)]
    else:
        rows = [f"{state.label} | {state.png}" + (" | 默认" if n == pick else "") for n, state in enumerate(states)]
    return "\n".join(["```figure", caption, *rows, "```"])


def shoot(pages, conf, python, timeout, width=WIDTH, scale=SCALE) -> list:
    """The answers of core/figure_shot.py for ``pages`` ([{html, png}]), its fonts the machine's and those ``conf`` (a
    fontconfig file, or None) adds; the whole run stopped (its process group) past ``timeout`` seconds. ``width`` and
    ``scale``: the page's width in CSS pixels and device pixels per CSS pixel (the 用量战报 shoots a 900-wide poster at 2,
    app/panels/usage_report.py)."""
    env = dict(os.environ)
    browser_env.apply(env)
    if conf is not None:
        env["FONTCONFIG_FILE"] = str(conf)
    executable = cenv.get(browser_env.EXECUTABLE, "", env)  # A Chrome or Chromium the machine has (./install found it).
    job = json.dumps({"pages": pages, "width": width, "scale": scale, "timeout_ms": PAGE_MS, "executable": executable})
    process = subprocess.Popen([python, "-I", str(SHOT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, env=env, start_new_session=True)
    try:
        out, err = process.communicate(job, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # Ended on its own just now.
        process.communicate()
        raise FigureError(f"出图超过 {timeout} 秒没完成（图里的脚本可能死循环了），已停掉") from None
    if process.returncode != 0:
        last = (err.strip().splitlines() or ["没有输出"])[-1]
        last = last if len(last) <= 300 else last[:299] + "…"
        raise FigureError(f"出图的浏览器没能跑完：{last}")
    try:
        return json.loads(out)["pages"]
    except (ValueError, KeyError, TypeError):
        raise FigureError("出图的浏览器回的不是预期的结果") from None


def render(fragment, caption="", vary="", default="", theme="light", data_root=None) -> tuple:
    """Render an HTML fragment or structured native JSON spec at ``fragment``: (the ```figure block, warnings)."""
    from covey.core.paths import data_home

    fragment = Path(fragment).expanduser().resolve()
    caption = " ".join(str(caption or "").split())
    if theme not in THEMES:
        raise FigureError("--theme 只能是 light 或 dark", 2)
    try:
        text = fragment.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise FigureError(f"读不了片段 {fragment}：{type(exc).__name__}", 2) from None

    is_native = fragment.suffix.lower() == ".json" or text.lstrip().startswith("{")
    native_spec: dict | None = None
    name = ""
    if is_native:
        if vary:
            raise FigureError("结构化 JSON 视图不需要 --vary，请直接写在 JSON 的 views 字段里", 2)
        try:
            raw_json = json.loads(text)
            native_spec = figure_native.parse_native_spec(raw_json, caption_override=caption, max_bytes=CANVAS_MAX_BYTES)
            raw_states, pick = figure_native.native_states(native_spec, fragment, default=default)
        except (ValueError, TypeError) as exc:
            raise FigureError(f"结构化图解 JSON 校验未通过：{exc}", 2) from None
        caption = native_spec["caption"]
        states = tuple(State(label, value, png) for label, value, png in raw_states)
    else:
        if not caption:
            raise FigureError("--caption 要写一句话说明这张图（飞书预览和纯文字的地方只显示它）", 2)
        if WHOLE_PAGE.search(text):
            raise FigureError("片段只写 <div class=\"fig\">…</div> 和脚本，不写 <html>、<head>、<body>、<!doctype>", 2)
        states, pick = states_of(fragment, vary, default)
        name = vary.partition("=")[0].strip()

    python = browser_env.playwright_python()
    if python is None:
        raise FigureError("这台机器没有装 Playwright 的 Python（COVEY_PLAYWRIGHT_PYTHON，或数据根下 proxy-web/venv），出不了图；"
                          "改用文字说明", 2)
    root = Path(data_home() if data_root is None else data_root)
    folder = font_folder(root)
    if folder is None and not system_has_chinese():
        raise FigureError(f"这台机器没有中文字体，出的图会是方块：把一个中文字体文件（如 Noto Sans SC 的 ttf）放进 "
                          f"{root / FONT_FOLDER}/ 再试，或改用文字说明", 2)
    css = (ASSETS / "figure.css").read_text(encoding="utf-8")
    if native_spec is not None:
        pages = [
            {"html": page(figure_native.render_native_html(native_spec, idx), css, state, "", theme), "png": str(state.png)}
            for idx, state in enumerate(states)
        ]
    else:
        pages = [{"html": page(text, css, state, name, theme), "png": str(state.png)} for state in states]
    found = shoot(pages, fontconfig(folder) if folder else None, python, 30 + 20 * len(pages))
    failed = [row["error"] for row in found if not row.get("ok")]
    if failed:
        raise FigureError("\n".join(failed))
    digests: dict[Path, str] = {}
    for state in states:  # What a figure may upload (``made``).
        if not state.png.is_file():
            raise FigureError(f"出图的浏览器说出好了，却没有 {state.png}")
        sha = digest(state.png)
        digests[state.png] = sha
        mark_of(state.png).write_text(sha + "\n", encoding="utf-8")
        canvas_mark_of(state.png).unlink(missing_ok=True)
    default_png = states[pick].png
    sidecar = canvas_mark_of(default_png)
    if native_spec is not None:
        payload = {
            "v": 2,
            "kind": "native",
            "png_sha256": digests[default_png],
            "caption": caption,
            "spec": native_spec,
            "states": [{"label": state.label, "value": state.value} for state in states],
            "pick": pick,
            "theme": theme,
        }
        fresh = sidecar.with_name(f"{sidecar.name}.{os.getpid()}.tmp")
        fresh.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(fresh, sidecar)
    elif len(text.encode("utf-8")) <= CANVAS_MAX_BYTES:
        payload = {
            "v": 1,
            "kind": "sandbox",
            "png_sha256": digests[default_png],
            "caption": caption,
            "html": text,
            "vary_name": name,
            "states": [{"label": state.label, "value": state.value} for state in states],
            "pick": pick,
            "theme": theme,
        }
        fresh = sidecar.with_name(f"{sidecar.name}.{os.getpid()}.tmp")
        fresh.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(fresh, sidecar)
    warnings = [f"{state.label or state.png.name}：{warning}" for state, row in zip(states, found)
                for warning in row.get("warnings") or ()]
    return block(caption, states, pick), warnings


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="covey_figure.py", description="图解：把结构化 JSON 或 HTML 片段出成图，放进回答（先看 guide）")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("guide", help="怎么画图解、怎么放进回答")
    one = commands.add_parser("render", help="把结构化 JSON（原生宽屏视图）或 HTML 片段出成 PNG，打印要放进回答的 figure 块")
    one.add_argument("fragment", help="结构化 JSON（flow/chart/table）或 HTML 片段文件")
    one.add_argument("--caption", default="", help="一句话说明这张图（HTML 片段必填；JSON 已写 caption 时可省略或用于覆盖）")
    one.add_argument("--vary", default="", help=f"HTML 片段的几档切换：名字=值1,值2,…（2 到 {MAX_STATES} 个值，值就是按钮上的字）")
    one.add_argument("--default", default="", help="先显示哪一档（--vary 或 JSON views 里的一个标签，不写是第一个）")
    one.add_argument("--theme", default="light", choices=THEMES, help="配色，默认 light")
    args = parser.parse_args(argv)
    if args.command == "guide":
        print((ASSETS / "guide.md").read_text(encoding="utf-8"))
        return 0
    try:
        shown, warnings = render(args.fragment, args.caption, args.vary, args.default, args.theme)
    except FigureError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    for warning in warnings:
        print(f"警告：{warning}", file=sys.stderr)
    print(shown)
    print("先看一眼这些 PNG（读图片），没有重叠、截断再把上面的 figure 块原样放进回答。", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
