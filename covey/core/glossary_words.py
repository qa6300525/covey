"""The retired words of docs/glossary.md (名词 · 不再用) as one pattern, read from the glossary itself; standard library only.

The core's tests (tests/test_glossary.py) and an extension's check what people and models read against it, so a word the
glossary retires is caught everywhere the day it is added there, not when someone copies it into a test. A retired word
with a qualifier (``（指这一项时）``) is a common word in other senses: ``CONTEXT`` says how each such word is matched (a
narrower pattern, not at all, or as it is), and ``undecided`` lists one the glossary added without saying.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

RAW = "raw"  # A CONTEXT value: matched as it is, its qualifier notwithstanding.
CJK = re.compile("[一-鿿]")


class Retired(NamedTuple):
    word: str  # One old word of the 不再用 column.
    qualifier: str  # The （…） right behind it, '' for none.
    concept: str  # The row's 中文: what is said instead.


# How a word whose retirement has a qualifier (or that is a common word) is matched: a pattern for its old senses only,
# None for not at all, RAW for as it is; and why.
LONE_ROAD = r"\d+ ?路在做|路在做|一路(?!径)|多路(?!径)"
CONTEXT = {
    "主人": (None, "tests/test_glossary.py OwnerWordTest checks it, with the few places that keep it"),
    "私聊": (None, "Feishu's private chat is still 私聊; only 私聊区 (the page) is retired"),
    "路": (LONE_ROAD, "one character: only its old phrases of the butler's tracks"),
    "一路": (LONE_ROAD, "not 一路径"),
    "多路": (LONE_ROAD, "not 多路径"),
    "方向": (None, "a common word; 方向群 is matched as itself"),
    "升级": (r"由快事升级|快事升级|升级(?:成|为)专项", "a software upgrade is 升级; only a topic grown into a project is not"),
    "迁移": (r"迁移(?:对话|会话|弹卡)|首次迁移", "moving data is 迁移; only the first import of conversations was"),
    "托管": (r"(?:主目录|工作区|工作空间)[^，。]{0,4}托管", "a hosted service is 托管; only the home directory's was"),
    "手册": (r"「手册」", "only the old tab of the workspace page"),
    "历史记录": (None, "a common word; retired only as a group of the memory"),
    "小模型": (None, "a common word; 小模型判断 is matched as itself"),
    "验收标准": (None, "a common word; retired only for a topic's checklist"),
    "款式": (RAW, "said of nothing else in the interface"),
    "选工作区": (RAW, "said of nothing else; the notes that it is gone are tests/test_glossary.py ALLOWED"),
    "执行设备": (RAW, "said of nothing else; the notes that its entry is gone are tests/test_glossary.py ALLOWED"),
    "私聊区": (RAW, "said of nothing else"),
    "线程": (RAW, "every sense of it is retired in what people read (后台线程 is only in the docs)"),
    "该回来看了": (RAW, "said of nothing else"),
    "Personal Agent": (RAW, "the mode's old name, said of nothing else"),
}
# Words the glossary does not list but the interface no longer says either.
EXTRA = {"话题区": "the butler's area's old name", "路在做": "the tracks' old status words"}


def default_path() -> Path:
    """docs/glossary.md of the core checkout this module is in (an extension's tests import it from there too)."""
    return Path(__file__).resolve().parents[2] / "docs" / "glossary.md"


def parse(text: str) -> list[Retired]:
    """The 不再用 column of the glossary's 名词 table, a word each: split at 、 and ；, its （…） its qualifier; a cell with
    a / is a sentence, not words, and left out."""
    section = text.split("\n## 名词\n", 1)[1].split("\n## ", 1)[0]
    found = []
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.startswith("|") or len(cells) != 5 or cells[0] == "概念" or set(cells[0]) <= set("-: "):
            continue
        for part in re.split(r"[、；;]", cells[3]):
            part = part.strip()
            if not part or part == "—" or "/" in part:
                continue
            match = re.fullmatch(r"(.*?)\s*(?:（(.*)）)?", part)
            found.append(Retired(match.group(1).strip(), match.group(2) or "", cells[1]))
    return found


def undecided(entries) -> list[str]:
    """The words retired only with a qualifier that CONTEXT does not say how to match: a new glossary row to decide."""
    plain = {entry.word for entry in entries if not entry.qualifier}
    return sorted({entry.word for entry in entries if entry.qualifier and entry.word not in plain} - set(CONTEXT))


def _parts(entries):
    """(Chinese patterns, ASCII words) of ``entries`` and EXTRA, as CONTEXT says."""
    chinese, ascii_words = [], []
    for word in sorted({entry.word for entry in entries} | set(EXTRA), key=len, reverse=True):
        how = CONTEXT.get(word, (RAW, ""))[0]
        if how is None:
            continue
        if how != RAW:
            chinese.append(how)
        elif CJK.search(word):
            chinese.append(re.escape(word))
        else:
            ascii_words.append(word)
    return list(dict.fromkeys(chinese)), ascii_words


class Words:
    """The retired words as ``search``: a Chinese word anywhere, an ASCII one (cron, main thread) only as a word of its own
    in a text that has Chinese (an English log line or argument is not what people read)."""

    def __init__(self, entries):
        chinese, ascii_words = _parts(entries)
        self.chinese = re.compile("|".join(chinese))
        self.ascii = re.compile(r"(?<![A-Za-z])(?:" + "|".join(re.escape(w) for w in ascii_words) + r")(?![A-Za-z])",
                                re.IGNORECASE) if ascii_words else None

    def search(self, text):
        found = self.chinese.search(text)
        if found is None and self.ascii is not None and CJK.search(text):
            found = self.ascii.search(text)
        return found


def retired_words(path=None) -> Words:
    """The glossary's retired words (``Words``), read from ``path`` (``default_path``)."""
    return Words(parse(Path(path or default_path()).read_text(encoding="utf-8")))
