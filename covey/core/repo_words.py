"""Covey's inside words in what is written into a repository: the patterns 仓库出口检查 and its commit guard share.

One line at a time (``Scan.kinds``), only what is hardly ever meant otherwise (``KINDS``):

- in any file and any commit message: the old word for the bot's user followed by a date or a word of answering or
  approving (``OWNER``), a deploy grant's id (``GRANT``: 凭证 A12), the head of a Bridge note (``BRIDGE``);
- in a document (``is_doc``) and a commit message: a memory short code the store has (``MEMORY``);
- in a document and a commit's subject: a topic's T number (``TOPIC``, below the topics' counter; the ``Covey-Topic:``
  line of a commit is where it belongs);
- in a document: an absolute path of this machine (``PATH``: /mnt/<x> or /home/<x> that is here).

What quotes someone is left out: a fenced code block, a line that starts with ``>`` and, in a document, what follows an
inline `` > `` (a list item that quotes an answer: ``- 日期「问题」 > 原话``), and the words in “…” 「…」 『…』 (nested
ones too; one left open runs to the end of the line). A file of records (``is_data``: .jsonl, .csv …) and one its
repository marks ``linguist-generated`` or ``linguist-vendored`` in .gitattributes (``marked``) is not read: raw
exports, generated and vendored files say what they hold, not what Covey wrote.

Standard library only: the git shim's guard (core/git_guard.py, bin/covey_git_guard.py) loads it before each commit."""
from __future__ import annotations

import dataclasses
import json
import os
import re
import subprocess
from pathlib import Path

OWN = frozenset({"covey", "covey-internal"})  # Covey's own repositories (core and extension): their words are its own.
TEXT_CHARS = 160  # Of a line found, kept and shown.
DOC_SUFFIXES = (".md", ".markdown", ".mdx", ".rst", ".txt", ".adoc")
DOC_NAMES = ("README", "CHANGELOG", "NOTES", "TODO", "BACKLOG")
DATA_SUFFIXES = (".jsonl", ".ndjson", ".csv", ".tsv", ".log")  # Files of records: raw exports, not written prose.
MARKS = ("linguist-generated", "linguist-vendored")  # .gitattributes marks of files nobody writes by hand.
GIT_SECONDS = 20

# What the owner and a model read for each kind of words found.
KINDS = {
    "owner": "对使用者的旧称呼",
    "grant": "授权凭证号",
    "bridge": "Bridge 说明的开头",
    "memory": "记忆短码",
    "topic": "话题号",
    "path": "本机绝对路径",
}

_OLD = r"(?<![物女男])主人"  # The old word, not in 宠物主人, 女主人, 男主人.
_DATE = r"\d{4}[-/.年]\d{1,2}|\d{1,2}[-/月]\d{1,2}|\d{1,2}:\d{2}"
_SAID = r"答|定|批准|批复|同意|点头|授权|要求|拍板"
OWNER = re.compile(_OLD + r"\s*(?:已经|已|亲自|本人)?\s*(?:" + _DATE + "|" + _SAID + ")")
GRANT = re.compile(r"凭证\s*[:：]?\s*A\d{1,6}(?![0-9A-Za-z])")
BRIDGE = re.compile(r"\[Bridge (?:说明|唤醒)")
_NEAR = r"0-9A-Za-z_/\\\-#=?&@%$+~\"'"  # core/memory_words.py: what makes a code part of a path, an address or a name.
MEMORY = re.compile(rf"(?<![{_NEAR}.:])([RDN][0-9A-HJKMNP-TV-Z]{{4,6}})(?![{_NEAR}])(?!:\S)(?!\.[0-9A-Za-z])")
TOPIC = re.compile(r"(?<![0-9A-Za-z_/#.\-])T(\d{3,6})(?![0-9A-Za-z_])(?![·・.\-][0-9A-Za-z])")
PATH = re.compile(r"(?<![0-9A-Za-z_.~/\-])/(mnt|home)/([^\s/'\"`<>()（）\[\]{}，。；、]+)")
QUOTES = {"「": "」", "『": "』", "“": "”"}
_CLOSERS = frozenset(QUOTES.values())
_INLINE_QUOTE = re.compile(r"(?<!\S)>\s")  # A list item's `` > `` before the words it quotes.
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_TRAILER = re.compile(r"^\s*(?:Covey-Topic|Co-Authored-By|Signed-off-by)\s*:", re.I)
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclasses.dataclass(frozen=True)
class Hit:
    repo: str
    where: str  # "docs/a.md:12", or "提交 1a2b3c4d 标题" / "提交说明 说明".
    kinds: tuple
    text: str
    path: str = ""  # The file's path in the repository; '' for a commit message.
    line: int = 0


def is_own(names, root=None) -> bool:
    """Whether the repository is Covey's own: one of its ``names`` (a name, or several: a worktree's and its
    checkout's) is in ``OWN``, or its root holds Covey's core."""
    names = [names] if isinstance(names, str) else list(names or ())
    if any(str(name or "") in OWN for name in names):
        return True
    try:
        return root is not None and (Path(root) / "covey" / "core" / "diff.py").is_file()
    except OSError:
        return False


def is_doc(path: str) -> bool:
    """Whether ``path`` is a document: its words are read as prose (memory codes, T numbers, this machine's paths)."""
    name = os.path.basename(str(path or ""))
    return name.lower().endswith(DOC_SUFFIXES) or name.upper() in DOC_NAMES


def is_data(path: str) -> bool:
    """Whether ``path`` is a file of records (``DATA_SUFFIXES``): never read."""
    return os.path.basename(str(path or "")).lower().endswith(DATA_SUFFIXES)


def marked(root, paths, git: str = "git") -> set:
    """Those of ``paths`` the repository at ``root`` marks ``linguist-generated`` or ``linguist-vendored``
    (.gitattributes, ``git check-attr``); empty when git cannot tell."""
    paths = [str(path) for path in paths if path]
    if not paths:
        return set()
    try:
        proc = subprocess.run([git, "-C", str(root), "check-attr", "-z", *MARKS, "--", *paths], capture_output=True,
                              timeout=GIT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return set()
    if proc.returncode != 0:
        return set()
    fields = proc.stdout.decode("utf-8", errors="replace").split("\0")
    found = set()
    for index in range(0, len(fields) - 2, 3):
        path, _, value = fields[index:index + 3]
        if value in ("set", "true"):
            found.add(path)
    return found


def added_lines(diff_text: str) -> list[tuple[int, str]]:
    """(line number in the new file, its text) of each line a unified diff of one file adds."""
    found, number, inside = [], 0, False
    for raw in str(diff_text or "").splitlines():
        head = _HUNK.match(raw)
        if head:
            number, inside = int(head.group(1)), True
            continue
        if not inside or raw.startswith("\\"):
            continue
        if raw.startswith("+"):
            found.append((number, raw[1:]))
            number += 1
        elif raw.startswith(" ") or raw == "":
            number += 1
        elif not raw.startswith("-"):
            inside = False  # The header of what follows, not a line of this hunk.
    return found


def split_diff(diff_text: str) -> list[tuple[str, str]]:
    """(path, its hunks) of each file of a ``git diff`` (run with ``core.quotePath=false``); a deleted file and one with
    no hunk (binary, mode only) are left out."""
    parts, path, lines, header = [], None, [], True

    def flush():
        if path and lines:
            parts.append((path, "\n".join(lines)))
    for raw in str(diff_text or "").splitlines():
        if raw.startswith("diff --git "):
            flush()
            path, lines, header = None, [], True
        elif header:
            if raw.startswith("+++ "):
                target = raw[4:].rstrip("\t")
                path = target[2:] if target.startswith("b/") else None
            elif raw.startswith("@@"):
                header = False
                lines.append(raw)
        else:
            lines.append(raw)
    flush()
    return parts


def fenced(lines) -> set:
    """The 1-based numbers of ``lines`` inside a fenced code block, its fences too."""
    inside, mark, found = False, "", set()
    for number, text in enumerate(lines, 1):
        fence = _FENCE.match(text)
        if inside:
            found.add(number)
            if fence and fence.group(1)[0] == mark[0] and len(fence.group(1)) >= len(mark):
                inside = False
        elif fence:
            inside, mark = True, fence.group(1)
            found.add(number)
    return found


def quote_line(text: str) -> bool:
    return text.lstrip().startswith(">")


def unquoted(text: str, *, doc: bool = False) -> str:
    """``text`` without the words in quotes (``QUOTES``, nested; one left open runs to the end) and, in a document, from
    an inline `` > `` on."""
    out, open_ = [], []
    for char in str(text or ""):
        if char in QUOTES:
            open_.append(char)
        elif open_:
            if char == QUOTES[open_[-1]]:
                open_.pop()
        elif char not in _CLOSERS:
            out.append(char)
    words = "".join(out)
    if doc:
        cut = _INLINE_QUOTE.search(words)
        words = words[:cut.start()] if cut else words
    return words


class Scan:
    """The kinds of words one line holds, with what the state directory says once read: the memory's codes and the
    topics' counter (none without a state directory)."""

    def __init__(self, state_dir=None):
        self.state_dir = Path(state_dir) if state_dir else None
        self._codes = None
        self._next = None
        self._here = {}

    def _read(self, *parts) -> dict:
        if self.state_dir is None:
            return {}
        try:
            data = json.loads(self.state_dir.joinpath(*parts).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def codes(self) -> dict:
        if self._codes is None:
            found = self._read("memory", "codes.json").get("codes")  # core/memstore.py codes_path
            self._codes = found if isinstance(found, dict) else {}
        return self._codes

    def next_number(self) -> int:
        if self._next is None:
            value = self._read("topics", "counter.json").get("next")  # core/topics.py _next_topic_number
            self._next = value if type(value) is int else 0
        return self._next

    def here(self, top: str, name: str) -> bool:
        key = f"/{top}/{name}"
        if key not in self._here:
            try:
                self._here[key] = os.path.isdir(key)
            except OSError:
                self._here[key] = False
        return self._here[key]

    def kinds(self, text: str, *, doc: bool = False, message: bool = False, subject: bool = False) -> tuple:
        text = unquoted(text, doc=doc)
        found = [kind for kind, pattern in (("owner", OWNER), ("grant", GRANT), ("bridge", BRIDGE)) if pattern.search(text)]
        if (doc or message) and any(code in self.codes() for code in MEMORY.findall(text)):
            found.append("memory")
        if (doc or subject) and any(0 < int(number) < self.next_number() for number in TOPIC.findall(text)):
            found.append("topic")
        if doc and any(self.here(top, name) for top, name in PATH.findall(text)):
            found.append("path")
        return tuple(found)


def file_hits(scan: Scan, repo: str, path: str, diff_text: str, content=None) -> list[Hit]:
    """The lines a diff of the file ``path`` adds that hold inside words; ``content()``: the file's lines as the diff's
    new side has them, read only when a document has a hit (a fence above it decides)."""
    if not diff_text or is_data(path):
        return []
    doc = is_doc(path)
    found = []
    for number, text in added_lines(diff_text):
        kinds = () if doc and quote_line(text) else scan.kinds(text, doc=doc)
        if kinds:
            found.append((number, text, kinds))
    if found and doc and content is not None:
        try:
            skip = fenced(content() or ())
        except (OSError, UnicodeError):
            skip = set()
        found = [row for row in found if row[0] not in skip]
    return [Hit(repo, f"{path}:{number}", kinds, text.strip()[:TEXT_CHARS], path, number) for number, text, kinds in found]


def message_hits(scan: Scan, repo: str, label: str, message: str) -> list[Hit]:
    """The lines of a commit message that hold inside words, its subject (first line) as ``label`` 标题, the rest as
    ``label`` 说明; its trailers (Covey-Topic:, Co-Authored-By:) are where such lines belong."""
    lines = str(message or "").splitlines()
    skip = fenced(lines)
    hits = []
    for index, text in enumerate(lines):
        if index + 1 in skip or quote_line(text) or _TRAILER.match(text):
            continue
        kinds = scan.kinds(text, message=True, subject=index == 0)
        if kinds:
            hits.append(Hit(repo, f"{label} {'标题' if index == 0 else '说明'}", kinds, text.strip()[:TEXT_CHARS]))
    return hits
