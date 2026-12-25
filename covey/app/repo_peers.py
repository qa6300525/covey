"""A topic hears that another topic works in the same git repository.

At the start of an ordinary topic's turn ``note`` finds the repository of its workdir (``repo_of``: the nearest ancestor
holding ``.git``, a linked worktree counting as the repository its ``.git`` file points to; cached for ``TTL`` seconds, at
most ``DEPTH`` levels up, nothing for a device) and the other topics with a running or queued task whose workdir is in the
same repository and whose record changed within ``WINDOW`` seconds. With any it is one line naming them (T number and title)
and the rule for pushing, merging and deploying; without, ''. A path that cannot be read is
no repository.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from covey.core import turn_source
from covey.core.butler import is_butler_topic
from covey.core.jobs import running_job_records, select_job_records
from covey.core.state import epoch_seconds, read_object
from covey.core.statuses import RUNNING
from covey.core.topics import label_title, proxy_topic, topic_file

WAITING_USER = "waiting_user"

WINDOW = 30 * 60
WAIT_USER_WINDOW = 2 * 60 * 60
TTL = 10 * 60
DEPTH = 12
SHOWN = 3
TITLE = 20
SIMILAR = 0.3  # Of titles, in the same repository.
SEEN = 50  # Records looked at per turn.
RULE = ("推送、合并、部署之前先 git fetch，落后就 rebase 并重测；只提交自己改的文件，推送前看 git diff origin/main...HEAD --stat。")
SAME_DIR_RULE = ("改动前先确认 git status，避免与同一目录里的其他写话题互相覆盖未提交改动；" + RULE)

_cache: dict[str, tuple[float, tuple[str, str]]] = {}
_lock = threading.Lock()


def repo_location(workdir, now=None) -> tuple[str, str]:
    """(main ``.git`` directory, checkout top directory) of ``workdir``, ('', '') for none.

    For a linked worktree, resolves ``commondir`` inside the gitdir so repository paths containing a directory named
    ``worktrees`` never truncate at the wrong path segment."""
    key = str(workdir or "")
    if not key.startswith("/"):
        return "", ""
    now = time.time() if now is None else now
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < TTL:
            return hit[1]
    found = _find_location(Path(key))
    with _lock:
        if len(_cache) > 256:
            _cache.clear()
        _cache[key] = (now, found)
    return found


def repo_of(workdir, now=None) -> str:
    """The repository of ``workdir`` as a path ('' for none): its ``.git`` directory's, or for a linked worktree the
    main one's, which its ``.git`` file names."""
    return repo_location(workdir, now)[0]


def _find_location(path: Path) -> tuple[str, str]:
    try:
        for level, directory in enumerate([path, *path.parents]):
            if level > DEPTH or str(directory) == "/":
                return "", ""
            git = directory / ".git"
            if git.is_dir():
                return str(git.resolve()), str(directory.resolve())
            if git.is_file():
                repo = _linked(git)
                return (repo, str(directory.resolve())) if repo else ("", "")
    except (OSError, ValueError):
        return "", ""
    return "", ""


def _linked(git: Path) -> str:
    """The main repository's ``.git`` of a worktree's ``.git`` file via its ``commondir``, else its parent gitdir."""
    try:
        text = git.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    if not text.startswith("gitdir:"):
        return ""
    target = Path(text[len("gitdir:"):].strip())
    if not target.is_absolute():
        target = git.parent / target
    try:
        resolved = target.resolve()
    except OSError:
        return ""
    commondir = resolved / "commondir"
    try:
        if commondir.is_file():
            raw = commondir.read_text(encoding="utf-8", errors="replace").strip()
            if raw:
                common = Path(raw)
                if not common.is_absolute():
                    common = resolved / common
                return str(common.resolve())
    except OSError:
        pass
    if resolved.parent.name == "worktrees":
        return str(resolved.parent.parent)
    return str(resolved)


def _is_active_write_record(state_dir: Path, record: dict, *, exclude_topic: str, now: float, wait_window: float) -> bool:
    other = record.get("topic_id")
    if not other or other == exclude_topic or record.get("device") or record.get("kind", "chat") != "chat":
        return False
    if record.get("read_only") is True or turn_source.behavior(record).read_only:
        return False
    status = str(record.get("status") or "")
    changed = epoch_seconds(str(record.get("updated_at") or record.get("created_at") or ""))
    if status in RUNNING:
        if changed is None or now - changed > WINDOW:
            return False
    elif status == WAITING_USER:
        if changed is None or now - changed > wait_window:
            return False
    else:
        return False
    if is_butler_topic(other, record.get("chat_id")):
        return False
    topic_data = read_object(topic_file(state_dir, other))
    if topic_data.get("proxy") or topic_data.get("collab_channel"):
        return False
    return True


def _named_topic(state_dir, topic_id: str) -> tuple[str, str]:
    number, title = label_title(state_dir, topic_id)
    title = " ".join(str(title).split())
    named = f"{number}《{title[:TITLE]}{'…' if len(title) > TITLE else ''}》" if title else number or "另一个话题"
    return named, title


def active_checkout_writers(state_dir, checkout_top: str, *, exclude_topic: str = "", now=None,
                            wait_window: float = WAIT_USER_WINDOW) -> list[dict]:
    """Active non-readonly write topics currently occupying ``checkout_top`` (RUNNING or recent WAITING_USER)."""
    if not checkout_top:
        return []
    now = time.time() if now is None else now
    state = Path(state_dir)
    target = str(Path(checkout_top).resolve())
    statuses = frozenset(set(RUNNING) | {WAITING_USER})
    found, seen = [], set()
    for record in select_job_records(state, None, readonly=True, status=statuses)[:SEEN * 2]:
        other = record.get("topic_id")
        if not other or other in seen:
            continue
        if not _is_active_write_record(state, record, exclude_topic=exclude_topic, now=now, wait_window=wait_window):
            continue
        _, top = repo_location(record.get("workdir"), now)
        if top != target:
            continue
        seen.add(other)
        named, title = _named_topic(state, other)
        found.append({"topic_id": other, "named": named, "title": title, "status": str(record.get("status") or "")})
    return found


def active_managed_worktrees(state_dir, repo_git_dir: str, *, exclude_topic: str = "", now=None,
                             wait_window: float = WAIT_USER_WINDOW) -> list[dict]:
    """Distinct managed worktree checkouts in ``repo_git_dir`` that currently have an active write task."""
    if not repo_git_dir:
        return []
    now = time.time() if now is None else now
    state = Path(state_dir)
    target_repo = str(Path(repo_git_dir).resolve())
    statuses = frozenset(set(RUNNING) | {WAITING_USER})
    found, seen_tops = [], set()
    for record in select_job_records(state, None, readonly=True, status=statuses)[:SEEN * 2]:
        other = record.get("topic_id")
        if not other:
            continue
        if not _is_active_write_record(state, record, exclude_topic=exclude_topic, now=now, wait_window=wait_window):
            continue
        repo, top = repo_location(record.get("workdir"), now)
        if repo != target_repo or not top or top in seen_tops:
            continue
        topic_data = read_object(topic_file(state, other))
        wt = topic_data.get("worktree")
        if not isinstance(wt, dict) or wt.get("managed") is not True:
            continue
        seen_tops.add(top)
        named, _ = _named_topic(state, other)
        found.append({"topic_id": other, "named": named, "top": top, "branch": str(wt.get("branch") or "")})
    return found


def others(state_dir, topic_id, workdir, now=None) -> list[tuple[str, str]]:
    """(``named``, title) of each other topic with a running or queued task in ``workdir``'s repository, newest first."""
    now = time.time() if now is None else now
    repo = repo_of(workdir, now)
    if not repo:
        return []
    found, seen = [], set()
    for record in running_job_records(Path(state_dir))[:SEEN]:
        other = record.get("topic_id")
        if not other or other == topic_id or other in seen or record.get("device") or record.get("kind", "chat") != "chat":
            continue
        changed = epoch_seconds(str(record.get("updated_at") or record.get("created_at") or ""))
        if changed is None or now - changed > WINDOW or repo_of(record.get("workdir"), now) != repo:
            continue
        if is_butler_topic(other, record.get("chat_id")):
            continue
        seen.add(other)
        found.append(_named_topic(state_dir, other))
    return found


def _grams(text):
    text = "".join(ch for ch in str(text).lower() if ch.isalnum())
    return {text[i:i + 2] for i in range(len(text) - 1)} or ({text} if text else set())


def similar(a, b) -> float:
    """How alike two titles are, 0 to 1: the share of their character pairs they have in common."""
    left, right = _grams(a), _grams(b)
    return len(left & right) / len(left | right) if left and right else 0.0


def duplicates(state_dir, topic_id, workdir, title, now=None) -> list[str]:
    """``named`` of the topics working in ``workdir``'s repository with a title like ``title`` (SIMILAR), for the butler's
    topic_start to say 可能重复; [] for none or an unreadable record. It only says so, never refuses."""
    try:
        return [named for named, other in others(state_dir, topic_id, workdir, now) if similar(title, other) >= SIMILAR][:SHOWN]
    except (OSError, ValueError):  # a hint
        return []


def note(ctx, job, now=None) -> str:
    """The turn's line about the topics working in the same repository, '' for none; an ordinary topic's own turn, not a
    device's, a 代答 topic's or the butler's."""
    try:
        topic = job.topic_id or ctx.topic_id
        if (not topic or ctx.device or proxy_topic(ctx) or is_butler_topic(topic, job.chat_id)
                or getattr(job, "read_only", False)):
            return ""
        _, top = repo_location(ctx.workdir, now)
        same_dir = [item["named"] for item in active_checkout_writers(ctx.state_dir, top, exclude_topic=topic, now=now)] if top else []
        names = [named for named, _ in others(ctx.state_dir, topic, ctx.workdir, now)]
    except (OSError, ValueError):  # a hint, never a failed turn
        return ""
    if not names and not same_dir:
        return ""
    shown_names = names or same_dir
    more = f"等 {len(shown_names)} 个话题" if len(shown_names) > SHOWN else ""
    prefix = "同一个仓库里还有话题在做：" + "、".join(shown_names[:SHOWN]) + more + "。"
    if same_dir:
        # Name the exact topics sharing the same physical checkout (using 「」 so 《 count stays bounded by SHOWN).
        same_labels = [item.replace("《", "「").replace("》", "」") for item in same_dir[:SHOWN]]
        same_more = f"等 {len(same_dir)} 个话题" if len(same_dir) > SHOWN else ""
        return prefix + f"其中 {'、'.join(same_labels)}{same_more} 正在同一个物理目录写入，" + SAME_DIR_RULE
    return prefix + RULE
