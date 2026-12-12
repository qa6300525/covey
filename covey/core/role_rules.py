"""What the owner adds to a role's rules (我的追加): ``<state>/rules/<role>.md`` for the butler (管家) and the lead
(负责人), said every turn after that role's own rules, which stay as each release has them (they hold the read-only lead,
the deploy batch and the five kinds to ask about, and change with the release). The owner adds, never edits them; taking
the file away (``reset``) is the defaults again. A save keeps the text it replaces (``KEPT`` of them, ``history/``).

The text is in the role's rules at the system level (app/memory/rules_sent.py): a change reaches a session as one OVERRIDE, then
its prefix is still the same each turn. Only the standard library: the web's settings and the bridge both read it.
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from covey.core.state import write_private_text

ROLES = ("butler", "lead")
REPLY_STYLE = "reply-style"
FOLDER = "rules"
HISTORY = "history"
LIMIT = 1500  # Characters of a role's addition: more is refused at a save and cut when read (a file written by hand).
KEPT = 20
HEADS = {
    "butler": "[用户追加的管家做法]",
    "lead": "[用户追加的负责人做法]",
    REPLY_STYLE: "[用户自定义的回复风格]",
}
NOTE = "（用户自己加的，每一轮都带；和上面的规则冲突时以上面的为准）"
STYLE_NOTE = "（用户自己加的个人回复风格，每一轮都带；排版和表达优先按这里来，和安全、事实、确认规矩冲突时以上面的为准）"


class Conflict(ValueError):
    """A save whose ``base`` is not the addition on disk: it was changed elsewhere (a terminal, another page) since the page
    read it. Nothing is written."""


def sha(text: str) -> str:
    """The sha256 of an addition as ``read`` has it; '' for none (the page's base when there is no file)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""


def path(state_dir, role: str) -> Path:
    if role not in HEADS:
        raise ValueError(f"没有这个角色：{role}")
    return Path(state_dir) / FOLDER / f"{role}.md"


def read(state_dir, role: str) -> str:
    """The owner's addition to ``role``'s rules, stripped and at most LIMIT characters; '' with none, an unknown role or
    a file that cannot be read."""
    if not state_dir:
        return ""
    try:
        text = path(state_dir, role).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return ""
    return text.strip()[:LIMIT].strip()


def block(state_dir, role: str) -> str:
    """``role``'s addition as its rules end with it: HEADS, NOTE and the text; '' with none."""
    text = read(state_dir, role)
    note = STYLE_NOTE if role == REPLY_STYLE else NOTE
    return f"{HEADS[role]}{note}\n{text}" if text else ""


def with_addition(rules: str, state_dir, role: str) -> str:
    """``rules`` (the role's own) and, after them, the owner's addition (``block``) when there is one."""
    added = block(state_dir, role) if state_dir else ""
    return f"{rules}\n{added}" if added else rules


def save(state_dir, role: str, text: str, *, now: float | None = None, base: str | None = None) -> dict:
    """``text`` as ``role``'s addition (stripped; '' takes it away, as ``reset``), the text it replaces kept first in
    ``history/``. ValueError past LIMIT; Conflict when ``base`` (``sha`` of the addition the page read; None: not checked)
    is not the one on disk. {"changed", "kept"}: whether it changed, the kept copy's name ('' for none)."""
    target = path(state_dir, role)
    text = str(text or "").strip()
    if len(text) > LIMIT:
        raise ValueError(f"追加的做法最多 {LIMIT} 字（现在 {len(text)} 字），没有保存")
    before = read(state_dir, role)
    if base is not None and base != sha(before):
        raise Conflict("这一段刚在别处改过，没有保存；页面已换成现在的内容")
    if text == before:
        return {"changed": False, "kept": ""}
    kept = _keep(state_dir, role, before, time.time() if now is None else now) if before else ""
    if text:
        write_private_text(target, text + "\n")
    else:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
    return {"changed": True, "kept": kept}


def reset(state_dir, role: str, *, now: float | None = None, base: str | None = None) -> dict:
    """``role`` back to its own rules alone: the addition taken away, kept in ``history/`` first."""
    return save(state_dir, role, "", now=now, base=base)


def history(state_dir, role: str) -> list[dict]:
    """``role``'s kept copies, newest first: {name, at (epoch seconds, from the name), chars}; [] for none or an unknown role."""
    if role not in HEADS:
        return []
    out = []
    for f in sorted((Path(state_dir) / FOLDER / HISTORY).glob(f"{role}-*.md"), reverse=True):
        try:
            at = time.mktime(time.strptime(f.stem[len(role) + 1:], "%Y%m%d-%H%M%S"))
            chars = len(f.read_text(encoding="utf-8").strip())
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        out.append({"name": f.name, "at": int(at), "chars": chars})
    return out


def kept(state_dir, role: str, name: str) -> str:
    """The text of ``role``'s kept copy ``name`` (one ``history`` lists); ValueError for a name that is not one."""
    if role not in HEADS or name not in {row["name"] for row in history(state_dir, role)}:
        raise ValueError("没有这一版")
    return (Path(state_dir) / FOLDER / HISTORY / name).read_text(encoding="utf-8").strip()


def restore(state_dir, role: str, name: str, *, now: float | None = None, base: str | None = None) -> dict:
    """``role``'s addition back to its kept copy ``name`` (``save``: the text now is kept first)."""
    return save(state_dir, role, kept(state_dir, role, name), now=now, base=base)


def _keep(state_dir, role: str, text: str, now: float) -> str:
    folder = Path(state_dir) / FOLDER / HISTORY
    name = f"{role}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}.md"
    write_private_text(folder / name, text + "\n")
    copies = sorted(folder.glob(f"{role}-*.md"))
    for old in copies[:-KEPT]:
        try:
            old.unlink()
        except OSError:
            pass
    return name
