"""The one review queue of the memory (待审核, ``memory/review.json``): what someone other than the owner proposes waits here.

Two kinds wait for the owner's word (T908 M3b), both of the memory's own learning (type learn, core/memory_gate.py write):

- 推断全局: a rule the owner's words seem to mean for every topic, held where it was said meanwhile (its line in ``items``).
  采纳 moves that line to 全局 (``memstore.promote``, never a second one); 不要 leaves it where it is. The butler's 全局 the
  owner's words did not ask for has no line yet: 采纳 writes it 全局, 不要 writes nothing.
- 放行类: a learned rule or 资料 whose words name what only the owner says yes to (``suggest.grant``), in force only once accepted:
  采纳 writes it, the owner's (it may then let a turn skip asking him what it names); 不要 writes nothing.

A third kind is 整理记忆's (T994, type path, core/path_memory.py proposals): a path of 常用路径 to take in (seen in two topics, or
written to), a 用途 to fill in from the path's own guide, an entry whose directory is gone or that no turn used for long. 采纳 does
it to the repo map (core/path_memory.py decide; the change kept on the item as ``path_done``, so 撤销 puts it back), 不要 of a
path to take in puts it on the ignored list (never proposed again); nothing of it is in the memory store.

A fourth is an AGENTS.md 建议 (A5, type env, core/memory_gate.py env_row): a line of 全局 that is this machine's environment (where a
tool is, where data and caches go, a port), from the gate (记忆自己长, a checkpoint's, the butler's memory_save) or 整理记忆 (an
entry of 全局 already, its ``from_code``). 采纳 (``to`` agents, the page's only: it needs the home and the hash of AGENTS.md the
owner previewed, ``base``) appends it to the home's AGENTS.md, at the end of 「自己的约定」 (a taken-over home's: of the file),
through core/home_files.py save (the hash checked, the old text kept), and voids the entry it came from (ENV_DONE); 「改记进记忆」
(``to`` memory) keeps the entry it came from where it is, else records what the page wrote 全局 through core/memory_gate.py
write as the owner's (``kept``: app/web/web_memory.py writes it, past that one gate alone, ``owner_override``); 不要 leaves
everything as it is. ``undecide_env`` puts AGENTS.md back for 撤销.

A fifth is 记忆自己长's weekly 体检 (T1039, type archive, app/memory/memory_weekly.py check): entries in use the small model read as
said twice, out of date, at odds with a newer one or in AGENTS.md already (``items``). 采纳 puts those still in use away
(``memstore.archive``, one token: 记录's 撤销 puts them back); 不要 leaves them, and the same entries are never proposed again
(core/memstore.py review_fp). It never writes words of its own into an entry. Its other part, 反复说的, is of type learn
(the ``repeat`` flag): 采纳 writes the owner's rule where the item says.

不要 always means the same: the proposal is not followed, everything stays as it is. Two one-time sources wait here too: a
rollback's conflict (two words for one entry: 采纳 the new, 不要 the old) and an older release's workspace line (migrate:
采纳 makes it 全局, or the owner's where it is; 不要 leaves it). A lead's rule never waits here (负责人记的, in force in its
project at once). An open item EXPIRE_DAYS old is closed as expired by the daily upkeep (core/memstore.py upkeep), kept, never
deleted; an open item of a type older releases put here reads as expired (core/memstore.py review_state). Only the owner's
submit moves an item out otherwise; a lead answering for him never writes a rule (docs/butler.md 记忆, docs/operations.md
记忆的存储与迁移). The queue itself is core/memstore.py's (memory/review.json); this module is what an item means when decided.
"""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field

from covey.core import limits, memory_usage, memstore

TYPES = memstore.REVIEW_TYPES  # learn, conflict, migrate, path, env, archive
ENV_DONE = "已写进主目录 AGENTS.md"  # Why the entry an accepted AGENTS.md 建议 came from was voided.
ENV_PAGE = "这条是 AGENTS.md 建议：到网页的工作空间里看过预览再写进去"  # 采纳 of one anywhere but the page.


@dataclass(frozen=True)
class ReviewItem:
    key: str
    type: str  # TYPES
    title: str
    text: str
    suggest: dict  # {kind, scope, project_key?}
    created_at: float
    quote: str = ""
    origin: dict = field(default_factory=dict)  # {topic_key?, topic_number?}
    conflict_with: str = ""
    items: tuple = ()  # The entries it is about: a 推断全局's line held where it was said, a migrated line.
    flags: tuple = ()  # core/memory_gate.py FLAGS


EXPIRE_DAYS = memstore.REVIEW_DAYS  # An open item older than this is ``expired`` (kept, never deleted).
# A scope's rules past either number are over the cap: (entries, characters).
RULE_CAPS = dict(limits.MEMORY_RULE_CAPS)
ACTIONS = ("accept", "reject", "keep_left", "keep_right", "keep_both")
# Never by accept_all, only one at a time: an AGENTS.md 建议 is written once previewed; a 收起建议 puts away lines of the owner's
# (one 一键全采 must not put away his rules on the small model's word, T1039).
ONE_BY_ONE = ("env", "archive")
_BY = {"learn": "learn", "migrate": "bridge"}
_FIELDS = ("key", "type", "title", "text", "suggest", "created_at", "quote", "origin", "conflict_with", "items", "flags")


def _item(row: dict) -> ReviewItem:
    return ReviewItem(**{name: (tuple(row[name]) if name in ("items", "flags") else row[name]) for name in _FIELDS if name in row})


def items(state_dir) -> list[ReviewItem]:
    """The open items, oldest first."""
    return [_item(row) for row in memstore.review_items(state_dir)]


def add(state_dir, item: ReviewItem) -> tuple[str, bool]:
    """Put ``item`` in the queue (one per proposal, ``memstore.review_fp``): (its key, whether it is new). One that is there
    already (open, turned down or accepted; not one that expired) gives the existing key and False: the caller does not say
    待审核 again for it."""
    row = {name: getattr(item, name) for name in _FIELDS if name != "key" or item.key}
    return memstore.review_put(state_dir, row)


def _need(state_dir, key: str) -> dict:
    row = next((row for row in memstore.review_items(state_dir, states=None) if row.get("key") == key), None)
    if row is None:
        raise ValueError("待审核里没有这一项")
    if row.get("state", "open") != "open":
        raise ValueError("这一项已经处理过了")
    return row


def _where(row: dict) -> tuple[str, str]:
    """(scope, owner key) an item's ``suggest`` says, a topic's key from its origin."""
    suggest = row.get("suggest") if isinstance(row.get("suggest"), dict) else {}
    scope = str(suggest.get("scope") or "global")
    owner = str(suggest.get("project_key") or suggest.get("owner_key") or "")
    if scope == "topic" and not owner:
        owner = str((row.get("origin") or {}).get("topic_key") or "")
    return scope, ("" if scope == "global" else owner)


def _add(state_dir, row: dict, who, token, now, *, by: str, text: str = "") -> list[str]:
    suggest = row.get("suggest") if isinstance(row.get("suggest"), dict) else {}
    scope, owner = _where(row)
    entry = memstore.add(state_dir, kind=str(suggest.get("kind") or "rule"), scope=scope, owner_key=owner,
                         text=text or row.get("text") or "", title=row.get("title") or "", said="owner", by=by,
                         origin=dict(row.get("origin") or {}), who=who, token=token, now=now)
    return [entry.ref]


def _conflict(state_dir, row: dict, action: str, who, token, now) -> list[str]:
    old = memstore.find(state_dir, row.get("conflict_with") or "")
    if action == "keep_left":
        return [old.ref] if old else []
    if old is None:
        return _add(state_dir, row, who, token, now, by="bridge") if action in ("keep_right", "keep_both") else []
    if action == "keep_right":  # The old entry takes the new words: one edit, one undo.
        return [memstore.edit(state_dir, old.ref, text=row.get("text") or "", who=who, token=token, now=now).ref]
    suggest = {"kind": old.kind, "scope": old.scope, "owner_key": old.owner_key}  # keep_both: the new words an entry of their own.
    return _add(state_dir, {**row, "suggest": suggest}, who, token, now, by="bridge")


def _written(state_dir, row: dict, action: str, who, token, now) -> list[str]:
    """What the owner's ``action`` on item ``row`` writes; the refs written. 不要 (reject, keep_left) writes nothing."""
    kind, refs = row["type"], [str(ref) for ref in row.get("items") or ()]
    suggest = row.get("suggest") if isinstance(row.get("suggest"), dict) else {}
    if kind == "conflict":
        return _conflict(state_dir, row, {"accept": "keep_right", "reject": "keep_left"}.get(action, action), who, token, now)
    if action not in ("accept", "reject"):
        raise ValueError("这一项只能采纳或不要")
    if action == "reject" or kind not in TYPES:
        return []
    if kind == "archive":  # 收起建议: the entries still in use put away, nothing written.
        return [memstore.archive(state_dir, ref, who=who, because={"source": "weekly"}, token=token, now=now).ref for ref in refs
                if (found := memstore.find(state_dir, ref)) is not None and found.status == "active"]
    if kind == "migrate" and suggest.get("scope") == "project":  # An older release's guardrail: a lead's line carried as a rule.
        return [memstore.confirm(state_dir, ref, who=who, token=token, now=now).ref for ref in refs
                if (found := memstore.find(state_dir, ref)) is not None and found.status == "active"]
    if kind == "learn" and refs and suggest.get("scope") == "global":  # 推断全局, held where it was said: moved, not made again.
        here = memstore.find(state_dir, refs[0])
        if here is not None and here.status == "active" and here.scope != "global":
            return [memstore.promote(state_dir, here.ref, scope="global", who=who, token=token, now=now).ref]
        if here is not None and here.status == "active":
            return [here.ref]
    return _add(state_dir, row, who, token, now, by=_BY.get(kind, "bridge"))


def decide(state_dir, key: str, action: str, *, who: str = "owner", token: str = "", now: float | None = None,
           home=None, base: str = "", to: str = "", kept=()) -> dict:
    """The owner's ``action`` (``ACTIONS``) on item ``key``, one memstore token over every write so one ``memstore.undo`` takes
    it all back: {ok, key, state (accepted/rejected), refs written, undo_token}. ValueError (a Chinese reason) for a key that
    is not there or was decided already. Only the owner's submit gets here; a lead answering for him never writes a rule.
    Each entry written counts as a strong sign of use (``memory_usage.signal`` confirm). An AGENTS.md 建议's (type env, ``_env``)
    reads ``home``, ``base``, ``to`` and ``kept`` (the refs 「改记进记忆」 wrote)."""
    if action not in ACTIONS:
        raise ValueError("不认识这个操作")
    row = _need(state_dir, key)
    token = token or "u-" + secrets.token_hex(6)
    stamp = time.time() if now is None else now
    if row["type"] == "path":
        return _path(state_dir, row, action, who, token, stamp)
    if row["type"] == "env":
        return _env(state_dir, row, action, who, token, stamp, home=home, base=base, to=to, kept=kept)
    refs = _written(state_dir, row, action, who, token, stamp)
    if refs and row["type"] != "archive":  # An entry put away was not of use.
        memory_usage.signal(state_dir, refs, "confirm")
    state = "rejected" if action in ("reject", "keep_left") else "accepted"
    # The token on the item too: an undo of it (app/web/web_memory.py reopen) puts the item back in 待审核.
    memstore.review_set(state_dir, key, state, by=who, now=stamp, refs=refs, token=token)
    return {"ok": True, "key": key, "state": state, "refs": refs, "undo_token": token}


def _path(state_dir, row, action, who, token, now) -> dict:
    """``decide`` of an item of type path: the repo map changed (core/path_memory.py decide), the change on the item
    (``path_done``) for 撤销, no entry of the memory written (``refs`` empty). ValueError (PathError) when the map changed so
    it cannot be done: the item stays open. ``repos.md`` follows at the next turn's start (app/turns/home_turn.py static_block)."""
    from covey.core import path_memory

    if action not in ("accept", "reject"):
        raise ValueError("这一项只能采纳或不要")
    done = path_memory.decide(state_dir, row, action, now=now)
    state = "rejected" if action == "reject" else "accepted"
    memstore.review_set(state_dir, row["key"], state, by=who, now=now, refs=[], token=token,
                        path_done=path_memory.to_dict(done) if done is not None else None)
    return {"ok": True, "key": row["key"], "state": state, "refs": [], "undo_token": token,
            **({"words": done.words} if done is not None else {})}


def env_of(row) -> dict:
    """The ``suggest.env`` of an item of 待审核 of type env ({source, why?, from_code?}); {} for any other."""
    suggest = row.get("suggest") if isinstance(row.get("suggest"), dict) else {}
    found = suggest.get("env") if isinstance(suggest.get("env"), dict) else {}
    return found if row.get("type") == "env" else {}


def env_line(text) -> str:
    """The line an AGENTS.md 建议 saying ``text`` is in AGENTS.md: one item of a list, on one line."""
    line = " ".join(str(text or "").split())
    return line if line.startswith(("- ", "* ")) else "- " + line


def appended(before: str, text) -> str:
    """``before`` (「自己的约定」, or a taken-over home's whole AGENTS.md) with ``env_line`` of ``text`` at its end: right after a
    list it ends with, else after a blank line."""
    line = env_line(text) + "\n"
    body = before.rstrip("\n")
    if not body.strip():
        return before + line
    last = body.splitlines()[-1].lstrip()
    return body + ("\n" if last.startswith(("- ", "* ")) else "\n\n") + line


def _env(state_dir, row, action, who, token, now, *, home, base, to, kept) -> dict:
    """``decide`` of an AGENTS.md 建议 (type env; the module's docstring): {ok, key, state, refs, undo_token, words, home}
    (``home`` true when AGENTS.md was written). ValueError says why nothing changed (the item stays open): not the page, a
    hash the disk no longer has (core/home_files.py Conflict, a ValueError: the page is drawn again from the disk), no
    AGENTS.md, 「改记进记忆」 with nothing written."""
    if action not in ("accept", "reject"):
        raise ValueError("这一项只能采纳或不要")
    found, extra, refs, words, wrote = env_of(row), {}, [], "", False
    code = str(found.get("from_code") or "")
    origin = memstore.find(state_dir, code) if code else None
    if action == "reject":
        state = "rejected"
    elif to == "memory" and origin is not None and origin.status == "active":
        state, words = "rejected", "那条留在记忆里了"  # 整理记忆's: the entry is in the memory already, nothing is written.
    elif to == "memory":
        if not kept:
            raise ValueError("「改记进记忆」要在网页上点")
        state, refs, words = "accepted", [str(ref) for ref in kept], "记进了全局记忆"
        memory_usage.signal(state_dir, refs, "confirm")
    else:
        if home is None:
            raise ValueError(ENV_PAGE)
        done = _env_agents(state_dir, row, home, base, now)
        state, wrote, words = "accepted", True, ENV_DONE
        extra["env_done"] = {"sha": done["sha"], "snapshot": done["snapshot"]}
        if origin is not None and origin.status == "active" and origin.scope == "global":
            refs = [memstore.void(state_dir, origin.ref, who=who, because={"quote": ENV_DONE}, token=token, now=now).ref]
            words += "，原来那条记忆作废了"
    memstore.review_set(state_dir, row["key"], state, by=who, now=now, refs=refs, token=token, **extra)
    return {"ok": True, "key": row["key"], "state": state, "refs": refs, "undo_token": token, "words": words, "home": wrote}


def _env_agents(state_dir, row, home, base, now) -> dict:
    """AGENTS.md with the item's line at the end of 「自己的约定」 (``appended``; a taken-over home's file at its end), written by
    core/home_files.py save under the hash ``base`` the page previewed; its outcome."""
    from pathlib import Path

    from covey.core import home as homes
    from covey.core import home_files

    if not base:
        raise ValueError("要带看预览时 AGENTS.md 的版本（base），刷新页面再试")
    disk = home_files.read_disk(Path(home) / home_files.AGENTS)
    if not disk.exists:
        raise ValueError("主目录还没有 AGENTS.md：先在工作空间里建一份再写进去")
    if disk.text is None:
        raise ValueError("AGENTS.md 不是 UTF-8 文本，网页上改不了")
    if disk.sha != base:
        raise home_files.Conflict(disk.sha, disk.text)
    if homes.rules_span(disk.text) is not None:
        return home_files.save(state_dir, home, home_files.AGENTS, base_sha=base,
                               own=appended(home_files.own_of(disk.text), row.get("text")), now=now)
    return home_files.save(state_dir, home, home_files.AGENTS, base_sha=base, text=appended(disk.text, row.get("text")), now=now)


def undecide_env(state_dir, row, home) -> str:
    """撤销 of an accepted AGENTS.md 建议 (``row``, its ``env_done``): AGENTS.md set back to the text it had before (core/home_files.py
    restore of the snapshot the write kept) when it is still as that write left it; the words. '' when the item wrote nothing
    there. ValueError, nothing put back, when it changed since or there is no home."""
    from pathlib import Path

    from covey.core import home_files

    done = row.get("env_done") if isinstance(row.get("env_done"), dict) else {}
    if row.get("type") != "env" or not done.get("sha"):
        return ""
    if home is None:
        raise ValueError("这条写进了主目录的 AGENTS.md，要在网页上撤销")
    disk = home_files.read_disk(Path(home) / home_files.AGENTS)
    if disk.sha != done["sha"] or not done.get("snapshot"):
        raise ValueError("AGENTS.md 在那之后又改过，没有撤销：要撤就到工作空间里 AGENTS.md 的「历史」换回")
    home_files.restore(state_dir, home, home_files.AGENTS, done["snapshot"], base_sha=disk.sha)
    return "AGENTS.md 换回了写进去之前的样子"


def decide_all(state_dir, action: str, *, keys: list[str] | None = None, who: str = "owner", token: str = "",
               now: float | None = None) -> dict:
    """``accept_all`` / ``reject_all`` on ``keys`` (every open item when empty), under one token: {ok, decided, failed [{key,
    error}], refs, undo_token}. ``accept_all`` never takes an item of ONE_BY_ONE, named or not: an AGENTS.md 建议 is written
    only once previewed, a 收起建议 only by its own 采纳; one named is in ``failed``."""
    if action not in ("accept_all", "reject_all"):
        raise ValueError("不认识这个操作")
    token = token or "u-" + secrets.token_hex(6)
    out = {"ok": True, "decided": [], "failed": [], "refs": [], "undo_token": token}
    alone = {item.key for item in items(state_dir) if item.type in ONE_BY_ONE} if action == "accept_all" else set()
    wanted = list(keys) if keys else [item.key for item in items(state_dir) if item.key not in alone]
    for key in [key for key in wanted if key in alone]:
        out["failed"].append({"key": key, "error": "这一项要逐条看过再采纳"})
    for key in [key for key in wanted if key not in alone]:
        try:
            done = decide(state_dir, key, action.split("_")[0], who=who, token=token, now=now)
        except (ValueError, OSError) as exc:
            out["failed"].append({"key": key, "error": str(exc)})
            continue
        out["decided"].append(key)
        out["refs"] += done["refs"]
    return out


def expire(state_dir, *, now: float | None = None) -> int:
    """Open items older than ``EXPIRE_DAYS`` marked ``expired`` (kept, never deleted); how many. The daily upkeep does it
    (core/memstore.py upkeep, the same ``review_expire``)."""
    return memstore.review_expire(state_dir, days=EXPIRE_DAYS, now=now)
