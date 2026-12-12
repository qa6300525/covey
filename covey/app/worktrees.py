"""Topic worktrees under core/workspaces.py ``worktree_root()``: which there are, which may go, and removing one.

One rule for both places that offer them for cleaning: the 网页「常用路径」 (app/web/web_settings.py, data contract v43 ``repos``'s
``worktrees`` and ``worktrees_prune``) and the evening digest's 话题 worktree (app/panels/digest.py ``worktrees_view``, 清掉).

- What there are (``scan_worktrees``): two levels of the root at most, the layout ``T<号>-<id8>/<仓库>/`` and the old
  ``<仓库>-<时间>-<id8>``; a directory is a worktree when it is no link and its ``.git`` is a file (``is_worktree``). No git, no
  deeper, at most WORKTREE_SCAN, WORKTREE_SECONDS (``worktrees_page``).
- Which may go (``topic_ended``): the worktree's topic, by the id8 in its path, has every job ended and the last more than
  PRUNABLE_AFTER ago; one that cannot be told is not offered. ``still_prunable`` reads that again for a path offered before.
- Removing one (``worktree_target``, ``remove_worktree``): only a worktree directory under the root, no link; ``git worktree
  remove`` without --force from its main repository (one with changes, untracked files or a lock stays), its branch untouched.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
from pathlib import Path

from covey.core.jobs import topic_job_records
from covey.core.state import epoch_seconds, read_object
from covey.core.statuses import ENDED
from covey.core.workspaces import worktree_root

PRUNE_MAX = 50  # The most worktrees offered for cleaning (core/web_sync.py's check of worktrees_prune's payload is the same).
WORKTREE_SCAN = 200  # The most worktree directories counted (two levels of worktree_root(), no deeper).
WORKTREE_SECONDS = 4.0  # The scan's time: what it found by then is what the page gets.
PRUNABLE_AFTER = 86400  # A worktree is offered for cleaning once its topic ended this long ago.
GIT_SECONDS = 20  # ``git worktree remove``'s time.
NEW_LAYOUT, TOPIC_DIR = re.compile(r"T(\d+)-([0-9a-f]{8})"), re.compile(r"(?:.*-)?([0-9a-f]{8})")


def worktree_branch(path) -> str:
    """The branch a worktree has checked out, from its ``.git`` file and the HEAD that names: two small reads, no git."""
    try:
        text = (path / ".git").read_text(encoding="utf-8")[:500]
        if not text.startswith("gitdir:"):
            return ""
        head = (Path(text[len("gitdir:"):].strip()) / "HEAD").read_text(encoding="utf-8")[:300]
    except (OSError, ValueError):
        return ""
    return head[len("ref: refs/heads/"):].strip() if head.startswith("ref: refs/heads/") else ""


def is_worktree(path) -> bool:
    """Whether ``path`` is a git worktree's directory: a real directory (no link) whose ``.git`` is a file."""
    try:
        return path.is_dir() and not path.is_symlink() and (path / ".git").is_file() and not (path / ".git").is_symlink()
    except OSError:
        return False


def scan_worktrees(root, found) -> None:
    """The worktrees under ``root``, two levels at most (the new layout ``T<号>-<id8>/<仓库>/``, the old ``<仓库>-<时间>-<id8>``), appended
    to ``found`` as {rel (the path under root), repo, topic8, number}: no deeper, no git, at most WORKTREE_SCAN."""
    try:
        top = sorted(os.scandir(root), key=lambda entry: entry.name)
    except OSError:
        return
    for first in top:
        if len(found) >= WORKTREE_SCAN:
            return
        path = Path(first.path)
        if first.name.startswith(".") or not is_dir_here(first):
            continue
        if is_worktree(path):
            found.append({"rel": first.name, "repo": first.name, "topic8": (TOPIC_DIR.fullmatch(first.name) or [None, ""])[1],
                          "number": None, "path": path})
            continue
        match = NEW_LAYOUT.fullmatch(first.name)
        if not match:
            continue
        try:
            second = sorted(os.scandir(path), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in second:
            if len(found) >= WORKTREE_SCAN:
                return
            if is_dir_here(entry) and is_worktree(Path(entry.path)):
                found.append({"rel": f"{first.name}/{entry.name}", "repo": entry.name, "topic8": match[2],
                              "number": int(match[1]), "path": Path(entry.path)})


def is_dir_here(entry) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def topic_ended(state_dir, topics, id8, now):
    """(topic id, its number or None, when it ended) of the topic whose id starts with ``id8`` (``topics``: the topic directories' names)
    when every job of it is over and the last was more than PRUNABLE_AFTER ago; (None, None, None) when that cannot be told: no or several
    topics by that name, no job, one still not ended."""
    ids = [name for name in topics if name.startswith(id8)] if id8 else []
    if len(ids) != 1:
        return None, None, None
    try:
        records = topic_job_records(Path(state_dir), ids[0])
    except Exception:  # noqa: BLE001 - not told
        return None, None, None
    if not records or any(str(record.get("status") or "") not in ENDED for record in records):
        return None, None, None
    stamps = [epoch_seconds(record.get("updated_at") or record.get("created_at")) for record in records]
    if any(stamp is None for stamp in stamps) or now - max(stamps) <= PRUNABLE_AFTER:
        return None, None, None
    number = read_object(Path(state_dir) / "topics" / ids[0] / "topic.json").get("topic_number")
    return ids[0], number if type(number) is int else None, max(stamps)


def worktrees_page(state_dir, now) -> dict:
    """``worktrees`` of the repos page: {total, prunable: [{repo, branch, tail, topic_number?, ended_at?}]}: the worktrees under
    core/workspaces.py ``worktree_root()`` (``scan_worktrees``, WORKTREE_SECONDS at most), those whose topic ended over a day ago
    offered for cleaning (``topic_ended``; one that cannot be told is not), PRUNE_MAX at most. ``tail`` is the path under that root,
    which app/web/web_settings.py ``prune_worktrees`` takes as it is."""
    found = []
    worker = threading.Thread(target=scan_worktrees, args=(worktree_root(), found), name="worktree-scan", daemon=True)
    worker.start()
    worker.join(WORKTREE_SECONDS)
    found = list(found)
    topics = []
    if found:
        try:
            topics = os.listdir(Path(state_dir) / "topics")
        except OSError:
            topics = []
    prunable = []
    for each in found:
        topic, number, ended = topic_ended(state_dir, topics, each["topic8"], now)
        if ended is None:
            continue
        prunable.append({"repo": each["repo"], "branch": worktree_branch(each["path"]), "tail": each["rel"],
                         **({"topic_number": each["number"] or number} if each["number"] or number else {}), "ended_at": ended})
        if len(prunable) >= PRUNE_MAX:
            break
    return {"total": len(found), "prunable": prunable}


def still_prunable(state_dir, tail, now) -> bool:
    """Whether the worktree at ``tail`` (a path under the worktree root, as ``worktrees_page`` listed it) may still go: it is a
    worktree there and its topic ended over a day ago (``topic_ended``), read again at the click."""
    try:
        worktree_target(worktree_root(), tail)
    except ValueError:
        return False
    parts = str(tail).split("/")
    if len(parts) == 2:  # The layout T<号>-<id8>/<仓库>/ (``scan_worktrees``), else the old <仓库>-<时间>-<id8>.
        match = NEW_LAYOUT.fullmatch(parts[0])
        id8 = match[2] if match else ""
    else:
        match = TOPIC_DIR.fullmatch(parts[0])
        id8 = match[1] if match else ""
    if not id8:
        return False
    try:
        topics = os.listdir(Path(state_dir) / "topics")
    except OSError:
        return False
    return topic_ended(state_dir, topics, id8, now)[2] is not None


def worktree_target(root, text):
    """The worktree directory ``text`` names under ``root`` (an absolute path, or the path under it that the page's ``tail`` is), as a
    Path; ValueError says why it is not one to remove: outside the root, deeper or shallower than a worktree is, a link, not a
    directory whose ``.git`` is a file."""
    real = Path(os.path.realpath(root))
    path = Path(text)
    if ".." in path.parts or not str(text).strip():
        raise ValueError("路径不在 worktree 目录下")
    if path.is_absolute():
        base = next((r for r in (root, real) if path == r or r in path.parents), None)
        if base is None:
            raise ValueError("路径不在 worktree 目录下")
        path = path.relative_to(base)
    if not 1 <= len(path.parts) <= 2:
        raise ValueError("路径不在 worktree 目录下")
    target = real / path
    if any((real / Path(*path.parts[:n])).is_symlink() for n in range(1, len(path.parts) + 1)):
        raise ValueError("路径是个链接，不删")
    if not is_worktree(target):
        raise ValueError("不是 git worktree（.git 不是文件），不删")
    return target


def remove_worktree(target) -> str:
    """``git worktree remove`` (no --force) of the worktree ``target``, run from its main repository, GIT_SECONDS at most; '' when it is
    gone, else why it was not removed (a worktree with changes, a locked one, a main repository that is not there)."""
    try:
        gitdir = Path((target / ".git").read_text(encoding="utf-8")[:500].partition("gitdir:")[2].strip())
    except (OSError, ValueError):
        return "读不出它的主仓库"
    if gitdir.parent.name != "worktrees" or gitdir.parent.parent.name != ".git" or not gitdir.parent.parent.parent.is_dir():
        return "找不到它的主仓库"
    main = gitdir.parent.parent.parent
    try:
        proc = subprocess.run(["git", "-C", str(main), "worktree", "remove", str(target)], capture_output=True, text=True,
                              timeout=GIT_SECONDS, check=False, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired:
        return f"git 超过 {GIT_SECONDS} 秒没有答复"
    except OSError as exc:
        return f"git 没跑起来（{type(exc).__name__}）"
    if proc.returncode == 0:
        return ""
    detail = (proc.stderr or proc.stdout).strip().splitlines()
    text = detail[-1][:200] if detail else f"git 退出码 {proc.returncode}"
    return "有未提交的改动或被锁住，没删（" + text + "）" if "force" in text or "modified" in text or "untracked" in text or "locked" in text \
        else text
