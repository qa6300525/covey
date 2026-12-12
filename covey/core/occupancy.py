"""Who is changing what right now (活跃写仓与远端占用): the repositories and devices the running topics write, read from
disk and local git only; no model, no lock.

``snapshot`` reads the job records in RUNNING (core/jobs.py running_job_records) changed within WINDOW and, for each topic
among them (not the butler's, not one running on a device), what it writes: its workdir's repository, the ``mode`` write
entries of its ``topic.json`` ``repos``, and the write requests in its running task's ``runs/<任务键>/repos.json``: what
``covey repo use --write`` asked for in a turn that has not settled yet, a topic's first turn among them (only the settle
folds them into topic.json). It also reads that task's device audit (``runs/<任务键>/devices.jsonl``): the ``run`` and
``job start`` lines core/device_access.py marked ``change`` (a restart, an upgrade, a deletion) within DEVICE_WINDOW.

``changed`` says which files a worktree's branch changes that its upstream does not have yet: the files of its commits
the upstream has no copy of, what is not committed, untracked files, less those whose content the upstream already has.
land cherry-picks a branch onto main, so a landed commit has another id there, and its patch may differ too (a branch of
the same batch changed the lines around it): a commit counts as landed when the upstream has one with its author time
and subject, which a cherry-pick keeps. git runs with ``GIT_OPTIONAL_LOCKS=0`` (it never takes another topic's index
lock), each call within GIT_SECONDS; the answer is kept CACHE_SECONDS. A caller waits at most ``wait`` seconds: what git
has not answered by then is read from the cache (or not known), and a background thread fills the cache for the next
reader, so a slow disk never holds a turn's start; a git still running when its process exits is stopped then. ``unmerged`` finds a repository's topic branches committed to within
UNMERGED_WINDOW, checked out in a worktree, with such changes, whose topic is not running.

Its readers: ``summary`` is the line of the lead's state pack (app/project/project_lead.py) and of repos_list
(app/butler/butler_tools.py); app/launch/repo_peers.py words a topic's turn and the butler's topic_start; core/repomap.py
``covey repo use --write`` lists a worktree repository's other writers (soft: never refused) and refuses an in-place
directory another running topic writes (``in_place``, unless ``--force-concurrent``); core/device_access.py refuses a
change on a device another running topic changed (``device_changes``).
"""
from __future__ import annotations

import atexit
import concurrent.futures
import json
import logging
import os
import posixpath
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from covey.core import topic_repos
from covey.core.butler import is_butler_topic
from covey.core.jobs import job_key, running_job_records
from covey.core.process import kill_group
from covey.core.devices import device_path
from covey.core.run_dir import DEVICES, run_dir
from covey.core.state import epoch_seconds, read_object
from covey.core.topics import label_title, topic_file

LOGGER = logging.getLogger(__name__)

WINDOW = 30 * 60  # A RUNNING record not changed this long is not working now (as app/launch/repo_peers.py always took it).
SEEN = 50  # RUNNING records read per snapshot, newest first.
DEVICE_WINDOW = 30 * 60  # A running topic's change on a device this recent still holds the device.
CACHE_SECONDS = 30
GIT_SECONDS = 5
FILES_KEPT = 200  # Of a branch's changed files: what overlaps are found in. Beyond it the count goes on.
FILES_SHOWN = 5
COMMITS_READ = 300  # Commits read on each side of a fork; a branch further from its upstream is not judged.
DECLARED_SLACK = 30 * 60  # A topic named for a repository writes it in the turn that starts within this of being named.
UNMERGED_WINDOW = 24 * 3600
UNMERGED_SCAN = 40  # Topic branches looked at per repository, the most recently committed first.
UNMERGED_MAX = 6
UNMERGED_PICK = 6  # Recent branches whose changes are read: most of them landed already.
UNMERGED_CACHE = 300  # Their topics are not running: what git says of them is kept longer.
BRIDGE_WAIT = 1.5  # How long the Bridge's readers wait for git (a turn's start, the lead's pack, topic_start).
COMMAND_WAIT = 10.0  # How long ``covey repo use --write`` waits.
UPSTREAMS = ("origin/HEAD", "origin/main", "origin/master")
UNMERGED = "unmerged"  # Write.status of a branch whose topic is not running.
STATUS_RANK = {"running": 0, "cancel_requested": 1, "queued": 2}
SUMMARY_PLACES = 6
SUMMARY_TOPICS = 4
SUMMARY_CHARS = 400
WORKERS = 4
CACHE_KEPT = 512  # Entries the cache keeps before it drops those older than UNMERGED_CACHE.


def named(label, title) -> str:
    """T号《标题》 as a line names a topic, the title cut at 20 characters with an ellipsis."""
    title = " ".join(str(title or "").split())
    if not title:
        return label or "另一个话题"
    return f"{label}《{title[:20]}{'…' if len(title) > 20 else ''}》"


@dataclass(frozen=True)
class Write:
    """A topic writing a repository or directory. ``place`` names it whoever writes it: the main ``.git`` of a local
    repository (a worktree counting as its repository), the path of a plain directory, ``<别名>:<path>`` on a device."""
    topic: str
    label: str  # The T number as a line shows it; '' when the topic has none yet.
    title: str
    status: str  # The topic's job status (queued, running, cancel_requested), or UNMERGED.
    place: str
    name: str  # The repo map's name, '' when not known.
    path: str  # The repository as listed: its main checkout, the directory, or ``<别名>:/abs``.
    worktree: str = ""  # Where it writes: its worktree, the checkout itself, '' not known yet (named, no worktree made).
    base: str = ""  # "<remote branch>@<short oid>", for the upstream of ``changed``.
    base_oid: str = ""
    device: str = ""
    at: float = 0.0  # When its record (or branch) last changed.
    # Whether the turn under way writes it: a ``covey repo use --write`` of this turn, or a repository the topic was
    # named for when this turn is the one it was opened with. Not an earlier turn's write still in topic.json, nor the
    # repository its task merely runs in: only these are held against an in-place write (``in_place``).
    current: bool = False

    @property
    def in_place(self) -> bool:
        """Whether it writes the checkout or directory itself (no worktree of its own)."""
        return bool(self.device) or not self.worktree or os.path.normpath(self.worktree) == os.path.normpath(self.path)

    @property
    def named(self) -> str:
        return named(self.label, self.title)


@dataclass(frozen=True)
class DeviceChange:
    """A running topic's latest change on a device (core/device_access.py ``change``) within DEVICE_WINDOW."""
    topic: str
    label: str
    title: str
    alias: str
    what: str  # What makes it a change, in words ("systemctl restart（停、重启或关掉服务）").
    command: str
    at: float

    @property
    def named(self) -> str:
        return named(self.label or self.topic[:8], self.title)


@dataclass(frozen=True)
class Changed:
    """A branch's changes its upstream does not have: the first FILES_KEPT paths (relative to the checkout) and how many."""
    files: tuple
    total: int

    def shown(self, count=FILES_SHOWN) -> str:
        """``a、b、c 等 7 个文件`` ('' with none)."""
        if not self.total:
            return ""
        head = "、".join(self.files[:count])
        return head + (f" 等 {self.total} 个文件" if self.total > count else "")


@dataclass(frozen=True)
class Snapshot:
    writes: tuple  # Write, the newest record first.
    devices: tuple  # DeviceChange, the newest first.

    def of_place(self, place, mine="") -> list:
        """The writes of ``place`` by topics other than ``mine``, one per topic."""
        return [write for write in self.writes if write.place == place and write.topic != mine]


# ---------------------------------------------------------------- the running topics


def place_of(path, device="") -> str:
    """The ``place`` of a repository at ``path`` (``<别名>:/abs`` for a device's, or ``device`` given)."""
    alias, remote = device_path(path)
    if device or alias:
        if not alias:
            remote = str(path or "")
        return f"{device or alias}:{posixpath.normpath(remote) if remote else ''}"
    return topic_repos.repo_of(path) or os.path.normpath(str(path))


def _topic_writes(data, workdir, started) -> dict:
    """{place: fields} a topic.json (``data``) and its workdir say the topic writes; ``started`` its running turn's start."""
    found = {}
    git = topic_repos.repo_of(workdir) if workdir else ""
    if git:
        top, _ = topic_repos.checkout_of(workdir)
        main = os.path.dirname(git) if os.path.basename(git) == ".git" else git
        found[git] = {"name": "", "path": main, "worktree": top}  # No name: where it works, not a repository it named.
    for entry in topic_repos.of_topic(data):
        if entry.mode == "write":
            found[place_of(entry.path)] = {
                "name": entry.name, "path": entry.path, "worktree": entry.worktree, "base": entry.base,
                "base_oid": entry.base_oid,
                "current": entry.source == "declared" and abs(started - entry.first_at) <= DECLARED_SLACK}
    for item in data.get("repos") or () if isinstance(data.get("repos"), list) else ():
        # A device's entry (``<别名>:/abs``): core/topic_repos.py reads no such path, the record keeps it as written.
        if isinstance(item, dict) and item.get("mode") == "write" and device_path(item.get("path"))[0]:
            alias = device_path(item["path"])[0]
            first = item.get("first_at") if isinstance(item.get("first_at"), (int, float)) else 0.0
            found[place_of(item["path"])] = {"name": str(item.get("name") or ""), "path": item["path"], "device": alias,
                                             "current": item.get("source") == "declared"
                                             and abs(started - first) <= DECLARED_SLACK}
    return found


def _audit_changes(task: Path, since: float) -> list[dict]:
    """The ``change`` lines of a task's device audit at or after ``since``, refused ones left out."""
    try:
        text = (task / DEVICES).read_text(encoding="utf-8")
    except (OSError, ValueError):  # Not there, or a line cut mid-character by an append on a network disk.
        return []
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get("change") and row.get("device") and not row.get("refused")
                and isinstance(row.get("at"), (int, float)) and row["at"] >= since):
            rows.append(row)
    return rows


def snapshot(state_dir, now=None) -> Snapshot:
    """What the running topics write now (see the module's docstring)."""
    now = time.time() if now is None else now
    state = Path(state_dir)
    topics: dict[str, dict] = {}
    for record in running_job_records(state)[:SEEN]:
        topic = str(record.get("topic_id") or "")
        if not topic or record.get("device") or record.get("kind", "chat") != "chat":
            continue
        changed = epoch_seconds(str(record.get("updated_at") or ""))  # The store stamps it on every write.
        if changed is None or now - changed > WINDOW or is_butler_topic(topic, record.get("chat_id")):
            continue
        task = run_dir(state, str(record.get("key") or job_key(str(record.get("message_id") or ""), record.get("job_id") or "")))
        status = str(record.get("status") or "")
        seen = topics.get(topic)
        if seen is None:
            started = epoch_seconds(str(record.get("created_at") or "")) or changed
            seen = topics[topic] = {"status": status, "at": changed, "places": _topic_writes(
                read_object(topic_file(state, topic)), str(record.get("workdir") or ""), started), "devices": {}}
        elif STATUS_RANK.get(status, 9) < STATUS_RANK.get(seen["status"], 9):
            seen["status"] = status
        for item in topic_repos.requests(task):  # A turn not settled yet: newer than topic.json.
            if item.get("mode") != "write" or not str(item.get("path") or ""):
                continue
            alias = str(item.get("device") or "")
            seen["places"][place_of(item["path"], alias)] = {
                "name": str(item.get("name") or ""), "path": str(item["path"]), "worktree": str(item.get("worktree") or ""),
                "base": str(item.get("base") or ""), "base_oid": str(item.get("base_oid") or ""), "device": alias,
                "current": True}
        for row in _audit_changes(task, now - DEVICE_WINDOW):
            alias = str(row["device"])
            if row["at"] >= seen["devices"].get(alias, {}).get("at", 0):
                seen["devices"][alias] = row
    writes, changes = [], []
    for topic, seen in topics.items():
        label, title = label_title(state, topic)
        for place, fields in seen["places"].items():
            writes.append(Write(topic=topic, label=label, title=str(title or ""), status=seen["status"], place=place,
                                at=seen["at"], **fields))
        for alias, row in seen["devices"].items():
            changes.append(DeviceChange(topic=topic, label=label, title=str(title or ""), alias=alias,
                                        what=str(row["change"]), command=str(row.get("command") or ""),
                                        at=float(row["at"])))
    changes.sort(key=lambda change: -change.at)
    return Snapshot(writes=tuple(writes), devices=tuple(changes))


def in_place(state_dir, place, *, mine="", now=None) -> list:
    """The running topics (status running or cancel_requested: a queued one has not started) other than ``mine`` whose
    turn under way writes ``place`` in place (``Write.current``): what ``covey repo use --write`` of an in-place
    directory refuses. A refusal is a hard stop, so only this turn's word counts, never an earlier turn's record."""
    return [write for write in snapshot(state_dir, now=now).of_place(place, mine=mine)
            if write.current and write.in_place and write.status in ("running", "cancel_requested")]


def device_changes(state_dir, alias, *, mine="", now=None) -> list:
    """The latest change of each running topic other than ``mine`` on device ``alias`` within DEVICE_WINDOW."""
    return [change for change in snapshot(state_dir, now=now).devices if change.alias == alias and change.topic != mine]


def ago(at, now=None) -> str:
    """``3 分钟前`` (``刚才`` within a minute)."""
    minutes = int(max(0.0, (time.time() if now is None else now) - float(at)) // 60)
    return f"{minutes} 分钟前" if minutes else "刚才"


def summary_of(state_dir) -> str:
    """``summary`` of the snapshot now, '' when it cannot be read (logged): a line of a pack or a tool's answer, never
    its failure."""
    try:
        return summary(snapshot(state_dir))
    except Exception as exc:  # noqa: BLE001 - a hint beside the state pack and repos_list
        LOGGER.warning("occupancy: the summary not read: %r", exc)
        return ""


def summary(snap: Snapshot) -> str:
    """One line of what the running topics write and which devices they change, '' with none: what the lead's state pack
    and repos_list carry, so a new topic is not opened on work another is doing."""
    places: dict[str, list] = {}
    names = {}
    for write in snap.writes:
        names.setdefault(write.place, write.name or os.path.basename(write.path.rstrip("/")) or write.place)
        labels = places.setdefault(write.place, [])
        if write.label and write.label not in labels:
            labels.append(write.label)
    parts = []
    for place, labels in list(places.items())[:SUMMARY_PLACES]:
        if labels:
            parts.append(f"{names[place]} ← " + "、".join(labels[:SUMMARY_TOPICS])
                         + (f" 等 {len(labels)} 个" if len(labels) > SUMMARY_TOPICS else ""))
    if len(places) > SUMMARY_PLACES:
        parts.append(f"另有 {len(places) - SUMMARY_PLACES} 个仓库")
    for change in snap.devices:
        parts.append(f"设备 {change.alias} ← {change.label or '另一个话题'}（{change.what.split('（')[0]}，{ago(change.at)}）")
    if not parts:
        return ""
    text = "活跃写仓与远端占用（运行中的话题）：" + "；".join(parts)
    return text if len(text) <= SUMMARY_CHARS else text[:SUMMARY_CHARS - 1] + "…"


# ---------------------------------------------------------------- what a branch changes (git)


_live: set = set()  # Process groups of the git commands running now.


@atexit.register
def _stop_live() -> None:
    """At exit (``covey repo use`` done waiting) the git commands its daemon threads still run are stopped, not left
    to the init process."""
    for pid in list(_live):
        kill_group(pid)


def _git(args, cwd) -> tuple[int, str]:
    """(exit status, stdout) of one read-only git command in ``cwd``: no prompt, no pager, no optional lock (another
    topic's ``git status`` is never held up by ours); at GIT_SECONDS its process group is stopped and it answers 124."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat",
           "GIT_LITERAL_PATHSPECS": "1"}
    try:
        proc = subprocess.Popen(["git", *args], cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env, start_new_session=True)
    except OSError:
        return 255, ""
    _live.add(proc.pid)
    try:
        out, _ = proc.communicate(timeout=GIT_SECONDS)
    except subprocess.TimeoutExpired:
        kill_group(proc.pid)
        try:
            proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        return 124, ""
    finally:
        _live.discard(proc.pid)
    return proc.returncode, out.decode("utf-8", errors="replace")


def _names(out) -> list:
    return [name for name in out.split("\0") if name]


def _status_files(out) -> tuple[list, list]:
    """(tracked paths changed, untracked paths) of ``git status --porcelain -z``."""
    tracked, untracked = [], []
    items = out.split("\0")
    at = 0
    while at < len(items):
        item = items[at]
        at += 1
        if len(item) < 4:
            continue
        code, name = item[:2], item[3:]
        if code == "??":
            untracked.append(name)
            continue
        tracked.append(name)
        if "R" in code or "C" in code:
            at += 1  # The name it was renamed or copied from.
    return tracked, untracked


def upstream_of(worktree, base="") -> str:
    """The ref a worktree's branch is measured against: the remote branch its topic.json ``base`` names, else the first
    of UPSTREAMS the repository has; '' when none."""
    hint = str(base or "").split("@", 1)[0]
    for ref in dict.fromkeys(item for item in (hint, *UPSTREAMS) if item):
        code, _ = _git(["rev-parse", "--verify", "--quiet", ref + "^{commit}"], worktree)
        if code == 0:
            return ref
    return ""


def _commits(worktree, spec) -> list[tuple[str, str]] | None:
    """(commit, "<author time> <subject>") of each commit of ``spec`` (``a..b``), at most COMMITS_READ; None when git
    fails or there are more (too far apart to judge)."""
    code, out = _git(["log", f"--max-count={COMMITS_READ + 1}", "--format=%H%x00%at %s", spec], worktree)
    if code:
        return None
    rows = [tuple(line.split("\0", 1)) for line in out.splitlines() if "\0" in line]
    return rows if len(rows) <= COMMITS_READ else None


def _changed_now(worktree, base) -> Changed | None:
    upstream = upstream_of(worktree, base)
    if not upstream:
        return None
    ours, theirs = _commits(worktree, f"{upstream}..HEAD"), _commits(worktree, f"HEAD..{upstream}")
    if ours is None or theirs is None:
        return None
    landed = {key for _, key in theirs}
    ahead = [commit for commit, key in ours if key not in landed]
    committed = []
    if ahead:
        code, out = _git(["log", "--no-walk=unsorted", "--name-only", "--pretty=format:", "-z", *ahead], worktree)
        if code:
            return None
        committed = [name.strip("\n") for name in _names(out) if name.strip("\n")]
    code, out = _git(["status", "--porcelain=v1", "-z", "--untracked-files=normal"], worktree)
    if code:
        return None
    dirty, untracked = _status_files(out)
    tracked = list(dict.fromkeys([*committed, *dirty]))
    if tracked:
        code, out = _git(["diff", "--name-only", "-z", upstream], worktree)
        if code:
            return None
        differ = set(_names(out))  # Against the working tree: a file the upstream has the same way is no change of its own.
        tracked = [name for name in tracked if name in differ]
    files = list(dict.fromkeys([*tracked, *untracked]))
    return Changed(files=tuple(files[:FILES_KEPT]), total=len(files))


_cache: dict = {}  # key -> (when, value): what git said.
_running: dict = {}  # key -> Future of a refresh under way.
_lock = threading.Lock()
_slots = threading.BoundedSemaphore(WORKERS)


def _start(key, work) -> concurrent.futures.Future:
    """``work`` in a daemon thread (at most WORKERS at once), its value cached under ``key``: a command's process that
    is done waiting does not wait for it at exit (git stops by itself within GIT_SECONDS)."""
    future: concurrent.futures.Future = concurrent.futures.Future()

    def run():
        with _slots:
            try:
                value = work()
            except BaseException as exc:  # noqa: BLE001 - said here, whoever waits; its reader reads the cache
                LOGGER.warning("occupancy: git read %s failed: %r", key, exc)
                with _lock:
                    _running.pop(key, None)
                future.set_exception(exc)
                return
            with _lock:
                if len(_cache) > CACHE_KEPT:
                    for old in [name for name, (at, _) in _cache.items() if time.monotonic() - at > UNMERGED_CACHE]:
                        _cache.pop(old, None)
                _cache[key] = (time.monotonic(), value)
                _running.pop(key, None)
            future.set_result(value)

    threading.Thread(target=run, name="occupancy", daemon=True).start()
    return future


def _ask(jobs: dict, wait, ttl=CACHE_SECONDS) -> dict:
    """{key: value} of ``jobs`` ({key: callable}): a cached value younger than ``ttl`` at once, the rest run in the
    background for at most ``wait`` seconds; what has not answered by then is its older cached value, or None."""
    found, waiting = {}, {}
    now = time.monotonic()
    with _lock:
        for key, work in jobs.items():
            hit = _cache.get(key)
            if hit and now - hit[0] < ttl:
                found[key] = hit[1]
                continue
            future = _running.get(key)
            if future is None:
                future = _running[key] = _start(key, work)
            waiting[key] = future
    if waiting:
        concurrent.futures.wait(list(waiting.values()), timeout=max(0.0, wait))
    for key, future in waiting.items():
        if future.done() and future.exception() is None:
            found[key] = future.result()
            continue
        with _lock:
            hit = _cache.get(key)
        found[key] = hit[1] if hit else None
    return found


def changed(worktrees, wait=BRIDGE_WAIT, ttl=CACHE_SECONDS) -> dict:
    """{worktree: Changed or None (not known)} of ``worktrees`` ({worktree: base}: topic.json's ``base`` or '')."""
    jobs = {("files", tree): (lambda tree=tree, base=base: _changed_now(tree, base))
            for tree, base in worktrees.items() if tree and os.path.isabs(tree)}
    found = _ask(jobs, wait, ttl)
    return {tree: found.get(("files", tree)) for tree in worktrees}


def _branches_now(repo_path) -> list:
    """(branch, commit time) of the repository's topic branches, the most recently committed first (UNMERGED_SCAN).
    Not ``%(worktreepath)``: with hundreds of worktrees git reads every one of them for it (seconds on a network disk);
    a topic's worktree is where core/topic_repos.py topic_worktrees puts it."""
    code, out = _git(["for-each-ref", "--sort=-committerdate", f"--count={UNMERGED_SCAN}",
                      "--format=%(refname:short)%00%(committerdate:unix)", "refs/heads/topic/"], repo_path)
    if code:
        return []
    rows = []
    for line in out.splitlines():
        parts = line.split("\0")
        if len(parts) == 2 and parts[1].isdigit():
            rows.append((parts[0], float(parts[1])))
    return rows


def unmerged(place, name, repo_path, *, skip=(), now=None, wait=BRIDGE_WAIT, root=None) -> list:
    """(Write with status UNMERGED, its Changed) of each topic branch (``topic/T<号>-<id8>``, core/topic_repos.py
    branch_name) of the repository at ``repo_path`` committed to within UNMERGED_WINDOW, whose worktree
    (``<root>/T<号>-<id8>/<name>``) is there and whose topic's first eight characters are not in ``skip``, with changes
    the upstream does not have yet (``changed``); the newest first, at most UNMERGED_MAX. Only the UNMERGED_PICK most
    recently committed are asked (kept UNMERGED_CACHE: their topics are not running); one git did not answer in time
    for is left out."""
    now = time.time() if now is None else now
    if not repo_path or not os.path.isabs(str(repo_path)) or not name:
        return []
    deadline = time.monotonic() + wait
    key = ("branches", str(repo_path))
    rows = _ask({key: lambda: _branches_now(repo_path)}, wait, UNMERGED_CACHE).get(key) or []
    skip = {str(item)[:8] for item in skip if item}
    folder = topic_repos.topic_worktrees(0, "x", root).parent
    picked = []
    for branch, when in rows:
        stem = branch.split("/", 1)[-1]
        label, _, id8 = stem.partition("-")
        tree = folder / stem / name
        if now - when > UNMERGED_WINDOW or id8 in skip or not label.startswith("T") or not (tree / ".git").is_file():
            continue
        picked.append(Write(topic=id8, label=label, title="", status=UNMERGED, place=place, name=name,
                            path=str(repo_path), worktree=str(tree), at=when))
        if len(picked) >= UNMERGED_PICK:
            break
    files = changed({write.worktree: "" for write in picked}, wait=max(0.0, deadline - time.monotonic()),
                    ttl=UNMERGED_CACHE)
    return [(write, files[write.worktree]) for write in picked
            if files.get(write.worktree) is not None and files[write.worktree].total][:UNMERGED_MAX]


@dataclass(frozen=True)
class Neighbour:
    """Another topic's write of a repository this topic writes: a running one or an unmerged branch (``neighbours``)."""
    write: Write
    changed: Changed | None  # None: not known (git did not answer in time, or no worktree yet).
    overlap: tuple  # The files of ``changed`` this topic's own worktrees change too.


def repo_path_of(place) -> str:
    """The main checkout of a local repository's ``place`` (its ``.git``), '' for a directory's or a device's."""
    return os.path.dirname(place) if os.path.basename(place) == ".git" else ""


def neighbours(state_dir, places, *, mine="", own=None, now=None, wait=BRIDGE_WAIT) -> tuple[list, set]:
    """(Neighbour of each topic other than ``mine`` writing one of ``places`` ({place: (name, repository path)}) now,
    one a topic, the newest first, then of each of their unmerged topic branches (``unmerged``, topics not running);
    the files ``own`` ({worktree: base}: this topic's worktrees) change). git is waited for ``wait`` seconds in all."""
    deadline = time.monotonic() + wait
    snap = snapshot(state_dir, now=now)
    peers, seen = [], set()
    for write in snap.writes:
        if write.topic == mine or write.topic in seen or write.place not in places:
            continue
        seen.add(write.topic)
        peers.append(write)
    own = dict(own or {})
    trees = {**{write.worktree: write.base for write in peers if write.worktree}, **own}
    changed(trees, wait=0)  # Started first: the running topics' files matter more than the unmerged branches'.
    running = {write.topic for write in snap.writes} | {mine}
    behind = []
    for place, (name, path) in places.items():
        behind += unmerged(place, name, path, skip=running, now=now, wait=max(0.0, deadline - time.monotonic()))
    files = changed(trees, wait=max(0.0, deadline - time.monotonic()))
    own_files = {name for tree in own for name in (files[tree].files if files.get(tree) else ())}

    def neighbour(write, found):
        return Neighbour(write, found, tuple(name for name in (found.files if found else ()) if name in own_files))

    rows = [neighbour(write, files.get(write.worktree) if write.worktree else None) for write in peers]
    return rows + [neighbour(write, found) for write, found in behind], own_files
