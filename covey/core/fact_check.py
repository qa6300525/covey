"""A turn's reply looked at against what is there, without a model (实查观测): the files it names, the commits it names and
the tests it says passed, in about BUDGET seconds once the turn has ended. Observation only: the finding goes on the job's
record (``FIELD``) and into the log when something the reply says was not found; nothing is held back or changed.

- Files: a path the reply names (``covey/app/x.py``, ``/abs/dir/y.md``, with or without ``:12``) is found when it exists
  under a root (the turn's workdir, each repository the topic uses: core/topic_repos.py ``where``) or one level below
  one, or when a step of the turn read or wrote a path that ends with it (core/topic_repos.py ``paths_of``).
- Commits: an id of 7 to 40 hex digits with a digit and a letter is known when a step named it or a repository at hand
  has it (one ``git cat-file --batch-check`` each).
- Tests: the reply says tests passed (``TEST_CLAIM``) and no step of the turn ran a test command (``TEST_RUN``).

``check`` stops looking when the budget is spent and says so (``cut``); a device's turn is looked at for its tests only
(its files and repositories are not on this machine).
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

from covey.core import topic_repos
from covey.core.jobs import upsert_job_record
from covey.core.reply_check import strip_code
from covey.core.topics import read_topic

FIELD = "fact_check"  # A job record's: what ``check`` found, when the reply named anything it looks at.
BUDGET = 0.15  # Seconds for one reply, git included.
MAX_NAMED = 30  # Paths, and commits, looked at per reply; the rest is counted as cut.
SHOWN = 5  # Unfound ones kept on the record.
PATH = re.compile(r"(?<![\w:/.~@-])(/?(?:[\w.-]+/)+[\w.-]*\.[A-Za-z0-9]{1,8})(?::\d+(?:-\d+)?)?(?![\w/])")
URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I)
COMMIT = re.compile(r"(?<![0-9A-Za-z_/.-])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}(?![0-9A-Za-z_/-])")
TEST_CLAIM = re.compile(
    r"(?:测试|用例|单测|全量|test)\S{0,12}?(?:全部|都|全)?(?:通过|过了|全过|没有失败|passed|pass\b|green)"
    r"|(?:通过|过了)\S{0,4}(?:测试|用例|单测)|\d[\d,]*\s*(?:例|个用例|项测试|个测试|tests?)\s*(?:全部|都)?(?:通过|过了|passed|ok)",
    re.I)
_W = r"(?<![\w-])"  # A command word's start (a word boundary that a hyphenated name does not have).
TEST_RUN = re.compile(
    rf"pytest|unittest|test_map\.py|land\.py|scripts/test|{_W}(?:p?npm|yarn|bun|deno) (?:run )?test|vitest|jest"
    rf"|{_W}go test|{_W}cargo test|{_W}make (?:test|check)|{_W}tox(?![\w-])|{_W}ctest|{_W}mvn test|{_W}gradle test"
    rf"|{_W}p?npm run (?:lint|check|build)|{_W}tsc(?![\w-])", re.I)


def _named(reply: str) -> tuple[list[str], list[str]]:
    """The paths and commit ids ``reply`` names (outside fenced code and addresses), each once, in order."""
    prose = URL.sub(" ", strip_code(str(reply or "")))
    paths = list(dict.fromkeys(match.group(1) for match in PATH.finditer(prose)))
    commits = list(dict.fromkeys(match.group(0) for match in COMMIT.finditer(prose)))
    return paths, commits


def _git_known(repo: str, ids: list[str], seconds: float) -> set[str]:
    """Which of ``ids`` repository ``repo`` has as a commit, within ``seconds``; an error or a timeout knows none."""
    if not ids or seconds <= 0:
        return set()
    try:
        done = subprocess.run(["git", "-C", repo, "cat-file", "--batch-check"], input="".join(f"{i}^{{commit}}\n" for i in ids),
                              capture_output=True, text=True, timeout=seconds, check=False)
    except (OSError, subprocess.SubprocessError):
        return set()
    lines = done.stdout.splitlines()  # "<full id> commit <size>", or "<asked> missing".
    return {ident for ident, line in zip(ids, lines) if line.split()[1:2] == ["commit"]}


def _bases(roots: list[Path]) -> list[Path]:
    """Each root and the directories one level below it (a repository's package beside its tests), hidden ones left out."""
    found = []
    for root in roots:
        found.append(root)
        try:
            found += sorted(child for child in root.iterdir() if child.is_dir() and not child.name.startswith("."))
        except OSError:
            continue
    return found


def check(reply: str, *, trace=None, workdir: str = "", repos=(), device: bool = False, budget: float = BUDGET) -> dict:
    """What ``reply`` says that was not found: {"files": {"named", "unfound"}, "commits": {"named", "unknown"},
    "tests": {"claimed", "ran"}, "cut", "ms"}, every key there; {} when it names nothing this looks at. ``trace``: the turn's ToolTrace,
    ``repos``: the directories of the repositories the topic uses."""
    started = time.monotonic()
    paths, commits = _named(reply)
    claimed = bool(TEST_CLAIM.search(strip_code(str(reply or ""))))
    if not (paths or commits or claimed):
        return {}
    steps = list(topic_repos.steps_of(trace))
    details = " ".join(str(step.get("detail") or "") for step in steps)
    ran = bool(TEST_RUN.search(details))
    found: dict = {"tests": {"claimed": claimed, "ran": ran}, "cut": False}
    if device:
        paths, commits = [], []
    roots = [Path(root) for root in dict.fromkeys(filter(None, (workdir, *repos))) if Path(root).is_dir()]
    cut = len(paths) > MAX_NAMED or len(commits) > MAX_NAMED
    touched = [path for path, _ in topic_repos.paths_of(trace, workdir=workdir or None)] if paths else []
    bases = _bases(roots) if paths else []
    unfound = []
    for path in paths[:MAX_NAMED]:
        if time.monotonic() - started > budget:
            cut = True
            break
        on_disk = os.path.exists(path) if path.startswith("/") else any((base / path).exists() for base in bases)
        if not on_disk and not any(seen.endswith(path.lstrip("/")) for seen in touched):
            unfound.append(path)
    unknown = [ident for ident in commits[:MAX_NAMED] if ident not in details]
    for root in roots:
        if not unknown:
            break
        left = budget - (time.monotonic() - started)
        if left <= 0:
            cut = True
            break
        known = _git_known(str(root), unknown, left)
        unknown = [ident for ident in unknown if ident not in known]
    found.update(files={"named": len(paths), "unfound": unfound[:SHOWN]},
                 commits={"named": len(commits), "unknown": unknown[:SHOWN]},
                 cut=cut, ms=round((time.monotonic() - started) * 1000))
    return found


def doubtful(found: dict) -> bool:
    """Whether ``check`` (a non-empty result) found something the reply says that it could not back."""
    return bool(found["files"]["unfound"] or found["commits"]["unknown"]
                or (found["tests"]["claimed"] and not found["tests"]["ran"]))


def settle(ctx, job, reply: str, log) -> None:
    """``check`` the reply of ``job``'s ended turn and keep what it found on the job's record; logs and moves on when it
    cannot. Not a 代答 topic's (its replies go to other people and name no work of the turn)."""
    try:
        topic = read_topic(ctx)
        if topic.get("proxy"):
            return
        repos = [topic_repos.where(repo) for repo in topic_repos.of_topic(topic)]
        found = check(reply, trace=getattr(job, "tool_trace", None), workdir=str(getattr(ctx, "workdir", "") or ""),
                      repos=repos, device=bool(getattr(ctx, "device", "")))
        if not found:
            return
        upsert_job_record(ctx.state_dir, job.message_id, **{FIELD: found})
        if doubtful(found):
            log(f"fact check job=#{job.job_id} unfound={found['files']['unfound']} unknown={found['commits']['unknown']} "
                f"tests={found['tests']} ms={found['ms']}")
    except Exception as exc:  # noqa: BLE001 - an observation; the turn's delivery never waits on it
        log(f"fact check of job #{job.job_id} skipped: {type(exc).__name__}")
