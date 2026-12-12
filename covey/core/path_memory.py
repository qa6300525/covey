"""常用路径进记忆: what the owner asks to remember of a path, a path's one-line 用途 from its own guide, and 整理记忆's part.

One write port of the repo map for what is not the 常用路径 page (app/web/web_settings.py keeps its own ``repos_add``/``set``/
``remove`` and shares ``named`` here): the owner's explicit words in a topic (``covey repo add|set|remove``, folded by
app/launch/path_notes.py once the turn ends) or to the butler (its tool ``repos_edit``), the 记下 of a light hint of an empty map, and
an item of 待审核 the owner accepts (``decide``). Each change is ``add``, ``edit`` or ``remove`` through core/repomap.py
``update`` (the map's lock, the keys a newer release wrote kept) and comes back as ``Done``: what the entry was and is, so
``revert`` (不对, 撤销) puts it back while nobody changed it since. A path on a device is taken only for a device devices.json
lists (never one it does not, and a device's own 可写/只读 is never changed here: that is the owner's on the page).

A 用途 the owner gave no words for is core/path_probe.py ``describe``'s (the directory's own guide), and what a path is
(``project_of``, ``exists``) is looked at there too, each look bounded. ``eligible`` says whether a path may be noted or
proposed at all (never the home or one of its parents, the data root, the home's run and session roots, a worktree, /tmp, a path
of the map or under one, one the owner said 不用 to). ``proposals`` is 整理记忆's daily look (app/memory/memory_tidy.py): paths of the
observation ledger (core/path_ledger.py) seen in two topics or written to, entries of the map with no 用途 that a topic wrote one
of (the ledger's ``purposes``, T1098) or whose guide says one, and entries whose directory is gone or that no turn used for
IDLE_DAYS; each an item of 待审核 (type ``path``, core/memory_review.py), never a change by itself; ``refresh`` keeps the 用途
drafted on such an item still open the one that is there now. No model, no Feishu call.
"""
from __future__ import annotations

import os
import time
from dataclasses import asdict, dataclass

from covey.core import memstore, path_ledger, repomap, topic_repos
from covey.core.home import TEMP_ROOTS
from covey.core.path_probe import PROBE_SECONDS, describe, exists, project_of
from covey.core.path_probe import bounded as _bounded

NOTE_MAX = 200
NAME_MAX = 64
IDLE_DAYS = 60  # An entry no turn used this long (nor added this recently) is proposed to be put out of the map.
PER_KIND = 5  # Items of each kind 整理记忆 proposes in a day.
MIN_TOPICS = 2  # A path the ledger saw in this many topics (or one written to) is proposed for the map.
STATUS_INPUT = repomap.STATUS_INPUT
OPS = ("add", "note", "remove")  # What an item of 待审核 of type path proposes: 记进来, 补用途, 去掉.
OP_TITLES = {"add": "常用路径建议", "note": "补用途描述", "remove": "失效或久未用路径"}
GONE, IDLE = "missing", "idle"  # Why ``remove`` is proposed.


class PathError(ValueError):
    """Why the map was not changed, in Chinese for the owner (and for the model that asked)."""


@dataclass(frozen=True)
class Done:
    """One change of the map: ``op`` add, edit or remove; the entry before and after (core/repomap.py to_json, None when there
    was none or is none now); ``words`` the receipt."""
    op: str
    name: str
    path: str
    before: dict | None
    after: dict | None
    words: str
    kind: str = "git"
    note: str = ""
    device: str = ""


def done_of(data) -> Done | None:
    if not isinstance(data, dict) or data.get("op") not in ("add", "edit", "remove"):
        return None
    try:
        return Done(**{key: data.get(key) for key in Done.__dataclass_fields__ if key in data})
    except TypeError:
        return None


def to_dict(done: Done) -> dict:
    return asdict(done)


def _under(path, root) -> bool:
    root = os.path.normpath(str(root))
    return path == root or path.startswith(root.rstrip("/") + "/")


def eligible(where, *, home="", skip=(), listed=(), ignored=(), patterns=repomap.EXCLUDE, linked=False) -> str:
    """'' when ``where`` (an absolute path, normalized) may be noted or proposed for the map; else why not: ``home`` (the home
    or one of its parents, a top directory), ``skip`` (core/topic_repos.py skip_roots: the data root, the home's run and session
    roots), ``temp``, ``worktree`` (``linked``, or under the topics' worktrees), ``listed`` (a path of the map, or under one),
    ``ignored`` (the owner said 不用), ``excluded`` (its name matches the map's ``exclude``)."""
    path = os.path.normpath(str(where or ""))
    if not path.startswith("/") or path.count("/") < 2:
        return "home"
    if home and (_under(os.path.normpath(str(home)), path)):
        return "home"  # The home itself, or a directory it is in.
    if path in (os.path.expanduser("~"), "/root") or any(_under(path, root) for root in TEMP_ROOTS):
        return "temp"
    if any(_under(path, root) for root in skip if root):
        return "skip"
    if linked or topic_repos.is_read_worktree(path) or _under(path, str(topic_repos.read_worktrees().parent)):
        return "worktree"
    if any(_under(path, os.path.normpath(str(item))) for item in listed if str(item).startswith("/")):
        return "listed"
    if path in {os.path.normpath(str(item)) for item in ignored}:
        return "ignored"
    if repomap.excluded(os.path.basename(path), patterns):
        return "excluded"
    return ""


def listed_paths(repos) -> list[str]:
    return [os.path.normpath(repo.path) for repo in repos if not repo.device]


# ---- the writes ----------------------------------------------------------------------------------------------------


def named(repos, base, *, name="", alias="") -> str:
    """The name a new entry of ``base`` (its directory's name) gets among ``repos``: ``name`` when given (refused when taken),
    else the directory's name, ``<名字>-<设备>`` for a device's on a clash, then -2, -3."""
    taken = {repo.name for repo in repos}
    if name:
        if name in taken:
            raise PathError(f"已经有叫 {name} 的常用路径")
        return name
    stem = (base or "repo")[:NAME_MAX - 3]
    chosen, number = stem, 2
    if alias and chosen in taken:
        chosen = stem = f"{stem}-{alias}"[:NAME_MAX - 3]
    while chosen in taken:
        chosen, number = f"{stem}-{number}", number + 1
    return chosen


def write_mode(repos, kind, alias) -> str:
    """How a new entry is written: in a worktree when it is a git repository here and the map writes its others so (and none
    of them in place); else in place (a 目录, a device's, a home Covey made)."""
    if alias or kind != "git":
        return "inplace"
    worktree = any(repo.write_mode == "worktree" for repo in repos)
    inplace = any(repo.write_mode == "inplace" and not repo.device and repo.kind == "git" for repo in repos)
    return "worktree" if worktree and not inplace else "inplace"


def _line(text, limit) -> str:
    return " ".join(str(text or "").split())[:limit]


def _find(repos, key) -> int | None:
    key = str(key or "").strip().rstrip("/")
    if not key:
        return None
    for index, repo in enumerate(repos):
        if repo.name == key or repo.path.rstrip("/") == key or (key.startswith("/") and not repo.device
                                                              and os.path.normpath(repo.path) == os.path.normpath(key)):
            return index
    return None


def _update(state_dir, change, start=None):
    try:
        return repomap.update(state_dir, change, start=start)
    except repomap.Unreadable as exc:
        raise PathError(("常用路径（repos.json）的格式不对" if str(exc) == "format" else "常用路径（repos.json）读不出来")
                        + "，没有改动") from None
    except OSError:
        raise PathError("常用路径（repos.json）写不进去，没有改动") from None


def _device_target(where):
    """(alias, the absolute path on it) of ``<别名>:/abs``; ('', '') for a path here. PathError for a device devices.json does not list."""
    alias, remote = repomap.device_path(where)
    if not alias:
        return "", ""
    from covey.core import devices
    if not devices.enabled():
        raise PathError("多设备没开，记不了设备上的路径")
    try:
        devices.current().device(alias)
    except Exception:  # noqa: BLE001 - UnknownDevice, or devices.json that cannot be read
        raise PathError(f"设备 {alias} 不在设备名单里：先在网页设置里的「工作空间」里加这台设备（要你确认），再记这条路径") from None
    return alias, remote


def add(state_dir, where, *, name="", note="", start=None, now=None, timeout=PROBE_SECONDS, by="owner") -> Done:
    """``where`` into the map (an absolute directory here, or ``<别名>:/abs`` on a device devices.json lists), as ``name`` (its
    directory's name by default), with ``note`` (else ``describe``). Already there by its path: its 用途 changed when ``note``
    is given, else nothing (``op`` edit with before == after). ``start``: the map to begin from while repos.json is missing
    (app/web/web_settings.py derived_repos). ``by``: who it is noted by (core/repomap.py ADDED_BY; ``import`` for 首次导入,
    core/first_import.py). PathError says why not."""
    stamp = time.time() if now is None else now
    alias, remote = _device_target(where)
    note = _line(note, NOTE_MAX)
    name = _line(name, NAME_MAX)
    if "/" in name:
        raise PathError("名字里不能有 /")
    if alias:
        from covey.core import devices
        found, kind, why = devices.inspect_dir(state_dir, alias, remote, timeout=timeout)
        if found != "ok":
            raise PathError(why or f"设备 {alias} 上查不了 {remote}")
        path, base, rules, guide = f"{alias}:{remote}", remote.rstrip("/").rpartition("/")[2] or "dir", None, ""
    else:
        text = str(where or "").strip()
        if not text.startswith("/"):
            raise PathError("要写目录的绝对路径，例如 /home/me/project")
        project = project_of(text, timeout=timeout)
        if project is None:
            there = exists(text, timeout=timeout)
            if there is None:
                raise PathError(f"目录 {timeout:g} 秒内没有答复，过一会儿再试")
            if not there:
                raise PathError(f"目录不存在：{text}")
            project = {"path": os.path.normpath(text), "kind": "dir", "linked": False}
        if project["linked"]:
            raise PathError("这是另一个仓库的 worktree：记它的主仓库就行")
        path, kind = os.path.normpath(project["path"]), project["kind"]
        base = os.path.basename(path) or "repo"
        rules = None if kind == "git" else _dir_rules(path)
        guide = "" if note else (_bounded(lambda: describe(path), timeout) or "")
    words = []

    def change(repos):
        index = _find(repos, path)
        if index is not None:
            old = repos[index]
            if note and note != old.note:
                repos[index] = repomap.replace(old, note=note)
            words.append(("edit", old, repos[index]))
            return repos
        added = repomap.Repo(name=named(repos, base, name=name, alias=alias), path=path, note=note or guide,
                             write_mode=write_mode(repos, kind, alias), added_by=by, kind=kind, device=alias,
                             extra={"added_at": stamp}, **({"rules": rules} if rules else {}))
        words.append(("add", None, added))
        return [*repos, added]

    _update(state_dir, change, start)
    op, before, after = words[0]
    if path.startswith("/"):
        path_ledger.forget(state_dir, path, now=stamp)
    shown = f"{after.name}（{after.note}）" if after.note else after.name
    if op == "add":
        text = f"已记下常用路径：{shown}"
    elif before.note != after.note:
        text = f"已改常用路径的用途：{shown}"
    else:
        text = f"已在常用路径里：{shown}"
    return Done(op="add" if op == "add" else "edit", name=after.name, path=after.path,
                before=None if before is None else repomap.to_json(before), after=repomap.to_json(after), words=text,
                kind=after.kind, note=after.note, device=after.device)


def _dir_rules(directory) -> tuple:
    try:
        if not any(os.path.isfile(os.path.join(directory, n)) for n in ("AGENTS.md", "CLAUDE.md")) and \
                os.path.isfile(os.path.join(directory, "README.md")):
            return ("README.md",)
    except OSError:
        pass
    return repomap.Repo.__dataclass_fields__["rules"].default


def edit(state_dir, key, *, note=None, status=None, start=None) -> Done:
    """The 用途 (``note``) and the 状态 (``status``: active, readonly, frozen or their Chinese words) of the entry named ``key``
    (or of that path), those given. A device's entry made 可用 keeps its device as it is: a read-only device stays so (said)."""
    if status is not None:
        status = STATUS_INPUT.get(str(status).strip())
        if status is None:
            raise PathError("状态只能是 可用、只读 或 冻结")
    if note is None and status is None:
        raise PathError("没有要改的：给用途，或 可用、只读、冻结")
    note = None if note is None else _line(note, NOTE_MAX)
    found = []

    def change(repos):
        index = _find(repos, key)
        if index is None:
            raise PathError(f"常用路径里没有 {key}")
        old = repos[index]
        fields = {k: v for k, v in (("note", note), ("status", status)) if v is not None}
        repos[index] = repomap.replace(old, **fields, extra={k: v for k, v in old.extra.items() if k not in fields})
        found.append((old, repos[index]))
        return repos

    _update(state_dir, change, start)
    before, after = found[0]
    parts = []
    if status is not None and status != before.status:
        parts.append(repomap.STATUS_WORDS.get(status, status))
    if note is not None and note != before.note:
        parts.append(f"用途：{note}" if note else "用途清空")
    text = f"已改常用路径：{after.name}（{'，'.join(parts)}）" if parts else f"常用路径 {after.name} 本来就是这样"
    if status == "active" and after.device:
        access = _device_access(after.device)
        if access == "read":
            text += f"；设备 {after.device} 是只读的，要改可写请在网页设置的「工作空间」里改那台设备"
    return Done(op="edit", name=after.name, path=after.path, before=repomap.to_json(before), after=repomap.to_json(after),
                words=text, kind=after.kind, note=after.note, device=after.device)


def _device_access(alias) -> str:
    try:
        from covey.core import devices
        return str(getattr(devices.current().devices.get(alias), "access", "") or "")
    except Exception:  # noqa: BLE001 - no word of the device then
        return ""


def remove(state_dir, key, *, start=None) -> Done:
    """The entry named ``key`` (or of that path) out of the map; the directory stays."""
    found = []

    def change(repos):
        index = _find(repos, key)
        if index is None:
            raise PathError(f"常用路径里没有 {key}")
        found.append(repos[index])
        return [repo for i, repo in enumerate(repos) if i != index]

    _update(state_dir, change, start)
    old = found[0]
    return Done(op="remove", name=old.name, path=old.path, before=repomap.to_json(old), after=None,
                words=f"已从常用路径去掉：{old.name}（目录没动）", kind=old.kind, note=old.note, device=old.device)


def _same(repo, data) -> bool:
    """Whether ``repo`` is the entry ``data`` (core/repomap.py to_json) says, as far as the owner sees it."""
    return isinstance(data, dict) and all(getattr(repo, key) == data.get(key, getattr(repo, key))
                                          for key in ("name", "path", "note", "status", "write_mode", "kind"))


def revert(state_dir, done: Done) -> str:
    """``done`` taken back while the entry is as it left it: an added one out again, an edited one as it was, a removed one
    back. The receipt; PathError when it changed since (or is gone, or another took its name)."""
    def change(repos):
        index = next((i for i, repo in enumerate(repos) if done.after and repo.name == done.after.get("name")
                      and repo.path == done.after.get("path")), None)
        if done.after is not None:
            if index is None or not _same(repos[index], done.after):
                raise PathError(f"{done.name} 后来又改过了，没有撤销")
            if done.before is None:
                return [repo for i, repo in enumerate(repos) if i != index]
            old = repomap.from_json(done.before)
            if old is None:
                raise PathError("原来那条读不出来，没有撤销")
            repos[index] = old
            return repos
        old = repomap.from_json(done.before)
        if old is None:
            raise PathError("原来那条读不出来，没有撤销")
        if any(repo.name == old.name or repo.path == old.path for repo in repos):
            raise PathError(f"常用路径里又有了 {old.name}，没有撤销")
        return [*repos, old]

    _update(state_dir, change)
    return {"add": f"已撤销：{done.name} 不在常用路径里了", "edit": f"已撤销：{done.name} 改回原来的样子",
            "remove": f"已撤销：{done.name} 回到常用路径"}[done.op]


# ---- 整理记忆's part --------------------------------------------------------------------------------------------------


def _item(op, name, where, *, kind="git", device="", note="", topics=0, reason="", now=0.0) -> dict:
    """An item of 待审核 (core/memory_review.py ReviewItem's fields) of type path: its text is what makes it one proposal
    (core/memstore.py review_fp), the path and what to do; the 用途 drafted is ``suggest.path.note``."""
    verb = {"add": "记进常用路径", "note": "补上用途", "remove": "从常用路径去掉"}[op]
    text = f"{verb}：{where}"
    data = {"op": op, "name": name, "path": where, "kind": kind, "device": device, "note": note}
    if topics:
        data["topics"] = topics
    if reason:
        data["reason"] = reason
    return {"type": "path", "title": f"{OP_TITLES[op]}：{name}"[:40], "text": text, "created_at": now,
            "suggest": {"kind": "note", "scope": "global", "path": data}}


def proposals(state_dir, home="", *, now=None, timeout=PROBE_SECONDS, ledger=None) -> list[dict]:
    """The items of 待审核 整理记忆 proposes today (the module's docstring), at most PER_KIND of each op: paths the ledger saw
    in MIN_TOPICS topics or written to (``add``, with the 用途 its guide says), entries of the map without a 用途 whose guide
    says one (``note``; the line a topic that used it wrote, core/path_ledger.py ``purposes``, before the guide's), entries whose directory is gone or that no turn used for IDLE_DAYS (``remove``). Never a device's."""
    stamp = time.time() if now is None else now
    repos = repomap.read(state_dir)
    data = path_ledger.read(state_dir) if ledger is None else ledger
    written = {key: str(row.get("note") or "") for key, row in (data.get("purposes") or {}).items() if isinstance(row, dict)}
    skip = topic_repos.skip_roots(state_dir, home) if home else ()
    listed, ignored = listed_paths(repos), set(data["ignored"])
    patterns = repomap.exclude(state_dir)
    out = []
    rows = sorted(data["paths"].items(), key=lambda pair: (-len(pair[1].get("topics") or ()), -float(pair[1].get("last_at") or 0)))
    for where, row in rows:
        if len([item for item in out if item["suggest"]["path"]["op"] == "add"]) >= PER_KIND:
            break
        topics = len(row.get("topics") or ())
        if topics < MIN_TOPICS and not int(row.get("writes") or 0):
            continue
        if eligible(where, home=home, skip=skip, listed=listed, ignored=ignored, patterns=patterns):
            continue
        project = project_of(where, timeout=timeout)
        if project is None or project["linked"] or os.path.normpath(project["path"]) != where:
            continue
        note = written.get(where) or _bounded(lambda: describe(where), timeout) or ""
        out.append(_item("add", str(row.get("name") or os.path.basename(where)), where, kind=project["kind"], note=note,
                         topics=topics, now=stamp))
    notes = removes = 0
    for repo in repos:
        if repo.device:
            continue  # A device's directory is not looked at from here.
        there = exists(repo.path, timeout=timeout)
        if there is False and removes < PER_KIND:
            out.append(_item("remove", repo.name, repo.path, kind=repo.kind, note=repo.note, reason=GONE, now=stamp))
            removes += 1
            continue
        if there is not True:
            continue
        added = float(repo.extra.get("added_at") or 0) if isinstance(repo.extra.get("added_at"), (int, float)) else 0.0
        last = max(float(repo.last_used or 0), added)
        if last and stamp - last > IDLE_DAYS * 86400 and removes < PER_KIND:
            out.append(_item("remove", repo.name, repo.path, kind=repo.kind, note=repo.note, reason=IDLE, now=stamp))
            removes += 1
            continue
        if not repo.note.strip() and notes < PER_KIND:
            found = written.get(os.path.normpath(repo.path)) or _bounded(lambda: describe(repo.path), timeout) or ""
            if found:
                out.append(_item("note", repo.name, repo.path, kind=repo.kind, note=found, now=stamp))
                notes += 1
    return out


def refresh(state_dir, items, put, *, now=None) -> int:
    """The 用途 drafted on the open items of 待审核 that ``items`` (``proposals``) proposed again brought up to what their guide
    says now (a topic wrote one, core/path_ledger.py ``purposes``; it changed; or core/path_probe.py ``describe`` reads it
    better than when it was proposed): ``put`` is core/memstore.py review_put_many's (key, new) of each. Only an ``add`` or ``note`` the owner has not decided, nor typed a
    用途 of his own into (``edited``: laid on at a 采纳 that failed); how many changed."""
    changed = 0
    open_rows = {row["key"]: row for row in memstore.review_items(state_dir)}
    for item, (key, new) in zip(items, put):
        data = item["suggest"]["path"]
        row = open_rows.get(key)
        held = path_of(row) if row is not None and not new else {}
        if held.get("op") not in ("add", "note") or held.get("edited") or held.get("path") != data["path"]:
            continue
        if str(held.get("note") or "") == data["note"]:
            continue
        suggest = dict(row["suggest"])
        suggest["path"] = {**held, "note": data["note"]}
        if memstore.review_set(state_dir, key, "open", by="bridge", now=now, suggest=suggest) is not None:
            changed += 1
    return changed


def path_of(row) -> dict:
    """The ``suggest.path`` of an item of 待审核 of type path; {} for any other."""
    suggest = row.get("suggest") if isinstance(row.get("suggest"), dict) else {}
    found = suggest.get("path") if isinstance(suggest.get("path"), dict) else {}
    return found if row.get("type") == "path" and found.get("op") in OPS else {}


def decide(state_dir, row, action, *, now=None) -> Done | None:
    """The owner's ``action`` (accept, reject) on the item ``row`` of type path: 采纳 does what it proposes (``add`` with its
    用途, ``note`` the 用途, ``remove``), the change (None when it wrote nothing); 不要 of an ``add`` puts the path on the
    ledger's ignored list (never proposed again), of the others leaves the map as it is. PathError when the map was changed
    since so it cannot be done (the entry gone, the path in the map already under another name)."""
    data = path_of(row)
    if not data:
        raise PathError("这一项说的路径读不出来")
    if action == "reject":
        if data["op"] == "add":
            path_ledger.ignore(state_dir, data["path"], now=now)
        return None
    if data["op"] == "add":
        return add(state_dir, data["path"], name=str(data.get("name") or ""), note=str(data.get("note") or ""), now=now)
    if data["op"] == "note":
        if not str(data.get("note") or "").strip():
            raise PathError("没有要补的用途")
        return edit(state_dir, data.get("path") or data.get("name"), note=str(data.get("note")))
    return remove(state_dir, data.get("path") or data.get("name"))


def undecide(state_dir, row) -> str:
    """撤销 of the owner's decision on the item ``row`` of type path (its ``path_done``, ``state``): what 采纳 changed put back
    (``revert``), a 不要 of an ``add`` off the ignored list. The receipt; PathError when the map changed since."""
    data = path_of(row)
    if row.get("state") == "rejected":
        if data.get("op") == "add":
            path_ledger.unignore(state_dir, data.get("path"))
        return ""
    done = done_of(row.get("path_done"))
    return revert(state_dir, done) if done is not None and done.before != done.after else ""
