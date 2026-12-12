"""What a path is, looked at with a bound on each look: a directory's one-line 用途 from its own guide (``describe``), the project a
path is in (``project_of``) and whether a directory is there (``exists``), each through a thread of its own given PROBE_SECONDS, so a
network disk that hangs holds up that look alone (core/path_memory.py, core/repomap.py ``asked_edit``).

``describe``: the first sentence of what the directory's README.md says it is (the words after its title's name, or its first
paragraph before its first section, or in one called 简介, Overview and the like, that is no label of a list and no row of
links), then a sentence of its AGENTS.md or CLAUDE.md that says what the directory is (not what the file is); never one of a
section on installing, testing, deploying and the like, never one that looks like a secret; at most GUIDE_BYTES read of each,
nothing else of the directory, '' when none says it. A paragraph is read as a page shows it: its soft-wrapped lines joined (no
space between two CJK characters, one elsewhere), links, tags and emphasis taken off. The sentence is whole up to WHOLE_CHARS; a
longer one ends at a ； or is whole up to NOTE_CHARS (the 用途's box); one longer still is cut at its last clause within, with …
(``_note``). ``project_of``: a git checkout's top at most UP_LEVELS above the path (a home under git is no project of its
own), or a directory with a guide of its own. Standard library and core/topic_repos.py, core/text.py only.
"""
from __future__ import annotations

import html
import os
import re
import threading

from covey.core import topic_repos
from covey.core.text import redact

GUIDES = ("README.md", "AGENTS.md", "CLAUDE.md")
GUIDE_BYTES = 4096
NOTE_CHARS = 200  # A 用途 found in a guide, at most: the box of the 常用路径 page (core/path_memory.py NOTE_MAX).
WHOLE_CHARS = 120  # A sentence longer than this ends at its last ； within it, when it has one: a clause whole of itself.
MIN_CHARS = 4  # A sentence shorter than this says nothing of what a directory is for.
LABEL_CHARS = 16  # A sentence ending in a colon and shorter than this labels what follows (``用法：``): no 用途.
PROBE_SECONDS = 3.0
DESCRIBES = re.compile(r"(这是|本仓库|这个仓库|本项目|这个项目|这个库|本库|用于|负责|提供|this (?:repo|repository|project)\b|"
                       r"\bis an? \b|\bprovides\b)", re.IGNORECASE)
LINK = re.compile(r"!?\[([^\]]*)\](?:\([^)]*\)|\[[^\]]*\])")
BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
TAGS = re.compile(r"<[^>]+>")
MARKS = re.compile(r"(\*\*|__|`|~~)")
EMPHASIS = re.compile(r"(?<![\w*])\*(?=\S)([^*]+?)(?<=\S)\*(?![\w*])")
STOP = re.compile(r"[。！？!?]+[”’」』）)]*|\.(?=\s|$)")  # Where a sentence ends (a period only before a space or the end).
ABBREVIATED = re.compile(r"\b(?:e\.g|i\.e|vs|cf|etc)$", re.IGNORECASE)  # A period after these ends no sentence.
CLAUSE = "；;，,、"  # Where a sentence longer than NOTE_CHARS is cut.
STOPS = "；;"  # Where a long sentence may end whole.
LEAD_IN = ("：", ":")
NAV = re.compile(r"\s+[·•|｜]\s+")
TITLE_SPLIT = re.compile(r"\s*(?:：|:|——|—| - | – )\s*")
WIDE = re.compile(r"[\u2e80-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef]")
HEADING = re.compile(r"(#{1,6})(?:\s+(.*?))?(?:\s+#+)?$")
SETEXT = re.compile(r"(=+|-+)$")
ITEM = re.compile(r"(?:[-*+]|\d{1,9}[.)])(?:\s|$)")
RULE = re.compile(r"(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$")
DELIMITER = re.compile(r"\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)+\|?$")  # Under a table's header row.
NOT_PROSE = ("|", "<", "![", "[![")
REFERENCE = re.compile(r"\[[^\]]+\]:\s")
ALERT = re.compile(r"\[!\w+\]$")
_SETUP = (r"安装|依赖|环境准备|快速开始|快速上手|上手|入门|使用方法|使用说明|用法|开发|测试|运行|部署|构建|编译|配置|贡献|许可|目录|"
          r"install(?:ation|ing)?|set ?up|quick ?start|getting started|usage|how to use|develop(?:ment|ing)?|testing|tests?|"
          r"running|deploy(?:ment|ing)?|build(?:ing)?|config(?:uration)?|contribut(?:e|ing|ors)|licen[cs]e|requirements|"
          r"prerequisites|dependencies|(?:table of )?contents|toc")
SETUP = re.compile(rf"(?:{_SETUP})(?![A-Za-z])", re.IGNORECASE)  # A section (## and deeper) that starts so says how, not what.
SETUP_TITLE = re.compile(rf"(?:{_SETUP})(?:依赖|指南|说明|步骤|文档| guide| instructions)?$", re.IGNORECASE)  # A title only so.
NUMBERED = re.compile(r"^(?:[\W\d_]+|[一二三四五六七八九十]+[、.．]\s*)")
INTRO = re.compile(r"(?:项目|本项目|仓库)?(?:简介|介绍|概述|概览|总览|背景|说明|是什么|关于|overview|about|introduction|intro\b|what is|"
                   r"what's|summary|description|background|motivation)", re.IGNORECASE)  # A section of a README that says what.
SELF = re.compile(r"(?:本文档|这份文档|本文件|这个文件|本文|本规范|本指南|this (?:document|file|guide)\b)",
                  re.IGNORECASE)  # A sentence of a rules file about the file itself.
STRONG = re.compile(r"(\*\*|__)(?:(?!\*\*|__).)+\1$")  # A line all in bold: a unit of its own.
ENDS = tuple("。！？!?.；;，,、：:")


def _clean(text) -> str:
    """``text`` as a page shows it: links their words, no tags, emphasis or entities, one space between words."""
    text = BREAK.sub(" ", text)
    text = LINK.sub(lambda m: m.group(1), text)
    text = TAGS.sub("", text)
    text = MARKS.sub("", text)
    text = EMPHASIS.sub(lambda m: m.group(1), text)
    text = html.unescape(text)
    return " ".join(text.replace("\u3000", " ").split()).strip(" -*>#")


def _edge(text, end) -> str:
    """The character a soft line break meets at ``text``'s end (``end``) or start, markup marks passed over."""
    bare = text.rstrip("*_`~") if end else text.lstrip("*_`~[(")
    return (bare[-1:] if end else bare[:1]) or (text[-1:] if end else text[:1])


def _join(lines) -> str:
    """The soft-wrapped ``lines`` of a paragraph as one: nothing between two CJK characters, one space elsewhere."""
    text = ""
    for line in lines:
        if text and not (WIDE.match(_edge(text, True)) and WIDE.match(_edge(line, False))):
            text += " "
        text += line
    return text


def _setup(title, level) -> bool:
    """Whether a heading ``title`` of ``level`` names a section on how to install, run, test or deploy (not what it is)."""
    bare = NUMBERED.sub("", _clean(title))
    if level == 1:  # A title is mostly the project's name: only one that is just such words.
        return bool(SETUP_TITLE.match(TITLE_SPLIT.split(bare, maxsplit=1)[0]))
    return bool(SETUP.match(bare))


def _blocks(text, cut=False, titled=True) -> list[tuple[str, str, int, bool]]:
    """(kind, text, level, partial) of each block of a guide worth reading: ``heading`` (level 1-6) or ``prose`` (a paragraph,
    its lines joined, a block quote's too). Code, tables, lists, HTML lines, comments and front matter are left out, and so
    are the paragraphs and deeper headings of a section on setting up (``_setup``; ``titled``: a title, too, may say the whole
    text is one, as a README's may and a rules file's 开发指南 does not). ``cut``: the text was read only in part, so its last
    line is dropped (it may end mid-word) and the paragraph it ends with is ``partial``."""
    lines = text.splitlines()
    if cut and len(lines) > 1:
        lines.pop()
    blocks, para = [], []
    front = fence = comment = listed = code = quoted = False
    blank, skip, mark = True, None, ""

    def end():
        if para and skip is None:
            blocks.append(("prose", _join(para), 0, False))
        para.clear()

    def heading(title, level):
        nonlocal skip
        if skip is not None and level > skip:
            return  # A part of a section on setting up.
        skip = level if (level > 1 or titled) and _setup(title, level) else None
        if skip is None:
            blocks.append(("heading", title, level, False))

    for number, raw in enumerate(lines):
        line = raw.strip()
        if number == 0 and line == "---":
            front = True
            continue
        if front:
            front = line not in ("---", "...")
            continue
        if comment:
            comment = "-->" not in line
            continue
        if fence:
            fence = not line.startswith(mark)
            continue
        if line.startswith(("```", "~~~")):
            end()
            fence, mark = True, line[:3]
            continue
        if not line:
            end()
            blank, quoted = True, False
            continue
        indent = len(raw.expandtabs(4)) - len(raw.expandtabs(4).lstrip())
        was_blank, blank = blank, False
        if listed and (not was_blank or indent >= 2) and not HEADING.match(line):
            continue  # A list item's own lines, or a paragraph or code of it.
        listed = False
        if not para and indent >= 4 and (was_blank or code):
            code = True
            continue
        code = False
        if line.startswith("<!--"):
            end()
            comment = "-->" not in line
            continue
        found = HEADING.match(line)
        if found:
            end()
            heading(found.group(2) or "", len(found.group(1)))
            continue
        if para and not quoted and SETEXT.match(line):
            title = _join(para)
            para.clear()
            heading(title, 1 if line[0] == "=" else 2)
            continue
        if "|" in line and DELIMITER.match(line):
            para.clear()  # The paragraph was a table's header row.
            continue
        if ITEM.match(line):
            end()
            listed = True
            continue
        if line.startswith(NOT_PROSE) or REFERENCE.match(line) or RULE.match(line) or SETEXT.match(line):
            end()
            continue
        if line.startswith(">"):
            if para and not quoted:
                end()  # A quote begins a block of its own.
            quoted = True
            line = line.lstrip("> ").strip()
            if not line or ALERT.match(line) or ITEM.match(line) or HEADING.match(line):
                end()
                continue
        if para and (STRONG.match(line) or STRONG.match(para[-1])) and not para[-1].rstrip("*_").endswith(ENDS):
            end()  # A line in bold met with no mark between: two units (a tagline and its gloss), not one sentence.
        para.append(line[:-1].rstrip() if line.endswith("\\") else line)
    if para and skip is None:
        blocks.append(("prose", _join(para), 0, cut))
    return blocks


def _sentences(text) -> list[tuple[str, bool]]:
    """(sentence, ended) of ``text`` in order: ``ended`` whether a mark ends it (the last may run to the text's end)."""
    out, start = [], 0
    for found in STOP.finditer(text):
        if found.group() == "." and ABBREVIATED.search(text, 0, found.start()):
            continue
        piece = text[start:found.end()].strip()
        if piece:
            out.append((piece, True))
        start = found.end()
    rest = text[start:].strip()
    if rest:
        out.append((rest, False))
    return out


def _note(sentence, open_end=False) -> str:
    """``sentence`` as a 用途, its end mark off: whole up to WHOLE_CHARS; a longer one ends at its last ； within WHOLE_CHARS,
    else is whole up to NOTE_CHARS, else ends at its first ； within NOTE_CHARS; one longer still (or one the read cut,
    ``open_end``, with no ；) is cut at its last clause within NOTE_CHARS (else at the bound) and marked with …"""
    text = sentence.strip().rstrip("。.！!？?；;，,：: ")
    if len(text) <= WHOLE_CHARS and not open_end:
        return text
    stops = [at for at, char in enumerate(text) if char in STOPS and WHOLE_CHARS // 4 <= at < NOTE_CHARS]
    near = [at for at in stops if at <= WHOLE_CHARS]
    if near:
        return text[:near[-1]]
    if len(text) <= NOTE_CHARS and not open_end:
        return text
    if stops:
        return text[:stops[0]]
    head = text[:NOTE_CHARS - 1]
    cut = max(head.rfind(mark) for mark in CLAUSE)
    if len(text) > NOTE_CHARS - 1 and cut >= NOTE_CHARS // 2:
        head = head[:cut]
    return head.rstrip(CLAUSE + "：: ") + "…"


def _nav(text) -> bool:
    """Whether ``text`` is a row of links or names (``English · 简体中文``, ``文档 | 示例``), no sentence."""
    parts = NAV.split(text)
    return len(parts) > 1 and all(len(part) <= 20 and not STOP.search(part) for part in parts)


def _secret(text) -> bool:
    return redact(text) != text


def _said(text, rules, partial=False) -> str:
    """The 用途 a paragraph ``text`` says: its first sentence (of a rules file, its first that says what the directory is);
    '' when that is a label (``用法：``), a row of links, a secret or too short."""
    clean = _clean(text)
    if not clean or _nav(clean):
        return ""
    sentences = _sentences(clean)
    if rules:
        sentences = [pair for pair in sentences if DESCRIBES.search(pair[0]) and not SELF.match(pair[0])]
    if not sentences:
        return ""
    sentence, ended = sentences[0]
    if (sentence.endswith(LEAD_IN) and len(sentence) < LABEL_CHARS) or _secret(sentence):
        return ""
    found = _note(sentence, open_end=partial and not ended)
    return found if len(found.rstrip("…")) >= MIN_CHARS else ""


def _guide_text(directory, name) -> tuple[str, bool]:
    """(the head of the guide ``name`` of ``directory``, whether there was more): at most GUIDE_BYTES; '' when none."""
    try:
        with open(os.path.join(str(directory), name), "rb") as handle:
            data = handle.read(GUIDE_BYTES + 1)
    except OSError:
        return "", False
    return data[:GUIDE_BYTES].decode("utf-8", errors="ignore"), len(data) > GUIDE_BYTES


def describe(directory) -> str:
    """One line of what ``directory`` is for, from its own guide (the module's docstring); '' when none says it."""
    for name in GUIDES:
        text, cut = _guide_text(directory, name)
        if not text:
            continue
        rules, reading = name != "README.md", True
        for kind, words, level, partial in _blocks(text, cut, titled=not rules):
            if kind == "prose":
                found = _said(words, rules, partial) if reading else ""
            elif rules:
                continue
            elif level == 1:  # ``# name：what it is``
                parts = TITLE_SPLIT.split(_clean(words), maxsplit=1)
                found = _said(parts[1], False) if len(parts) == 2 and parts[1].strip() else ""
                reading = True
            else:  # A README says what it is before its first section or in one called so; a tagline may be a heading.
                found = _said(words, False) if reading and _clean(words).endswith(("。", ".", "！", "!")) else ""
                reading = bool(INTRO.match(NUMBERED.sub("", _clean(words))))
            if found:
                return found
    return ""


def bounded(call, timeout):
    """``call()``'s value, or None when it did not answer within ``timeout`` (a slow disk holds up this look alone)."""
    found = {}

    def run():
        try:
            found["value"] = call()
        except (OSError, ValueError):
            found["value"] = None
    worker = threading.Thread(target=run, name="path-probe", daemon=True)
    worker.start()
    worker.join(timeout)
    return found.get("value")


UP_LEVELS = 3  # A checkout this many levels above a directory named is its project; one further up is not (a home under git).


def _project(where) -> dict | None:
    target = os.path.normpath(where)
    if os.path.isdir(target):
        directory = target
    elif os.path.isfile(target):
        directory = os.path.dirname(target)
    else:
        return None
    top, linked = topic_repos.checkout_of(directory)
    if top and directory.count("/") - top.count("/") <= UP_LEVELS and not (top == "/" or top.count("/") < 2):
        return {"path": top, "kind": "git", "linked": linked}
    if directory != target:
        return None  # A file of a plain directory: no project named.
    guide = any(os.path.isfile(os.path.join(directory, name)) for name in GUIDES)
    return {"path": directory, "kind": "dir", "linked": False} if guide else None


def project_of(where, *, timeout=PROBE_SECONDS) -> dict | None:
    """{path, kind, linked} of the project ``where`` (a directory or a file that is there) is in: its git checkout's top, at most
    UP_LEVELS above it (``linked`` a worktree of another), or the directory itself when it is one with a guide of its own (``kind``
    dir); None for none, or no answer within ``timeout``."""
    if not str(where or "").startswith("/"):
        return None
    return bounded(lambda: _project(str(where)), timeout)


def exists(where, *, timeout=PROBE_SECONDS) -> bool | None:
    """Whether the directory ``where`` is there; None when the disk did not answer within ``timeout``."""
    return bounded(lambda: os.path.isdir(str(where)), timeout)
