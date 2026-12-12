"""The home's files as the web page reads and writes them (data contract v52): its AGENTS.md and .ignore, the home block of
the 设置 item and the ``home_files`` item (docs/web.md 数据约定 v52).

- What is read (``Reader``): AGENTS.md, CLAUDE.md and .ignore, each read again only when its (mtime, size) moved; the skills
  under ``.skills`` two levels deep (``skills``) again only when a folder's mtime moved. The home block (``page``) holds the
  metadata and .ignore, never the text of AGENTS.md: that goes in the ``home_files`` item (``files``), pushed when its hash
  moved, so a slow read of it holds up neither the 设置 item nor a setting's receipt.
- What is written (``save``, ``restore``): only on the owner's word from the page, never under core/locks.py LOCK. The page
  says the hash it opened the file at (``base_sha``); the disk is read again and a file someone changed since (a terminal) is
  never overwritten (``Conflict``: its text and hash, nothing written). At most MAX_BYTES. In a home Covey made the page sends
  只「自己的约定」(``own``) and the file is put together again from this release's standard part (core/home.py RULES), its
  marks one pair; a taken-over home's whole text (``text``). Before a taken-over home's file, or the owner's part of a home
  Covey made, is changed, the old text is kept (``snapshot``: <state>/home-files/<file>/, KEPT at most, none older than
  KEPT_DAYS). The file is replaced whole (core/home.py ``replace_file``, its mode kept); CLAUDE.md follows AGENTS.md by the
  table of ``sync_claude``; every write is a line of <state>/home-files/log.jsonl.
- ``check_config``: home.json's templates as the page may set them (``{home}/`` first, TEMPLATE_VARS only, no ``..``, a
  topic's own directory, the runs ending in ``/{run}``).
"""
from __future__ import annotations

import dataclasses
import difflib
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from covey.core import home as homes
from covey.core.state import atomic_write_bytes, ensure_private_dir

AGENTS, CLAUDE, IGNORE = "AGENTS.md", "CLAUDE.md", ".ignore"
FILES = (AGENTS, IGNORE)  # The files the page may write.
MAX_BYTES = 64 * 1024
KEPT, KEPT_DAYS = 30, 30  # Snapshots of a file: at most this many, none older than this many days.
FOLDER, LOG = "home-files", "log.jsonl"
LOG_KEPT, LOG_BYTES = 300, 256 * 1024  # log.jsonl is cut to its last LOG_KEPT lines once it is over LOG_BYTES.
HISTORY = 30  # The log lines the ``home_files`` item carries, newest first.
SNAPSHOT = re.compile(r"\d{8}-\d{6}-[0-9a-f]{8}\.md")
IGNORE_LINES = 200  # The lines of .ignore the home block carries.
SKILLS_MAX, SKILLS_SCAN, SKILL_WORDS = 60, 200, 30  # Skills listed; folders looked at; characters of a description.
PEEK_LINES, PEEK_BYTES = 60, 1024 * 1024  # A repository's AGENTS.md as the page previews it (``peek``).
SHOT_BYTES = 256 * 1024  # A snapshot's text as the page compares it (``shot``, v55): at most this much of it.
TEMPLATE_MAX = 300
TEMPLATE_VAR = re.compile(r"\{([^{}]*)\}")
TOPIC_VARS = ("no", "topic8")  # One of them names a topic's own directory.
WRITE_SECONDS = 10.0  # How long a save waits for another one of this process to end.
CONFLICT = "终端里有人改过这份文件，没有覆盖：页面已换成磁盘上的最新内容"
_WRITE = threading.Lock()  # One save or restore at a time in this process (the page's two tabs); never core/locks.py LOCK.


def digest(data: bytes) -> str:
    """The hash the page and Covey compare a file by: sha256 of its bytes, hex; '' for a file that is not there."""
    return hashlib.sha256(data).hexdigest()


class Conflict(ValueError):
    """The file changed on disk since the page opened it: nothing was written. ``sha`` and ``text`` are the disk's."""

    def __init__(self, sha: str, text: str) -> None:
        super().__init__(CONFLICT)
        self.sha, self.text = sha, text


@dataclasses.dataclass(frozen=True)
class Disk:
    """A file of the home as read: ``data`` its bytes (b'' when not there), ``text`` decoded (None: not UTF-8)."""
    exists: bool
    data: bytes = b""
    mtime: float = 0.0
    link: bool = False

    @property
    def sha(self) -> str:
        return digest(self.data) if self.exists else ""

    @property
    def text(self):
        try:
            return self.data.decode("utf-8")
        except UnicodeDecodeError:
            return None


def read_disk(path) -> Disk:
    """``path`` read now (a link followed). Not there: ``Disk(False)``; OSError for one that is there and cannot be read."""
    path = Path(path)
    try:
        link = path.is_symlink()
        data = path.read_bytes()
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return Disk(False, link=path.is_symlink())
    return Disk(True, data, mtime, link)


def own_of(text: str):
    """The owner's part of ``text`` (an AGENTS.md with one pair of marks): every line after the end mark, as written; None
    without the pair."""
    span = homes.rules_span(text)
    if span is None:
        return None
    return "".join(text.splitlines(keepends=True)[span[1] + 1:])


def with_own(text: str, own: str, rules: str = "") -> str:
    """``text`` (one pair of marks) with this release's standard part (``rules``, the deployment's: core/home.py
    ``standard_part``; RULES when not given) and ``own`` after it; what was before the begin mark kept."""
    begin, _ = homes.rules_span(text)
    return "".join(text.splitlines(keepends=True)[:begin]) + (rules or homes.RULES) + own


def rules_of(text):
    """The home block's ``rules`` of an AGENTS.md holding ``text``: {version, intact, latest} (``intact``: one pair of marks in
    order, so it is kept up to date; ``latest``: this release's version), None with no begin mark."""
    if text is None:
        return None
    version = homes.rules_version(text)
    if version is None:
        return None
    return {"version": version, "intact": homes.rules_span(text) is not None, "latest": homes.RULES_VERSION}


def lines_of(text) -> int:
    return len(text.splitlines()) if text else 0


def claude_state(home) -> str:
    """How the home's CLAUDE.md stands to its AGENTS.md: ``symlink``, ``absent``, ``same`` (the same bytes) or ``differs``."""
    claude, agents = Path(home) / CLAUDE, Path(home) / AGENTS
    if claude.is_symlink():
        return "symlink"
    found = read_disk(claude)
    if not found.exists:
        return "absent"
    return "same" if found.data == read_disk(agents).data else "differs"


# -- reads, cached by stamp --------------------------------------------------------------------------------------------------

class Reader:
    """The home's files read again only when their (mtime_ns, size) moved; the skills again only when a folder's mtime did.
    One for the Bridge (app/web/web_settings.py), shared by the home block and the ``home_files`` item; thread safe."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.files = {}  # path -> (stamp, Disk)
        self.skill_list = None  # (key, list)

    def read(self, path) -> Disk:
        path = Path(path)
        try:
            stat = path.stat()
        except FileNotFoundError:
            with self.lock:
                self.files.pop(str(path), None)
            return Disk(False, link=path.is_symlink())
        stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        with self.lock:
            kept = self.files.get(str(path))
        if kept is not None and kept[0] == stamp:
            return kept[1]
        found = read_disk(path)
        with self.lock:
            self.files[str(path)] = (stamp, found)
        return found

    def agents(self, home) -> dict | None:
        """The home block's ``agents``: {size, mtime, sha, rules, own_lines, claude}; None when AGENTS.md is not there."""
        found = self.read(Path(home) / AGENTS)
        if not found.exists:
            return None
        text = found.text
        own = own_of(text) if text is not None else None
        claude = Path(home) / CLAUDE
        if claude.is_symlink():
            relation = "symlink"
        else:
            other = self.read(claude)
            relation = "absent" if not other.exists else ("same" if other.data == found.data else "differs")
        return {"size": len(found.data), "mtime": int(found.mtime), "sha": found.sha, "rules": rules_of(text),
                "own_lines": lines_of(own) if own is not None else 0, "claude": relation,
                **({} if text is not None else {"error": "不是 UTF-8 文本，网页上改不了"})}

    def ignore(self, home) -> dict | None:
        """The home block's ``ignore``: {sha, text (IGNORE_LINES lines at most), lines}; None when .ignore is not there."""
        found = self.read(Path(home) / IGNORE)
        if not found.exists:
            return None
        text = found.text if found.text is not None else found.data.decode("utf-8", "replace")
        return {"sha": found.sha, "text": "".join(text.splitlines(keepends=True)[:IGNORE_LINES]), "lines": lines_of(text)}

    def skills(self, home) -> list:
        """The home block's ``skills``: [{name, desc, depth}] of the folders with a SKILL.md under ``.skills``, one level
        (``<名字>``) or two (``<组>/<名字>``), SKILLS_MAX at most; a skill's own folder is not looked into. [] without .skills."""
        root = Path(home) / ".skills"
        try:
            top = sorted((entry for entry in os.scandir(root) if not entry.name.startswith(".") and _is_dir(entry)),
                         key=lambda entry: entry.name)[:SKILLS_SCAN]
            key = (str(root), root.stat().st_mtime_ns, tuple((entry.name, _mtime(entry)) for entry in top))
        except OSError:
            return []
        with self.lock:
            if self.skill_list is not None and self.skill_list[0] == key:
                return self.skill_list[1]
        found, looked = [], 0
        for entry in top:
            if len(found) >= SKILLS_MAX:
                break
            folder = Path(entry.path)
            if (folder / "SKILL.md").is_file():
                found.append({"name": entry.name, "desc": skill_words(folder / "SKILL.md"), "depth": 1})
                continue
            try:
                inner = sorted((each for each in os.scandir(folder) if not each.name.startswith(".") and _is_dir(each)),
                               key=lambda each: each.name)
            except OSError:
                continue
            for each in inner:
                looked += 1
                if len(found) >= SKILLS_MAX or looked > SKILLS_SCAN:
                    break
                if (Path(each.path) / "SKILL.md").is_file():
                    found.append({"name": f"{entry.name}/{each.name}", "desc": skill_words(Path(each.path) / "SKILL.md"),
                                  "depth": 2})
        with self.lock:
            self.skill_list = (key, found)
        return found


def _is_dir(entry) -> bool:
    try:
        return entry.is_dir()
    except OSError:
        return False


def _mtime(entry) -> int:
    try:
        return entry.stat().st_mtime_ns
    except OSError:
        return 0


def skill_words(path) -> str:
    """The first SKILL_WORDS characters of a SKILL.md's ``description`` (its front matter); '' without one."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            head = handle.read(4096)
    except OSError:
        return ""
    if not head.startswith("---"):
        return ""
    for line in head.splitlines()[1:]:
        if line.strip() == "---":
            break
        if line.startswith("description:"):
            words = " ".join(line[len("description:"):].strip().strip("'\"").split())
            return words[:SKILL_WORDS]
    return ""


def rounded(count: int) -> int:
    """``count`` (free bytes) to two significant digits: the block's hash then moves with the disk's use by a percent or so, not
    with every file a topic writes (each new hash is a push of the whole 设置 item)."""
    count = max(0, int(count))
    if count < 100:
        return count
    step = 10 ** (len(str(count)) - 2)
    return count // step * step


def page(state_dir, home, reader: Reader) -> dict:
    """The 设置 item's ``home`` (SettingsHomePage): where the home is and what kind (core/home.py ``kind``), its disk's free
    bytes (``rounded``), home.json as the page may change it (``config``), AGENTS.md's metadata (``agents``: no text), .ignore, the skills,
    ``switch`` (null: the change of home is not here yet) and ``can`` (``edit``: the home is a directory Covey may write)."""
    home = Path(home)
    config = homes.read(state_dir)
    try:
        import shutil
        free = {"bytes": rounded(shutil.disk_usage(home).free)}
    except OSError:
        free = None
    is_dir = home.is_dir()
    return {"path": str(home), "kind": homes.kind(home), "free": free,
            "config": {**dataclasses.asdict(config), "configured": homes.configured(state_dir)},
            "agents": reader.agents(home) if is_dir else None, "ignore": reader.ignore(home) if is_dir else None,
            "skills": reader.skills(home) if is_dir else [], "switch": None,
            "can": {"switch": False, "edit": is_dir and os.access(home, os.W_OK)}}


def files(state_dir, home, reader: Reader, peeks=None, result=None, shots=None) -> dict:
    """The ``home_files`` item (HomeFiles): ``agents`` {sha, text, own} (None when AGENTS.md is not there; ``own`` the owner's
    part of one with one pair of marks, else None); ``snapshots`` {file: [{name, at, size}]} newest first; ``history`` the
    last HISTORY lines of log.jsonl, newest first; ``peek`` the repositories' AGENTS.md the page asked to see (``peeks``);
    ``shots`` the snapshots' texts the page asked to compare (v55, ``shot``: "<file>/<name>" -> {file, name, sha, text, size});
    ``result`` the last save's or restore's outcome (``op``: the page's op_id)."""
    found = reader.read(Path(home) / AGENTS)
    text = found.text if found.exists else None
    agents = None
    if found.exists:
        agents = {"sha": found.sha, "text": text if text is not None else "", "own": own_of(text) if text is not None else None,
                  **({} if text is not None else {"error": "不是 UTF-8 文本，网页上改不了"})}
    return {"agents": agents, "snapshots": {name: snapshots(state_dir, name) for name in FILES},
            "history": history(state_dir), "peek": dict(peeks or {}), "shots": dict(shots or {}),
            **({"result": result} if result else {})}


# -- writes ------------------------------------------------------------------------------------------------------------------

def folder(state_dir, file) -> Path:
    return Path(state_dir) / FOLDER / file


def snapshot(state_dir, file, data: bytes, sha: str, now: float) -> str:
    """The old ``data`` of ``file`` kept as <state>/home-files/<file>/<时间>-<sha 前 8 位>.md (private), then the old ones
    pruned (``prune``); its name. One of the same second and the same text is there already: kept as it is."""
    where = folder(state_dir, file)
    ensure_private_dir(where.parent)
    ensure_private_dir(where)
    name = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{sha[:8]}.md"
    if not (where / name).exists():
        atomic_write_bytes(where / name, data, notify=False)
        os.utime(where / name, (now, now))  # Its age is the save's (``prune``), as its name says.
    prune(state_dir, file, now)
    return name


def prune(state_dir, file, now: float) -> None:
    """``file``'s snapshots past the KEPT newest, and every one older than KEPT_DAYS, removed."""
    kept = _listed(state_dir, file)
    for index, (name, stat) in enumerate(kept):
        if index >= KEPT or now - stat.st_mtime > KEPT_DAYS * 86400:
            try:
                (folder(state_dir, file) / name).unlink()
            except OSError:
                pass


def _listed(state_dir, file) -> list:
    """[(name, stat)] of ``file``'s snapshots, newest first."""
    try:
        entries = [(entry.name, entry.stat()) for entry in os.scandir(folder(state_dir, file)) if SNAPSHOT.fullmatch(entry.name)]
    except OSError:
        return []
    return sorted(entries, key=lambda pair: (pair[0][:15], pair[1].st_mtime), reverse=True)


def snapshots(state_dir, file) -> list:
    """``file``'s snapshots as the page lists them, newest first: [{name, at, size}]."""
    return [{"name": name, "at": int(stat.st_mtime), "size": stat.st_size} for name, stat in _listed(state_dir, file)[:KEPT]]


def shot(state_dir, file, name) -> dict:
    """One of ``file``'s snapshots as the page compares it with the file now (``home_snapshot_peek``, v55): {file, name, sha,
    text, size} (``text`` at most SHOT_BYTES of it, ``cut`` when there was more). ValueError when it is not one or is gone."""
    if file not in FILES:
        raise ValueError("只能看主目录的 AGENTS.md 和 .ignore 的历史")
    if not isinstance(name, str) or not SNAPSHOT.fullmatch(name):
        raise ValueError("没有这一版")
    try:
        with open(folder(state_dir, file) / name, "rb") as handle:
            data = handle.read(SHOT_BYTES + 1)
    except FileNotFoundError:
        raise ValueError("这一版已经不在了（超过 30 份或 30 天的会删掉）") from None
    except OSError as exc:
        raise ValueError(f"这一版读不出来（{type(exc).__name__}）") from None
    cut = len(data) > SHOT_BYTES
    data = data[:SHOT_BYTES]
    return {"file": file, "name": name, "sha": digest(data), "text": data.decode("utf-8", "replace"), "size": len(data),
            **({"cut": True} if cut else {})}


def log(state_dir, entry: dict) -> None:
    """One line of <state>/home-files/log.jsonl; cut to its last LOG_KEPT lines once it is over LOG_BYTES."""
    path = Path(state_dir) / FOLDER / LOG
    ensure_private_dir(path.parent)
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line)
    try:
        if path.stat().st_size > LOG_BYTES:
            kept = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[-LOG_KEPT:]
            atomic_write_bytes(path, "".join(kept).encode("utf-8"), notify=False)
    except OSError:
        pass


def history(state_dir) -> list:
    """The last HISTORY lines of log.jsonl, newest first; [] when there is none."""
    path = Path(state_dir) / FOLDER / LOG
    try:
        rows = path.read_text(encoding="utf-8", errors="replace").splitlines()[-HISTORY:]
    except OSError:
        return []
    found = []
    for row in reversed(rows):
        try:
            entry = json.loads(row)
        except ValueError:
            continue
        if isinstance(entry, dict):
            found.append(entry)
    return found


def changed_lines(old: str, new: str) -> tuple[int, int]:
    """(lines added, lines removed) from ``old`` to ``new``."""
    added = removed = 0
    for line in difflib.ndiff(old.splitlines(), new.splitlines()):
        added += line.startswith("+ ")
        removed += line.startswith("- ")
    return added, removed


def sync_claude(state_dir, home, kind: str, old: Disk, new: bytes, now: float) -> str:
    """CLAUDE.md after AGENTS.md was saved (DESIGN 3.3): a link is left (it follows); in a home Covey made it becomes the same
    text (one that differed is kept as a snapshot first); in a taken-over home it is never made, and it is changed only when it
    was the same as AGENTS.md before the save. What it is now: ``symlink``, ``same``, ``absent`` or ``differs``."""
    path = Path(home) / CLAUDE
    if path.is_symlink():
        return "symlink"
    found = read_disk(path)
    if found.exists and found.data == new:
        return "same"
    if kind == "seeded":
        if found.exists and found.data != old.data:
            snapshot(state_dir, CLAUDE, found.data, found.sha, now)
        homes.replace_file(path, new)
        return "same"
    if not found.exists:
        return "absent"
    if old.exists and found.data == old.data:
        homes.replace_file(path, new)
        return "same"
    return "differs"


def save(state_dir, home, file, *, base_sha, own=None, text=None, op="save", snapshot_name="", now=None) -> dict:
    """``home_file_save``: ``file`` (FILES) of ``home`` written as the page asked, outside core/locks.py LOCK. ``base_sha`` is
    the hash the page opened it at ('' for a file that was not there): the disk differs, ``Conflict``, nothing written. In a
    home Covey made AGENTS.md takes ``own`` (the owner's part: put together again from this release's standard part); a
    taken-over home's, or one whose marks are not one pair, takes ``text`` (the whole file); .ignore takes ``text``. ValueError
    says why not (over MAX_BYTES, marks the owner's part would break, no home). {sha, changed, claude, snapshot}: ``claude``
    as ``sync_claude`` left it (AGENTS.md only), ``snapshot`` the name the old text was kept as ('' when none was)."""
    now = time.time() if now is None else now
    if file not in FILES:
        raise ValueError("只能改主目录的 AGENTS.md 和 .ignore")
    if (own is None) == (text is None):
        raise ValueError("要给 own（自己的约定）或 text（整份）中的一个")
    if file != AGENTS and own is not None:
        raise ValueError(f"{file} 只收整份（text）")
    for value in (own, text):
        if value is not None and (not isinstance(value, str) or "\x00" in value):
            raise ValueError("内容要是文字")
    if not isinstance(base_sha, str):
        raise ValueError("要带打开时的 base_sha")
    home = Path(home)
    if not home.is_dir():
        raise ValueError(f"主目录不在了：{home}")
    if not _WRITE.acquire(timeout=WRITE_SECONDS):
        raise ValueError("上一次保存还没写完，稍后再试")
    try:
        return _save(state_dir, home, file, base_sha, own, text, op, snapshot_name, now)
    finally:
        _WRITE.release()


def _save(state_dir, home, file, base_sha, own, text, op, snapshot_name, now) -> dict:
    path = home / file
    old = read_disk(path)
    if old.sha != base_sha:
        raise Conflict(old.sha, old.text if old.text is not None else "")
    if old.exists and old.text is None:
        raise ValueError(f"{file} 不是 UTF-8 文本，网页上改不了")
    kind = homes.kind(home)
    before = old.text or ""
    span = homes.rules_span(before) if file == AGENTS else None
    if own is not None:
        if span is None:
            raise ValueError("AGENTS.md 里没有完整的一对标准段标记，只改「自己的约定」拼不回去：请改整份")
        after = with_own(before, own, homes.standard_part(homes.read(state_dir)))
        if homes.rules_span(after) is None:
            raise ValueError("「自己的约定」里不能有标准段的开始或结束标记")
    else:
        if file == AGENTS and kind == "seeded" and span is not None:
            raise ValueError("Covey 新建的主目录只改「自己的约定」，标准段由 Covey 管")
        after = text
    data = after.encode("utf-8")
    if len(data) > MAX_BYTES:
        raise ValueError(f"{file} 超过 {MAX_BYTES // 1024} KB（现在 {len(data) // 1024} KB），没有保存")
    if old.exists and data == old.data:
        return {"sha": old.sha, "changed": False, "claude": claude_state(home) if file == AGENTS else "", "snapshot": ""}
    kept = ""
    owners = file != AGENTS or kind == "adopted" or own_of(before) != own_of(after)
    if old.exists and owners:
        kept = snapshot(state_dir, file, old.data, old.sha, now)
    homes.replace_file(path, data)
    claude = sync_claude(state_dir, home, kind, old, data, now) if file == AGENTS else ""
    added, removed = changed_lines(before, after)
    log(state_dir, {"at": round(now, 3), "file": file, "from_sha": old.sha, "to_sha": digest(data), "by": "web", "op": op,
                    "snapshot": kept, "claude": claude, "added": added, "removed": removed,
                    **({"from_snapshot": snapshot_name} if snapshot_name else {})})
    return {"sha": digest(data), "changed": True, "claude": claude, "snapshot": kept}


def restore(state_dir, home, file, name, *, base_sha, now=None) -> dict:
    """``home_file_restore``: ``file`` set back to its snapshot ``name``, a save of its own (``save``: the hash checked, the text
    now kept as a snapshot first). In a home Covey made whose AGENTS.md has its marks, the snapshot's owner's part goes back
    under this release's standard part."""
    if file not in FILES:
        raise ValueError("只能换回主目录的 AGENTS.md 和 .ignore")
    if not isinstance(name, str) or not SNAPSHOT.fullmatch(name):
        raise ValueError("没有这一版")
    try:
        data = (folder(state_dir, file) / name).read_bytes()
    except FileNotFoundError:
        raise ValueError("这一版已经不在了（超过 30 份或 30 天的会删掉）") from None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("这一版不是 UTF-8 文本") from None
    home = Path(home)
    disk = read_disk(home / file)
    if file == AGENTS and homes.kind(home) == "seeded" and homes.rules_span(disk.text or "") is not None:
        own = own_of(text)
        if own is None:
            raise ValueError("这一版没有完整的标准段标记，Covey 新建的主目录只换得回「自己的约定」")
        return save(state_dir, home, file, base_sha=base_sha, own=own, op="restore", snapshot_name=name, now=now)
    return save(state_dir, home, file, base_sha=base_sha, text=text, op="restore", snapshot_name=name, now=now)


# -- home.json ---------------------------------------------------------------------------------------------------------------

def check_template(key: str, value, runs: bool) -> str:
    """``value`` as home.json's ``key`` (``runs_template`` when ``runs``); ValueError says what is wrong."""
    if not isinstance(value, str) or not value or len(value) > TEMPLATE_MAX or any(ch in value for ch in "\r\n\t\x00"):
        raise ValueError(f"{key} 要是一行不超过 {TEMPLATE_MAX} 字的路径模板")
    if not value.startswith("{home}/"):
        raise ValueError(f"{key} 要以 {{home}}/ 开头：产物只放在主目录下面")
    names = TEMPLATE_VAR.findall(value)
    unknown = [name for name in names if name not in homes.TEMPLATE_VARS]
    if unknown:
        raise ValueError(f"{key} 只能用这些变量：" + "、".join("{" + name + "}" for name in homes.TEMPLATE_VARS)
                         + f"（不认识 {{{unknown[0]}}}）")
    if "{" in TEMPLATE_VAR.sub("", value) or "}" in TEMPLATE_VAR.sub("", value):
        raise ValueError(f"{key} 的花括号不成对")
    if any(part in ("..", ".") for part in value.split("/")) or "//" in value:
        raise ValueError(f"{key} 里不能有 ..、. 或空的一层")
    if names.count("home") != 1:
        raise ValueError(f"{key} 只在开头用一次 {{home}}")
    head = value[:-len("/{run}")] if runs and value.endswith("/{run}") else value
    if runs and (not value.endswith("/{run}") or "{run}" in head):
        raise ValueError("runs_template 要以 /{run} 结尾：每次运行一个子目录")
    if not runs and "run" in names:
        raise ValueError("sessions_template 不能带 {run}")
    if not any(name in TOPIC_VARS for name in TEMPLATE_VAR.findall(head)):
        raise ValueError(f"{key} 要带 {{no}} 或 {{topic8}}：每个话题一个自己的目录")
    return value


def check_config(payload: dict, current: homes.HomeConfig) -> homes.HomeConfig:
    """``home_config``'s payload over ``current``: the keys given (``runs_template``, ``sessions_template``, ``cache_env``,
    ``run_scope``), each checked; ValueError for a bad one, an unknown key or none at all."""
    keys = ("runs_template", "sessions_template", "cache_env", "run_scope")
    given = {key: payload[key] for key in keys if key in payload}
    extra = set(payload) - {*keys, "what"}
    if extra:
        raise ValueError(f"home_config 不认识 {sorted(extra)[0]}")
    if not given:
        raise ValueError("没有要改的项")
    if "runs_template" in given:
        check_template("runs_template", given["runs_template"], True)
    if "sessions_template" in given:
        check_template("sessions_template", given["sessions_template"], False)
    if "cache_env" in given and not isinstance(given["cache_env"], bool):
        raise ValueError("cache_env 要是 true 或 false")
    if "run_scope" in given and given["run_scope"] not in homes.RUN_SCOPES:
        raise ValueError("run_scope 要是 topic_day 或 turn")
    return dataclasses.replace(current, **given)


# -- a repository's AGENTS.md ------------------------------------------------------------------------------------------------

def peek(directory, names=(AGENTS,)) -> dict:
    """The first PEEK_LINES lines of a local repository's guide (the first of ``names`` it has: its ``rules``), for the page's
    preview (``repo_rules_peek``): {file, sha, head, lines}. ValueError when it has none or it cannot be read."""
    for name in names:
        path = Path(directory) / name
        try:
            if not path.is_file():
                continue
            with open(path, "rb") as handle:
                data = handle.read(PEEK_BYTES + 1)
        except OSError as exc:
            raise ValueError(f"{name} 读不出来（{type(exc).__name__}）") from None
        text = data[:PEEK_BYTES].decode("utf-8", "replace")
        rows = text.splitlines(keepends=True)
        return {"file": name, "sha": digest(data[:PEEK_BYTES]), "head": "".join(rows[:PEEK_LINES]),
                "lines": len(rows), **({"cut": True} if len(data) > PEEK_BYTES else {})}
    raise ValueError("没有 " + " 或 ".join(names))
