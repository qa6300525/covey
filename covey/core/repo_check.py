"""仓库出口检查: what a turn wrote into repositories that are not Covey's own, read for Covey's inside words.

Once a turn has ended, what it wrote into the repositories it changed that are not Covey's own is read with the patterns
of core/repo_words.py (what counts, what quotes someone and is left out, which files are not read).

Only what the turn itself wrote counts. A line its diff adds (core/diff.py ``DiffRepo``) counts when it is not committed
yet or came from a commit the turn made in that checkout (core/diff.py ``own_commits``: its HEAD reflog since the
snapshot, ``line_commits``: git blame of the lines found): what a pull, a rebase onto the main branch or a merge brought
in is others' work, however new to the checkout. The same goes for commit messages (``new_commits`` with ``own``). A
place already in ``LOG`` within SEEN_DAYS (the same repository, file and words) is not said again: a rebase replays
the turn's earlier commits as new ones.

Nothing is blocked or rewritten here (the commit guard is core/git_guard.py, COVEY_REPO_GUARD). What was found
(``after_turn``) is one line under the turn's answer (app/turns/answer_cards.py notes, kept in the turn's diff.json for
a redelivery; on a task card after the diff note), a row for each place in ``LOG`` and one line in the Bridge log, and
at the tail of the topic's next turn (``tail``, from topic.json ``KEY``, replaced at the end of each turn with the
switch on). Standard library and core only; ``after_turn`` raises only what its caller logs."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from covey.core.diff import NO_COMMIT, line_commits, new_commits, own_commits
from covey.core.jobs import job_key
from covey.core.logs import append_private_text
from covey.core.repo_words import KINDS, Hit, Scan, file_hits, is_own, marked, message_hits
from covey.core.state import Unreadable, read_object, update_json
from covey.core.topics import update_repos

LOG = "repo-checks.jsonl"  # <state>/repo-checks.jsonl: a row for each place found.
LOG_MAX_BYTES = 4 * 1024 * 1024  # Past it the log goes to repo-checks.jsonl.1 (one older file).
SEEN_DAYS = 14  # A place logged this recently is not said again.
KEY = "repo_checks"  # topic.json: [{detail, job, at}] of the topic's last turn that found something, for its next turn.
DIFF_KEY = "repo_check"  # diff.json: {line} of the turn, for its answer card.
SHOWN = 3  # Places named for each repository in the line.


def enabled() -> bool:
    """仓库出口检查默认开启，只提示不拦截。"""
    return True


def _own_lines(repo, hits, own) -> list[Hit]:
    """Those of one repository's file ``hits`` the turn wrote: not committed yet, or from one of its ``own`` commits
    (None: the reflog could not say, then every line its diff adds counts, as before)."""
    if own is None or not hits:
        return hits
    by_path: dict = {}
    for hit in hits:
        by_path.setdefault(hit.path, []).append(hit)
    kept = []
    for path, found in by_path.items():
        origins = line_commits(repo.root, path, [hit.line for hit in found])
        if origins is None:
            kept += found  # Git cannot tell: say it rather than miss it.
            continue
        kept += [hit for hit in found if origins.get(hit.line) in (NO_COMMIT, None) or origins[hit.line] in own]
    return kept


def check(diff, state_dir) -> list[Hit]:
    """What ``diff`` (core/diff.py JobDiffResult) found that the turn wrote into the repositories it read that are not
    Covey's own: one Hit for each line found, its kinds together."""
    scan, hits = Scan(state_dir), []
    for repo in getattr(diff, "repos", None) or ():
        if is_own(repo.name, repo.root):
            continue
        found = []
        for rel, item in repo.files:
            if item.diff_text and not item.hidden_reason:
                found += file_hits(scan, repo.name, rel, item.diff_text, content=_reader(repo.root, rel))
        if found:
            generated = marked(repo.root, sorted({hit.path for hit in found}))
            found = [hit for hit in found if hit.path not in generated]
        own = own_commits(repo)
        hits += _own_lines(repo, found, own)
        for oid, message in new_commits(repo, own=own):
            hits += message_hits(scan, repo.name, f"提交 {oid[:8]}", message)
    return hits


def _reader(root, rel):
    return lambda: (Path(root) / rel).read_text(encoding="utf-8", errors="replace").splitlines()


def _key(hit) -> tuple:
    return (hit.repo, hit.path or "提交", hit.text)


def unseen(state_dir, hits, *, now: float) -> list[Hit]:
    """``hits`` without the places ``LOG`` (and its older file) has from the last SEEN_DAYS: the same repository, file
    (or commit message) and words."""
    if not hits:
        return hits
    seen, since = set(), now - SEEN_DAYS * 86400
    for path in (Path(state_dir) / f"{LOG}.1", Path(state_dir) / LOG):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for row in text.splitlines():
            try:
                item = json.loads(row)
            except ValueError:
                continue
            if not isinstance(item, dict) or float(item.get("at") or 0) < since:
                continue
            where = str(item.get("where") or "")
            path_of = str(item.get("path") or (where.rsplit(":", 1)[0] if ":" in where else "提交"))
            seen.add((str(item.get("repo") or ""), path_of, str(item.get("text") or "")))
    return [hit for hit in hits if _key(hit) not in seen]


def detail(hits) -> str:
    """The repositories, how many places in each and the first SHOWN of them with what was found there."""
    by_repo: dict = {}
    for hit in hits:
        by_repo.setdefault(hit.repo, []).append(hit)
    parts = []
    for name, found in by_repo.items():
        shown = "、".join(f"{hit.where}（{'、'.join(KINDS[kind] for kind in hit.kinds)}）" for hit in found[:SHOWN])
        parts.append(f"{name} {len(found)} 处：{shown}{'等' if len(found) > SHOWN else ''}")
    return "；".join(parts)


def line(hits) -> str:
    """The line under the turn's answer; '' without hits."""
    return f"写进仓库的内容里有 Covey 的内部说法，{detail(hits)}。只提示，没有拦。" if hits else ""


TAIL = ("上一轮写进仓库的内容里查到 Covey 的内部说法（仓库出口检查，只提示、没有拦）：{detail}。"
        "写进仓库的东西是给仓库里的其他人看的：确实写进去了的，这一轮改成名字或中性说法（已推送的提交说明不改历史）；是误报就不用管。")


def tail(data) -> str:
    """The line of the topic's last turn that found something (topic.json ``data``), for the tail of its next turn's
    prompt; '' with the switch off or nothing found."""
    if not enabled() or not isinstance(data, dict):
        return ""
    rows = [row for row in data.get(KEY) or () if isinstance(row, dict) and row.get("detail")]
    return TAIL.format(detail=str(rows[-1]["detail"])) if rows else ""


def _record(state_dir, hits, *, topic: str, job: str, now: float) -> None:
    path = Path(state_dir) / LOG
    try:
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            os.replace(path, f"{path}.1")
    except OSError:
        pass
    rows = "".join(json.dumps({"at": round(now, 3), "topic": topic, "job": job, "repo": hit.repo, "where": hit.where,
                               "path": hit.path or "提交", "kinds": list(hit.kinds), "text": hit.text},
                              ensure_ascii=False) + "\n" for hit in hits)
    append_private_text(path, rows)


def _keep(json_path: str, text: str) -> None:
    """``text`` into the turn's diff.json (``DIFF_KEY``), for its answer card and a redelivery of it; one that is not
    there or cannot be read is left as it is."""
    path = Path(json_path) if json_path else None
    if path is None or not path.is_file():
        return

    def change(data):
        data[DIFF_KEY] = {"line": text}
    try:
        update_json(path, change, ensure_ascii=False, indent=2)
    except Unreadable:
        pass


def kept(json_path) -> str:
    """The line ``_keep`` put in a turn's diff.json; '' without one."""
    if not json_path:
        return ""
    found = read_object(Path(json_path)).get(DIFF_KEY)
    return str(found.get("line") or "") if isinstance(found, dict) else ""


def after_turn(state_dir, job, diff, topic: str, *, log=None, now: float | None = None) -> str:
    """With the switch on, once a turn has ended and its diff (``diff``, None without one) is written: what it wrote is
    read (``check``); each place found goes into ``LOG`` and the Bridge's ``log``, the line into its diff.json, and the
    topic's next turn is given the line (topic.json ``KEY``, emptied when nothing was found). The line; '' when nothing
    was found."""
    now = time.time() if now is None else now
    hits = unseen(state_dir, check(diff, state_dir), now=now) if diff is not None else []
    key = job_key(str(getattr(job, "message_id", "") or ""), getattr(job, "job_id", ""))
    text = line(hits)
    if hits:
        _record(state_dir, hits, topic=topic, job=key, now=now)
        if log is not None:
            repos = sorted({hit.repo for hit in hits})
            log(f"repo check job=#{getattr(job, 'job_id', '')}: {len(hits)} place(s) in {', '.join(repos)} ({LOG})")
        _keep(getattr(diff, "json_path", ""), text)
    if topic:
        rows = [{"detail": detail(hits), "job": key, "at": round(now, 3)}] if hits else []
        update_repos(Path(state_dir), topic, lambda before: rows, key=KEY)  # Written only when it changes.
    return text
