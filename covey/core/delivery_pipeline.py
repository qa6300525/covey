"""交付进度 (docs/web.md 数据约定 v92, docs/deploy.md 交付进度文件): where the changes are between landing on main and being live
on this machine's Bridge and web page, and whether the Bridge and the page it serves are of one version.

Read only: local files and the local git checkout, never a network request, a lock or a write.

- ``<data home>/auto-release/``: an installer's automatic release after each batch lands. ``current.json`` the round under
  way (or the last one) step by step, with whether its tests ran whole or by the changes and what they left out;
  ``again.json`` the batches waiting for the next round (``queue``); ``paused.json`` while it is paused.
- ``<data home>/upgrade-stage.json``: the installer's upgrade under way or last ended, its web page step, the checkouts it
  deploys from (``repos``) and how long a release runs before it may go to stable (``soak_hours``).
- The web page's deploy script's own progress file next to the web config (``*-deploy.json``, a script of web/deploy/):
  ``progress`` while it publishes.
- ``<state>/web/peer.json`` (app/web/web_sync.py): what the page's server last said, the core commit its page was built
  from (``web_rev``) and whether tabs of an older build still ask it.
- The core checkout's ``covey-land/`` (scripts/land.py): the branches queued, the batch being tested, the last results.

``view`` is the ``pipeline`` of the ``settings`` item ``upgrade`` (app/panels/self_upgrade.py); ``card_stage`` the measured
stage of a turn's commits on its answer card (app/turns/answer_cards.py). A file that is missing is a stage without news.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from covey.core import env as cenv, paths, versions
from covey.core.procfs import process_alive
from covey.core.state import read_object
from covey.core.text import no_paths

AUTO = "auto-release"
CURRENT, AGAIN, PAUSED = "current.json", "again.json", "paused.json"
STAGE = "upgrade-stage.json"
# The web page's deploy script keeps its progress next to the web config, in a file this matches (web/deploy/): the newest
# one with a ``progress`` is the one read.
DEPLOY_PROGRESS = "*-deploy.json"
PEER = "peer.json"  # Under <state>/web (core/web_sync.py FOLDER), written by app/web/web_sync.py.
LAND = "covey-land"  # Under the core checkout's shared git directory (scripts/land.py STATE).
LAND_HOOK = "covey.land-hook"  # scripts/land.py HOOK: the command a clone runs after each batch lands.
HOOK_SECONDS = 3  # ``releases_on_land`` is asked as a turn is made: a local config read, never waited for long.
WEB_CONFIG_ENV = "COVEY_WEB_CONFIG"  # core/web_sync.py CONFIG_ENV: the deploy script's progress sits next to the config.
# What the web page is built from (the installer's WEB_INPUTS): two commits with these trees build one page.
WEB_INPUTS = ("web", "covey/assets/avatars")
# What of web/ the page's deploy script (the hosting platform's, under web/deploy/) never takes to the page, as it names them: OVERLAY_SKIP
# at the top of web/, OVERLAY_EXCLUDE ("dir/**" all under it, a pattern with a / at that depth, one without a file's name at
# any depth). A commit that changed only these leaves the page as it was (the script skips publishing it), so the page has
# what it changed. Kept equal to the script's (tests/test_delivery_pipeline.py).
OVERLAY_SKIP = ("deploy", "node_modules", "dist", "README.md", "licenses")
OVERLAY_EXCLUDE = ("server/selfhost/**", "client/src/selfhost/**", "client/selfhost/**", "*.selfhost.*", "scripts/*.test.mjs")
WEB_LEFT_OUT = tuple(
    [spec for name in OVERLAY_SKIP for spec in (f":(exclude,glob)web/{name}", f":(exclude,glob)web/{name}/**")]
    + [f":(exclude,glob)web/{pattern}" if "/" in pattern else f":(exclude,glob)web/**/{pattern}" for pattern in OVERLAY_EXCLUDE])
MAX_BYTES = 16 * 1024  # The view in the settings item, as JSON: lists are cut (with how many were left out) to fit.
LANDED_SHOWN, QUEUE_SHOWN, STEPS_SHOWN, SKIPPED_SHOWN = 30, 20, 16, 12
STALE_TAB_SECONDS = 600  # A tab of an older build heard of this recently still needs a refresh.
RUNNING_SECONDS = 1800  # A record that says running, not touched for this long and whose process is gone: interrupted.
GIT_SECONDS = 10  # A loaded machine on network storage: a plain rev-parse took over 5 s (2026-12-11, load ~200).
GIT_KEPT = 512
SHORT = 12
HEX = re.compile(r"[0-9a-f]{7,40}")

# The five ways the Bridge and its web page stand to each other (``align``), and their words.
ALIGNED, PUBLISHING, APPROVAL, WEB_BEHIND, STALE_TABS, UNKNOWN = (
    "aligned", "publishing", "approval", "web_behind", "stale_tabs", "unknown")
ALIGN_WORDS = {ALIGNED: "已对齐", PUBLISHING: "发布中", APPROVAL: "发布待审批", WEB_BEHIND: "网页滞后",
               STALE_TABS: "需刷新旧标签页", UNKNOWN: "还不知道网页是哪一版"}
# How the page stands, said after "本机 Bridge 已生效，" of a commit live on the Bridge only.
PAGE_WORDS = {PUBLISHING: "网页发布中", APPROVAL: "网页发布在等审批", WEB_BEHIND: "网页还是旧的", UNKNOWN: "网页是哪一版还不知道"}
# A stage's state, and the stages of a commit (``commit_stage``).
IDLE, WAITING, DOING, DONE, FAILED, SKIPPED = "idle", "waiting", "doing", "done", "failed", "skipped"
STEP_STATES = (WAITING, DOING, DONE, FAILED, SKIPPED)
LIVE, BRIDGE_LIVE, RELEASING, QUEUED_RELEASE, HELD, LANDED, LANDING, QUEUED_LAND = (
    "live", "bridge_live", "releasing", "queued_release", "held", "landed", "landing", "queued_land")
# A topic's commit a checkout here has that no land and no main line says anything of (``topic_stage``): committed on its
# branch, not landed yet.
UNLANDED = "unlanded"
LAND_FAILED = "合入没成"  # How a land result that did not merge begins its words (QUEUED_LAND).
MAINTAINER, MEMBER = "maintainer", "member"
# scripts/land.py name_of: a branch's name in covey-land/ (its queue entry's and its result's file). Kept equal to the
# script's (tests/test_delivery_state.py).
LAND_NAME = re.compile(r"[^A-Za-z0-9._-]+")


# -- reading the files (the boundary: each file's fields cleaned once, trusted after) ------------------------------------

def _num(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else 0.0


def _sha(value) -> str:
    text = str(value or "").strip().lower()
    return text if HEX.fullmatch(text) else ""


def _words(value, limit=200) -> str:
    return versions.clip(no_paths(value), limit)


def _alive(record) -> bool:
    """Whether the process a running record names is still there (a record without a pid: touched recently)."""
    pid = record.get("pid")
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        return process_alive(pid)
    return time.time() - _num(record.get("updated_at")) < RUNNING_SECONDS


def clean_steps(raw) -> list[dict]:
    """The ``steps`` of a progress record: {key, label, state, started_at, ended_at, detail}, at most STEPS_SHOWN (the
    last ones: the first ones are the oldest), a step of an unknown state left out."""
    steps = []
    for step in raw if isinstance(raw, list) else ():
        if not isinstance(step, dict) or step.get("state") not in STEP_STATES or not str(step.get("key") or "").strip():
            continue
        steps.append({"key": versions.clip(step["key"], 40), "label": _words(step.get("label") or step["key"], 40),
                      "state": step["state"], "started_at": _num(step.get("started_at")),
                      "ended_at": _num(step.get("ended_at")), "detail": _words(step.get("detail"), 200)})
    return steps[-STEPS_SHOWN:]


def clean_progress(raw) -> dict | None:
    """A progress record (``auto-release/current.json``, ``upgrade-stage.json``, deploy.py's ``progress``): {state, alive,
    step, steps, started_at, updated_at, ended_at}; None for anything else. A record that says running whose process is
    gone is ``interrupted``."""
    if not isinstance(raw, dict) or not isinstance(raw.get("state"), str) or not raw["state"]:
        return None
    state = raw["state"]
    alive = state == "running" and _alive(raw)
    if state == "running" and not alive:
        state = "interrupted"
    return {"state": state, "alive": alive, "step": versions.clip(raw.get("step") or "", 40), "steps": clean_steps(raw.get("steps")),
            "started_at": _num(raw.get("started_at")), "updated_at": _num(raw.get("updated_at")),
            "ended_at": _num(raw.get("ended_at"))}


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def clean_summary(raw) -> dict | None:
    """A queued batch (``again.json``'s ``queue``, ``current.json``'s ``batches``): {commit, batch, at}."""
    if not isinstance(raw, dict):
        return None
    commit = _sha(raw.get("commit"))
    batch = versions.clip(raw.get("batch") or "", 200)
    return {"commit": commit, "batch": batch, "at": versions.clip(raw.get("at") or "", 32)} if (commit or batch) else None


@dataclass(frozen=True)
class Auto:
    """The automatic release: the round (None: never ran here), the batches waiting, the pause."""
    current: dict | None
    queue: tuple
    paused: str


@dataclass(frozen=True)
class Sources:
    """What ``gather`` read, cleaned: every field of a known type."""
    now: float
    role: str
    live: Mapping  # {core, ext, release, since}
    repos: Mapping  # {core, ext}: checkouts to ask git ("" when none is known)
    auto: Auto
    stage: dict | None
    deploy: dict | None  # The web page's deploy script's progress
    peer: dict | None
    land: dict | None  # {queue: [...], driver: {...} | None, results: [...]}
    status: Mapping  # The last check of a newer version (<state>/upgrade/status.json): {latest, latest_version, live_version, channel}
    web: bool  # This Bridge has a web page (a web config, or its server said something)
    watched: tuple  # The files and folders read: a change to one of them (``stamps``) moves the view


def _auto(home: Path) -> Auto:
    folder = home / AUTO
    raw = read_object(folder / CURRENT)
    current = clean_progress(raw)
    if current is not None:
        scope, result = _dict(raw.get("scope")), _dict(raw.get("result"))
        skipped = [{"what": _words(row.get("what"), 60), "why": _words(row.get("why"), 120)}
                   for row in raw.get("skipped") or () if isinstance(row, dict) and row.get("what")]
        current.update(core=_sha(raw.get("core")), core_repo=str(raw.get("core_repo") or ""),
                       ext_repo=str(raw.get("ext_repo") or ""), skipped=skipped,
                       scope={"kind": versions.clip(scope.get("kind") or "", 20), "why": _words(scope.get("why"), 160)},
                       result={"step": _words(result.get("step"), 40), "reason": _words(result.get("reason"), 200)})
    again = read_object(folder / AGAIN)
    rows = again.get("queue") if isinstance(again.get("queue"), list) else ([again] if again else [])
    queue = tuple(row for row in (clean_summary(row) for row in rows) if row)
    paused = read_object(folder / PAUSED)
    return Auto(current=current, queue=queue[-QUEUE_SHOWN:], paused=_words(paused.get("reason") or ("已暂停" if paused else ""), 200))


def releases_on_land(state_dir, repo) -> bool:
    """Whether landing on ``repo``'s main releases this machine by itself: this machine runs the automatic release
    (``<data home>/auto-release/``), ``repo`` is a checkout it deploys from (STAGE's ``repos``, or the round's
    ``core_repo``/``ext_repo``), and its clone names a land hook (LAND_HOOK). A hook alone says nothing (it may run
    anything), nor does a checkout the release does not take. False when any of it cannot be read."""
    home = paths.data_home_for(Path(state_dir)) or paths.data_home()
    if not repo or not (home / AUTO).is_dir():
        return False
    staged, current = _dict(read_object(home / STAGE).get("repos")), read_object(home / AUTO / CURRENT)
    deployed = {os.path.realpath(where) for where in (staged.get("core"), staged.get("ext"), current.get("core_repo"),
                                                       current.get("ext_repo")) if isinstance(where, str) and where}
    if os.path.realpath(repo) not in deployed:
        return False
    done = versions.git_run(repo, "config", "--get", LAND_HOOK, timeout=HOOK_SECONDS)
    return done.returncode == 0 and bool(done.stdout.strip())


def _stage(home: Path) -> dict | None:
    raw = read_object(home / STAGE)
    found = clean_progress(raw)
    if found is None:
        return None
    web, repos, hours = _dict(raw.get("web")), _dict(raw.get("repos")), raw.get("soak_hours")
    found.update(to=versions.clip(raw.get("to") or "", 80), core=_sha(raw.get("core")), ext=_sha(raw.get("ext")),
                 repos={"core": str(repos.get("core") or ""), "ext": str(repos.get("ext") or "")},
                 soak_hours=float(hours) if isinstance(hours, (int, float)) and not isinstance(hours, bool) and hours > 0 else 0.0,
                 web={"kind": versions.clip(web.get("kind") or "", 20), "state": versions.clip(web.get("state") or "", 20),
                      "release": versions.clip(web.get("release") or "", 80), "why": _words(web.get("why"), 200)})
    return found


def _deploy(web_config: str) -> tuple[dict | None, Path | None]:
    """The ``progress`` of the web page's deploy script (DEPLOY_PROGRESS next to the web config) and its file; (None, None)
    without one."""
    if not web_config:
        return None, None
    found, path, files = {}, None, []
    for item in Path(web_config).parent.glob(DEPLOY_PROGRESS):
        try:
            files.append((item.stat().st_mtime, item))
        except OSError:  # Gone between the listing and the look.
            continue
    for _, each in sorted(files, reverse=True):
        found, path = read_object(each), each
        if isinstance(found.get("progress"), dict):
            break
    progress = found.get("progress") if isinstance(found.get("progress"), dict) else None
    cleaned = clean_progress(progress)
    if cleaned is None:
        return None, path
    url = str(progress.get("approval_url") or "")
    cleaned.update(web_rev=_sha(progress.get("web_rev")), page_rev=_sha(progress.get("page_rev")),
                   detail=_words(progress.get("detail"), 200),
                   approval_url=url if url.startswith("https://") and len(url) <= 500 else "")
    return cleaned, path


def _peer(state_dir: Path) -> dict | None:
    found = read_object(state_dir / "web" / PEER)
    if not found:
        return None
    tabs = found.get("stale_tabs")
    return {"web_rev": _sha(found.get("web_rev")), "contract": int(_num(found.get("contract"))),
            "stale_tabs": tabs if isinstance(tabs, int) and not isinstance(tabs, bool) and tabs > 0 else 0,
            "stale_heard_at": _num(found.get("stale_heard_at")), "heard_at": _num(found.get("heard_at"))}


def _land(repo: str) -> dict | None:
    """covey-land/ of the core checkout ``repo``: queued branches, the driver's batch, the newest results."""
    if not repo:
        return None
    common = _git(repo, "rev-parse", "--git-common-dir")
    if not common:
        return None
    folder = Path(common if os.path.isabs(common) else Path(repo) / common) / LAND
    if not folder.is_dir():
        return None
    # land.py writes the queue and the results by replacing a file in their folder (the folder's mtime moves) and driver.json
    # in place: unchanged, the last read stands (one stat of each instead of one of every result ever written).
    # A driver read as running is looked at again each time: one that died (land.py killed) leaves driver.json as it was.
    seen = stamps((folder / "queue", folder / "results", folder / "driver.json"))
    kept = _LAND_KEPT.get(str(folder))
    if kept is not None and kept[0] == seen and (kept[1]["driver"] is None or _alive(kept[2])):
        return kept[1]

    def rows(sub, newest=None):
        """The records of ``sub``, oldest first; only the ``newest`` ones read (results pile up, one per branch ever landed)."""
        found = []
        for path in (folder / sub).glob("*.json"):
            try:
                found.append((path.stat().st_mtime, path))
            except OSError:  # Gone between the listing and the look (land.py moved it on).
                continue
        found.sort()
        picked = found[-newest:] if newest else found
        return [row for row in (read_object(path) for _, path in picked) if row.get("name")]

    driver = read_object(folder / "driver.json")
    driver = driver if driver and _alive(driver) else None
    queue = [{"name": versions.clip(row["name"], 80), "commit": _sha(row.get("commit")), "at": versions.clip(row.get("at") or "", 32)}
             for row in rows("queue")]
    results = [{"name": versions.clip(row["name"], 80), "handed": _sha(row.get("handed_in")), "commit": _sha(row.get("commit")),
                "state": versions.clip(row.get("state") or "", 20), "at": versions.clip(row.get("at") or "", 32)}
               for row in rows("results", LANDED_SHOWN)]
    found = {"folder": folder, "queue": queue, "results": results,
             "driver": None if driver is None else {"phase": versions.clip(driver.get("phase") or "", 40),
                                                    "batch": [versions.clip(name, 80) for name in driver.get("batch") or ()
                                                              if isinstance(name, str)]}}
    _LAND_KEPT[str(folder)] = (seen, found, driver or {})
    return found


_LAND_KEPT: dict = {}  # covey-land folder -> (its stamps, what _land read, the running driver's record or {})


def _live(state_dir: Path) -> dict:
    """The release this Bridge runs: its core and extension commits (RELEASE_MANIFEST, else the checkout's HEAD) and since when."""
    root = paths.tool_root()
    manifest = versions.read_manifest(root)
    core = _sha(manifest["core"]) or (_git(root, "rev-parse", "HEAD") if (root / ".git").exists() else "")
    ext = _sha(manifest["extensions"][0][0]) if manifest["extensions"] else ""
    since = 0.0
    for path in (root / "RELEASE_MANIFEST", state_dir / "bridge.pid"):
        try:
            since = max(since, path.stat().st_mtime)
        except OSError:
            continue
    return {"core": core, "ext": ext, "release": root.name if root.parent.name == "releases" else "", "since": since}


def gather(state_dir, home=None, web_config=None, now=None) -> Sources:
    """Everything ``view`` and ``commit_stage`` look at, read once. ``home``: the data home (``paths.data_home``);
    ``web_config``: the web config's path (COVEY_WEB_CONFIG)."""
    state_dir = Path(state_dir)
    home = Path(home) if home else (paths.data_home_for(state_dir) or paths.data_home())
    web_config = str(web_config if web_config is not None else cenv.get(WEB_CONFIG_ENV, "") or "").strip()
    stage, auto = _stage(home), _auto(home)
    live = _live(state_dir)
    tool = paths.tool_root()
    staged = stage["repos"] if stage else {"core": "", "ext": ""}
    current = auto.current or {"core_repo": "", "ext_repo": ""}
    core_repo = next((where for where in (staged["core"], current["core_repo"], str(tool) if (tool / ".git").exists() else "")
                      if where and Path(where).is_dir()), "")
    ext_repo = next((where for where in (staged["ext"], current["ext_repo"]) if where and Path(where).is_dir()), "")
    status = read_object(state_dir / "upgrade" / "status.json")
    peer, land = _peer(state_dir), _land(core_repo)
    deploy = _deploy(web_config)[0]
    watched = [home / AUTO / CURRENT, home / AUTO / AGAIN, home / AUTO / PAUSED, home / STAGE, state_dir / "web" / PEER,
               state_dir / "upgrade" / "status.json",
               # A pattern: the deploy script's progress files as they are when looked at, the first one written included.
               *([Path(web_config).parent / DEPLOY_PROGRESS] if web_config else []),
               *((land["folder"] / "driver.json", land["folder"] / "queue", land["folder"] / "results") if land else ())]
    return Sources(now=float(now if now is not None else time.time()),
                   role=MAINTAINER if (home / AUTO).is_dir() else MEMBER, live=MappingProxyType(live),
                   repos=MappingProxyType({"core": core_repo, "ext": ext_repo}), auto=auto, stage=stage, deploy=deploy,
                   peer=peer, land=land,
                   status=MappingProxyType({"latest": versions.clip(status.get("latest") or "", 80),
                                            "latest_version": versions.clip(status.get("latest_version") or "", 48),
                                            "live_version": versions.clip(status.get("live_version") or "", 48),
                                            "channel": versions.clip(status.get("channel") or "", 24),
                                            # What an upgrade would change (app/panels/self_upgrade.py available).
                                            "bridge": status.get("bridge") is True,
                                            "web_behind": isinstance(status.get("web"), dict)
                                            and status["web"].get("current") is not True and status["web"].get("manual") is not True}),
                   web=bool(web_config) or peer is not None, watched=tuple(watched))


def stamps(watched) -> tuple:
    """(mtime, size) of each path of ``watched`` (a Sources' ``watched``), None for one that is not there, a pattern
    (``*`` in its name) the files it matches now: what app/panels/self_upgrade.py compares to build the view again only
    when one moved."""
    out = []
    for path in watched:
        if "*" in Path(path).name:
            out.append(stamps(sorted(Path(path).parent.glob(Path(path).name))))
            continue
        try:
            info = os.stat(path)
            out.append((info.st_mtime_ns, info.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


# -- git (local, bounded; the answers that cannot change kept) -----------------------------------------------------------

_GIT_CACHE: dict = {}
_GIT_LOCK = threading.Lock()


def _git(repo, *args) -> str:
    """``git -C repo args`` stdout stripped; '' when it failed, timed out or there is no git."""
    done = versions.git_run(repo, *args, timeout=GIT_SECONDS)
    return done.stdout.strip() if done.returncode == 0 else ""


def _kept(key, ask):
    """``ask()`` once per ``key`` while it answers (None is not kept: a commit fetched later may answer)."""
    with _GIT_LOCK:
        if key in _GIT_CACHE:
            return _GIT_CACHE[key]
    found = ask()
    if found is not None:
        with _GIT_LOCK:
            _GIT_CACHE[key] = found
            while len(_GIT_CACHE) > GIT_KEPT:
                _GIT_CACHE.pop(next(iter(_GIT_CACHE)))
    return found


def full(repo, rev) -> str:
    """The commit ``rev`` (a full or short id) names in ``repo``; '' when it has none."""
    rev = _sha(rev)
    if not (repo and rev):
        return ""
    return _kept((repo, "full", rev), lambda: _git(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}") or None) or ""


def ancestor(repo, older, newer) -> bool | None:
    """Whether commit ``older`` is ``newer`` or one of its ancestors; None when git cannot tell (a commit it lacks)."""
    if not (repo and older and newer):
        return None
    if older == newer:
        return True

    def ask():
        code = versions.git_run(repo, "merge-base", "--is-ancestor", older, newer, timeout=GIT_SECONDS).returncode
        return True if code == 0 else False if code == 1 else None
    return _kept((repo, "anc", older, newer), ask)


def web_trees(repo, commit) -> tuple | None:
    """The trees of WEB_INPUTS at ``commit`` (a path missing there: ''); None when git cannot tell."""
    if not (repo and commit):
        return None

    def ask():
        done = versions.git_run(repo, "rev-parse", *(f"{commit}:{path}" for path in WEB_INPUTS), timeout=GIT_SECONDS)
        lines = done.stdout.split()
        if len(lines) == len(WEB_INPUTS) and all(HEX.fullmatch(line) for line in lines):
            return tuple(lines)
        if not full(repo, commit):
            return None
        trees = []
        for path in WEB_INPUTS:  # One missing at that commit (rev-parse --verify says 1) is '', anything else not known.
            each = versions.git_run(repo, "rev-parse", "--verify", "--quiet", f"{commit}:{path}", timeout=GIT_SECONDS)
            if each.returncode not in (0, 1):
                return None
            trees.append(each.stdout.strip() if each.returncode == 0 else "")
        return tuple(trees)
    return _kept((repo, "trees", commit), ask)


# -- the view -------------------------------------------------------------------------------------------------------------

def page_matches(src: Sources) -> bool | None:
    """Whether the page the web server serves is of the Bridge's version: built from the live core, from a commit with
    the same WEB_INPUTS, or from a newer one (the page ahead is not behind). None when it cannot be told: no ``web_rev``
    heard (a page from before v92) and the installer's record says nothing, or git cannot tell."""
    repo, live = src.repos["core"], src.live["core"]
    page = src.peer["web_rev"] if src.peer else ""
    if page and live and repo:
        page_full = full(repo, page)
        if page_full:
            if page_full == live:
                return True
            mine, theirs = web_trees(repo, live), web_trees(repo, page_full)
            if mine is not None and theirs is not None and mine == theirs:
                return True
            # The deploy script kept the page up because what changed of web/ never reaches it (tests, the self-hosted
            # server): its progress names the commit it deployed for and the page it kept.
            deploy = src.deploy
            if deploy and deploy["state"] in ("done", "skipped") and deploy["page_rev"] and page_full.startswith(deploy["page_rev"]):
                meant = full(repo, deploy["web_rev"])
                if meant and (meant == live or (mine is not None and web_trees(repo, meant) == mine)):
                    return True
            ahead = ancestor(repo, live, page_full)
            if ahead is not None:
                return ahead
    stage = src.stage
    if stage and stage["web"]["state"] and (not src.live["release"] or stage["to"] == src.live["release"]):
        return {"done": True, "current": True, "failed": False}.get(stage["web"]["state"])
    return None


def publishing(src: Sources) -> str:
    """What is publishing the page now ('' when nothing): the installer's web step under way, or deploy.py's progress."""
    stage = src.stage
    if stage and stage["alive"] and stage["step"] == "web":
        return "安装器在更新网页"
    deploy = src.deploy
    if deploy and deploy["alive"] and deploy["state"] == "running":
        return deploy["detail"] or "网页发布中"
    return ""


def align(src: Sources) -> dict | None:
    """How the Bridge and its web page stand (ALIGN_WORDS): publishing, a release waiting for approval, the page behind,
    tabs of an older build still open, aligned; None without a web page. ``bridge`` and ``web`` are the commits compared."""
    if not src.web:
        return None
    page = src.peer["web_rev"] if src.peer else ""
    base = {"bridge": src.live["core"][:SHORT], "web": page[:SHORT]}
    doing = publishing(src)
    if doing:
        return {**base, "state": PUBLISHING, "label": ALIGN_WORDS[PUBLISHING], "detail": doing}
    matches = page_matches(src)
    deploy = src.deploy
    if deploy and deploy["state"] == "approval" and matches is not True:
        return {**base, "state": APPROVAL, "label": ALIGN_WORDS[APPROVAL],
                "detail": "网页发布在等审批，批了网页就是新版", **({"approval_url": deploy["approval_url"]} if deploy["approval_url"] else {})}
    if matches is False:
        why = src.stage["web"]["why"] if src.stage and src.stage["web"]["state"] == "failed" else ""
        return {**base, "state": WEB_BEHIND, "label": ALIGN_WORDS[WEB_BEHIND],
                "detail": why or "Bridge 已是新版，网页还是旧的"}
    if matches is None:
        return {**base, "state": UNKNOWN, "label": ALIGN_WORDS[UNKNOWN], "detail": "网页服务端还没报它是哪一版"}
    peer = src.peer
    if peer and peer["stale_tabs"] and src.now - peer["stale_heard_at"] < STALE_TAB_SECONDS:
        return {**base, "state": STALE_TABS, "label": ALIGN_WORDS[STALE_TABS], "stale_tabs": peer["stale_tabs"],
                "detail": f"还有没刷新的旧网页在用（{peer['stale_tabs']} 个旧版本），刷新或关掉重开"}
    return {**base, "state": ALIGNED, "label": ALIGN_WORDS[ALIGNED], "detail": "Bridge 和网页是同一版"}


def _step_words(progress) -> str:
    """The step a progress record is on, in its label ('' when none)."""
    doing = [step for step in progress["steps"] if step["state"] == DOING]
    return doing[-1]["label"] if doing else ""


def _land_stage(src: Sources) -> dict:
    land = src.land
    if land is None:
        return {"key": "land", "label": "合入排队", "state": IDLE, "detail": ""}
    driver, queue = land["driver"], land["queue"]
    if driver:
        waiting = f"，另有 {len(queue)} 份排队" if queue else ""
        return {"key": "land", "label": "合入排队", "state": DOING, "detail": f"整批测试中（{driver['phase'] or '准备'}）{waiting}",
                "batch": driver["batch"]}
    if queue:
        return {"key": "land", "label": "合入排队", "state": WAITING, "detail": f"{len(queue)} 份等着合入"}
    last = land["results"][-1] if land["results"] else None
    detail = f"最近一份 {last['name']}：{'已合入' if last['state'] == 'merged' else last['state']}" if last else ""
    return {"key": "land", "label": "合入排队", "state": DONE if last else IDLE, "detail": detail}


def _auto_stage(src: Sources) -> dict:
    auto = src.auto
    current = auto.current
    stage = {"key": "test", "label": "自动测试", "state": IDLE, "detail": ""}
    if current is None:
        return stage
    scope, skipped = current["scope"], current["skipped"]
    kind = {"affected": "按改动选测", "full": "全量"}.get(scope["kind"], "")
    extra = {**({"scope": kind, "scope_why": scope["why"]} if kind else {}),
             **({"skipped": skipped[:SKIPPED_SHOWN]} if skipped else {}),
             **({"skipped_more": len(skipped) - SKIPPED_SHOWN} if len(skipped) > SKIPPED_SHOWN else {}),
             "core": current["core"][:SHORT], "steps": [{k: step[k] for k in ("key", "label", "state", "detail")}
                                                       for step in current["steps"]]}
    if auto.paused:
        return {**stage, **extra, "state": FAILED, "detail": f"自动上线已暂停：{auto.paused}"}
    if current["state"] == "running":
        waiting = f"，后面还有 {len(auto.queue)} 批排队" if auto.queue else ""
        return {**stage, **extra, "state": DOING, "detail": (_step_words(current) or "在做") + waiting}
    if current["state"] in ("failed", "interrupted"):
        result = current["result"]
        why = result["reason"] or ("上一轮中途断了" if current["state"] == "interrupted" else "没写原因")
        return {**stage, **extra, "state": FAILED, "detail": f"停在「{result['step'] or current['step']}」：{why}"}
    if auto.queue:
        return {**stage, **extra, "state": WAITING, "detail": f"{len(auto.queue)} 批等下一轮"}
    return {**stage, **extra, "state": DONE, "detail": "上一轮通过"}


def _bridge_stage(src: Sources) -> dict:
    stage, live = src.stage, src.live
    row = {"key": "bridge", "label": "本机 Bridge", "state": DONE if live["core"] else IDLE,
           "detail": f"现网 {live['release'] or live['core'][:8]}" if live["core"] else "", "release": live["release"]}
    if stage is None:
        return row
    if stage["alive"] and stage["step"] != "web":
        return {**row, "state": DOING, "detail": f"升级到 {stage['to'] or '新版'}：{_step_words(stage) or '在做'}"}
    if stage["state"] in ("failed", "interrupted") and stage["to"] != live["release"]:
        failed = [step for step in stage["steps"] if step["state"] == FAILED]
        why = failed[-1]["detail"] if failed else "升级没做完"
        return {**row, "state": FAILED, "detail": f"升级到 {stage['to'] or '新版'} 没成：{why}"}
    return row


def _web_stage(align_row: dict | None, src: Sources) -> dict:
    row = {"key": "web", "label": "网页发布", "state": IDLE, "detail": ""}
    if align_row is None:
        return {**row, "state": SKIPPED, "detail": "没有网页工作台"}
    state = {ALIGNED: DONE, STALE_TABS: DONE, PUBLISHING: DOING, APPROVAL: WAITING, WEB_BEHIND: FAILED}.get(align_row["state"], IDLE)
    detail = align_row["detail"]
    stage = src.stage
    if align_row["state"] in (ALIGNED, STALE_TABS) and stage and stage["web"]["state"] == "current":
        detail = "网页没改，沿用上次发布的"
    return {**row, "state": state, "detail": detail}


def _soak_stage(src: Sources) -> dict | None:
    """How long the live release has run of the ``soak_hours`` it runs before going to stable (the installer's)."""
    hours = src.stage["soak_hours"] if src.stage else 0.0
    since = src.live["since"]
    if not (hours and since):
        return None
    ends = since + hours * 3600
    return {"key": "soak", "label": "stable 观察", "state": DONE if src.now >= ends else DOING,
            "since": int(since), "ends_at": int(ends), "hours": hours,
            "detail": f"现网已满 {hours:g} 小时，可以切 stable" if src.now >= ends else f"现网要连续跑满 {hours:g} 小时"}


def _ready_stage(src: Sources) -> dict:
    status = src.status
    if status["latest"] and (status["bridge"] or status["web_behind"]):
        return {"key": "ready", "label": "版本就绪", "state": WAITING,
                "detail": f"有新版本 {status['latest_version'] or status['latest']}"}
    return {"key": "ready", "label": "版本就绪", "state": DONE if status["latest"] else IDLE,
            "detail": "已是最新" if status["latest"] else ""}


@dataclass(frozen=True)
class Line:
    """The core's main line back from its newest local commit: each commit's place (0 the newest) and those that changed
    the web page (WEB_INPUTS but what its deploy never takes there, WEB_LEFT_OUT). Two git calls, kept by the commit it starts at (a commit's history never changes): the stage
    of every landed commit is then a lookup, a commit off the indexed line one bounded git call."""
    repo: str
    place: Mapping
    web: frozenset

    def contains(self, older, newer) -> bool | None:
        """Whether ``newer`` has ``older`` in its history (is it, or descends from it)."""
        if older in self.place and newer in self.place:
            return self.place[older] >= self.place[newer]
        return ancestor(self.repo, older, newer)

    def web_live(self, commit, page) -> bool | None:
        """Whether the page built from ``page`` carries what ``commit`` changed of the web page: it has ``commit``, or no
        commit between them changed WEB_INPUTS. None when one of them is off the indexed line and git cannot tell."""
        if not page:
            return None
        has = self.contains(commit, page)
        if has or commit not in self.place or page not in self.place:
            return has
        newest, oldest = self.place[commit], self.place[page]
        return not any(newest <= self.place[sha] < oldest for sha in self.web)


LINE_DEPTH = 400  # Commits of the main line indexed: a land result older than this many commits is asked of git alone.


def main_line(repo, live) -> Line | None:
    """The main line of the core checkout ``repo`` from its origin/main (the live core when it has none); None without."""
    tip = _git(repo, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main^{commit}") or live
    if not (repo and tip):
        return None

    def ask():
        shas = _git(repo, "rev-list", "--first-parent", f"--max-count={LINE_DEPTH}", tip).split()
        if not shas:
            return None
        bound = f"{shas[-1]}..{tip}" if len(shas) > 1 else tip
        done = versions.git_run(repo, "log", "--first-parent", "--format=%H", bound, "--", *WEB_INPUTS, *WEB_LEFT_OUT,
                                timeout=GIT_SECONDS)
        if done.returncode:  # Not kept: an index without the page's changes would call every commit live on the page.
            return None
        web = done.stdout.split()
        return Line(repo=str(repo), place=MappingProxyType({sha: n for n, sha in enumerate(shas)}), web=frozenset(web))
    return _kept((str(repo), "line", tip), ask)


@dataclass(frozen=True)
class Context:
    """What every commit's stage is measured against, worked out once for a view or a card."""
    line: Line | None
    align: dict | None
    page: str  # The full commit the page was built from ('' when not known).


def context(src: Sources) -> Context:
    repo = src.repos["core"]
    page = full(repo, src.peer["web_rev"]) if src.peer and src.peer["web_rev"] else ""
    return Context(line=main_line(repo, src.live["core"]) if repo else None, align=align(src), page=page)


def landed_stage(src: Sources, ctx: Context, landed: str) -> dict | None:
    """The stage of ``landed``, a commit of the core's main line: live (and the page too), being released, waiting; None
    when git cannot tell whether the live release has it (a slow disk): no stage rather than a wrong one that flips back."""
    repo, live, line = src.repos["core"], src.live["core"], ctx.line

    def contains(older, newer):
        return line.contains(older, newer) if line else ancestor(repo, older, newer)
    is_live = contains(landed, live) if live else False
    if is_live is None:
        return None
    if is_live:
        if not src.web:
            return {"stage": LIVE, "words": "本机已生效"}
        web_live = line.web_live(landed, ctx.page) if line else None
        if web_live is None:
            web_live = ctx.align is not None and ctx.align["state"] in (ALIGNED, STALE_TABS)
        if web_live:
            return {"stage": LIVE, "words": "本机与网页已生效"}
        state = PAGE_WORDS.get(ctx.align["state"], "网页还没更新") if ctx.align else "网页还没更新"
        return {"stage": BRIDGE_LIVE, "words": f"本机 Bridge 已生效，{state}"}
    if src.role == MEMBER:
        return {"stage": LANDED, "words": "已合入主干，等这台机器升级"}
    auto = src.auto
    current = auto.current
    if current and current["state"] == "running" and current["core"] and contains(landed, current["core"]):
        return {"stage": RELEASING, "words": f"自动上线中：{_step_words(current) or '在做'}"}
    if auto.paused:
        return {"stage": HELD, "words": "已合入，自动上线已暂停"}
    if auto.queue or (current and current["state"] == "running"):
        return {"stage": QUEUED_RELEASE, "words": "已合入，排队等自动上线"}
    if current and current["state"] in ("failed", "interrupted") and current["core"] and contains(landed, current["core"]):
        return {"stage": HELD, "words": f"已合入，自动上线停在「{current['result']['step'] or current['step']}」"}
    return {"stage": LANDED, "words": "已合入主干，还没上线"}


def commit_stage(src: Sources, ctx: Context, commit) -> dict | None:
    """Where ``commit`` (a full or short id of the core or the extension) is: {stage, words}. A topic's own commit is
    followed through the land queue and results (land.py lands a copy of it); None when neither checkout has it or
    nothing says where it went."""
    core_repo, ext_repo = src.repos["core"], src.repos["ext"]
    sha = full(core_repo, commit)
    if not sha:
        ext = full(ext_repo, commit)
        if not ext:
            return None
        if src.live["ext"] and ancestor(ext_repo, ext, src.live["ext"]):
            return {"stage": LIVE, "words": "扩展改动本机已生效"}
        master = _git(ext_repo, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/master^{commit}")
        return {"stage": LANDED, "words": "扩展已合入，等下次升级"} if master and ancestor(ext_repo, ext, master) else None
    line = ctx.line
    if line is not None and sha in line.place:
        return landed_stage(src, ctx, sha)
    land = src.land
    if land is not None:
        for row in land["queue"]:
            if row["commit"] == sha:
                driving = land["driver"] is not None and row["name"] in land["driver"]["batch"]
                return {"stage": LANDING if driving else QUEUED_LAND, "words": "合入整批测试中" if driving else "排队等合入"}
        for row in reversed(land["results"]):
            if row["handed"] == sha:
                if row["state"] != "merged":
                    return {"stage": QUEUED_LAND, "words": f"{LAND_FAILED}（{row['state']}）"}
                return landed_stage(src, ctx, row["commit"]) if row["commit"] else None
    tip = next(iter(line.place)) if line is not None else ""
    return landed_stage(src, ctx, sha) if tip and ancestor(core_repo, sha, tip) else None


def land_name(branch) -> str:
    """The name scripts/land.py gives ``branch`` in covey-land/ (its ``name_of``); '' for no branch."""
    return LAND_NAME.sub("-", str(branch)).strip("-.") if branch else ""


RESULTS_KEPT = 512
_RESULT_KEPT: dict = {}  # covey-land/results/<name>.json -> (its stamp, what ``_land_result`` read)


def _land_result(folder: Path, name: str) -> dict | None:
    """covey-land/results/<name>.json as ``_land`` reads a result ({handed, commit, state}), read again only when its stamp
    moved; None when there is none. One branch's file, however old: ``_land`` reads only the newest LANDED_SHOWN of them."""
    path = folder / "results" / f"{name}.json"
    seen = stamps((path,))
    kept = _RESULT_KEPT.get(str(path))
    if kept is not None and kept[0] == seen:
        return kept[1]
    row = read_object(path) if seen[0] is not None else {}
    found = ({"handed": _sha(row.get("handed_in")), "commit": _sha(row.get("commit")),
              "state": versions.clip(row.get("state") or "", 20)} if row.get("name") else None)
    _RESULT_KEPT[str(path)] = (seen, found)
    while len(_RESULT_KEPT) > RESULTS_KEPT:
        _RESULT_KEPT.pop(next(iter(_RESULT_KEPT)))
    return found


def topic_stage(src: Sources, ctx: Context, commit, name="") -> dict | None:
    """Where a topic's ``commit`` is ({stage, words}), as ``commit_stage`` tells it and beyond: a commit of the topic's
    branch (``name``: ``land_name`` of it, core/topic_repos.py branch_name) followed through that branch's own land record
    when it is not the one land.py was handed or its result is older than the newest few, so work landed days ago as a
    copy still reads as landed, and live once the live release has the copy. UNLANDED for a commit a checkout here has
    that nothing says landed; None when neither checkout has it or git cannot tell now."""
    core_repo, line, land = src.repos["core"], ctx.line, src.land
    sha = full(core_repo, commit)
    if sha and name and land is not None and not (line is not None and sha in line.place):
        # The result before the queue: a branch handed in again has its old result taken away (land.py submit).
        result = _land_result(land["folder"], name)
        if result and result["handed"] and ancestor(core_repo, sha, result["handed"]):
            if result["state"] != "merged":
                return {"stage": QUEUED_LAND, "words": f"{LAND_FAILED}（{result['state']}）"}
            return landed_stage(src, ctx, result["commit"]) if result["commit"] else None
        for row in land["queue"]:
            if row["name"] == name and row["commit"] and ancestor(core_repo, sha, row["commit"]):
                driving = land["driver"] is not None and name in land["driver"]["batch"]
                return {"stage": LANDING if driving else QUEUED_LAND, "words": "合入整批测试中" if driving else "排队等合入"}
    found = commit_stage(src, ctx, commit)
    if found is not None:
        return found
    unlanded = {"stage": UNLANDED, "words": "已提交，还没合入主干"}
    if not sha:
        return unlanded if full(src.repos["ext"], commit) else None
    # Not on the main line as far as git says (a definite no: a slow disk is no answer, not a branch).
    tip = next(iter(line.place)) if line is not None else ""
    return unlanded if tip and ancestor(core_repo, sha, tip) is False else None


def _landed_rows(src: Sources, ctx: Context) -> list[dict]:
    """The newest land results with the stage of what each landed (the page's topic capsules match them by commit)."""
    rows = []
    for row in src.land["results"] if src.land else ():
        found = landed_stage(src, ctx, row["commit"]) if row["state"] == "merged" and row["commit"] else None
        rows.append({"name": row["name"], "handed": row["handed"][:SHORT], "commit": row["commit"][:SHORT], "state": row["state"],
                     **(found or {})})
    return rows


def fit(found: dict, limit=MAX_BYTES) -> dict | None:
    """``found`` within ``limit`` bytes of JSON: the lists it may lose rows of (``landed``, ``queue``) cut from their oldest
    end, how many were left out in ``<name>_more``; None when even without them it is too big."""
    def size(value):
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    out = dict(found)
    for name in ("landed", "queue"):
        rows = list(out.get(name) or ())
        cut = 0
        while rows and size(out) > limit:
            rows.pop(0)
            cut += 1
            out[name] = rows
            out[f"{name}_more"] = cut
    return out if size(out) <= limit else None


def view(src: Sources) -> dict | None:
    """The ``pipeline`` of the settings item ``upgrade`` (docs/web.md 数据约定 v92): the stages from landing to live (a
    maintainer's: land, test, bridge, web, soak; a member's: ready, bridge, web), ``align`` and, on a maintainer's machine,
    the batches waiting (``queue``) and the newest landed branches with their stage (``landed``). Stable for unchanged
    files (no clock in it but ``soak``'s fixed ends): the item is pushed again only when something moved."""
    ctx = context(src)
    align_row = ctx.align
    if src.role == MAINTAINER:
        stages = [_land_stage(src), _auto_stage(src), _bridge_stage(src), _web_stage(align_row, src)]
    else:
        stages = [_ready_stage(src), _bridge_stage(src), _web_stage(align_row, src)]
    soak = _soak_stage(src) if src.role == MAINTAINER else None
    if soak:
        stages.append(soak)
    out = {"v": 1, "role": src.role, "live": {"core": src.live["core"][:SHORT], "ext": src.live["ext"][:SHORT],
                                               "release": src.live["release"]},
           "stages": stages, "align": align_row}
    if src.role == MAINTAINER:
        out["queue"] = [dict(row, commit=row["commit"][:SHORT]) for row in src.auto.queue]
        out["landed"] = _landed_rows(src, ctx)
    return fit(out)


CARD_SECONDS = 3.0  # What the answer card waits for card_stage; a slower look goes on alone and warms the caches.


def card_stage(state_dir, commits, home=None) -> str:
    """The measured stage of ``commits`` (a turn's delivery) for its answer card: "本机与网页已生效", "排队等合入"…, one
    line; the commits that differ each with its short id. '' when none can be told (no checkout here has them) or the
    look takes over CARD_SECONDS: the card does not wait on a slow disk."""
    commits = [c for c in dict.fromkeys(_sha(c) for c in commits) if c][:3]
    if not commits:
        return ""
    found = []
    look = threading.Thread(target=lambda: found.append(_card_words(state_dir, commits, home)), name="card-stage", daemon=True)
    look.start()
    look.join(CARD_SECONDS)
    return found[0] if found else ""


def _card_words(state_dir, commits, home) -> str:
    src = gather(state_dir, home=home)
    if not (src.repos["core"] or src.repos["ext"]):
        return ""
    ctx = context(src)
    found = [(c, commit_stage(src, ctx, c)) for c in commits]
    found = [(c, row["words"]) for c, row in found if row]
    if not found:
        return ""
    words = {w for _, w in found}
    if len(words) == 1:
        return found[0][1]
    return "；".join(f"{c[:7]} {w}" for c, w in found)
