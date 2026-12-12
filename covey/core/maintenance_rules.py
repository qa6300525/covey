"""The rules of daily maintenance: each kind of stored data the plan bounds (RULES), what it selects, how the
cleanup carries it out (CLEANUP, in that order) and its part of --dry-run (DRY_RUN), with the helpers they share."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
from functools import cached_property
from pathlib import Path

from covey.core import env as cenv
from covey.core.backup import backup_paths, backup_sets, old_backups
from covey.core.checkpoint import artifact_key, upload_ledger
from covey.core.history_storage import HISTORY_LOCK
from covey.core.jobs import (FINISHED_UNREAD_FIELDS, job_file, read_job_record, repoint_job_checkpoint,
                             slim_finished_job_record, topic_job_records)
from covey.core.file_lock import runtime_locks_enabled
from covey.core.locks import LOCK, remove_unused_lock
from covey.core.maintenance_report import mib, stale_lines, tree_bytes
from covey.core.paths import data_home_for, service_root, tmpdir_override, worktree_root_override
from covey.core.process import paths_in_commands, paths_in_use
from covey.core import bg, job_archive, memstore, project_library, project_memory, topic_pins, web_sync
from covey.core.projects import CANCELLED, DONE, valid_id
from covey.core.proxy import BATCH_TRANSITIONS
from covey.core.run_dir import RUNS, runner_alive, runner_info
from covey.core.stale import STALE_DAYS, stale_records
from covey.core.state import DAY, Unreadable, epoch_seconds, read_object
from covey.core.statuses import ENDED, NOT_ENDED
from covey.core.store import JOURNAL, JOURNALED, directory_store
from covey.core.trace_store import compress_trace, trace_path


# tmp/ and artifact-upload/ entries, runs/ of ended runners and record lock files, by last change.
TEMPORARY_DAYS = 7

# Idle clean merged topic worktrees, unreferenced historic releases and deploy-runs logs.
WORKTREE_DAYS = 1
KEEP_RELEASES = 2
DEPLOY_RUN_DAYS = 14
RELEASE_GRACE_SECONDS = 3600
_WORKTREE_SCAN_LIMIT = 200
_WORKTREE_NEW_LAYOUT = re.compile(r"T(\d+)-([0-9a-f]{8})")
_WORKTREE_OLD_LAYOUT = re.compile(r"(?:.*-)?([0-9a-f]{8})")
_TRUNK_REFS = ("origin/HEAD", "origin/main", "origin/master", "main", "master")
# Seconds each git check of a worktree may take: a hung git or file system must not stall the cleanup, and a
# check that runs out keeps the worktree for the next run.
_WORKTREE_GIT_TIMEOUT = 5
_BOOT_CONFIG_RELS = (
    Path(".config") / "lark-bridge-service" / "boot.json",
    Path(".config") / "covey-service" / "boot.json",
)


JOURNAL_BYTES = 1024 * 1024  # About five days of record writes (core/store.py).


# job-diffs/: diff.md is uploaded to Drive with the task's artifacts; the local copy is bounded.
# Past DIFF_DAYS a diff goes even when its upload was never confirmed; the size cap never takes one.
DIFF_DAYS = 30


DIFF_BYTES = 200 * 1024 * 1024


# cards/ holds only the lock files of cards (core/locks.configure_card_locks): with no record beside them, each
# goes once no one holds it, and is made again by the next write.
LOCK_DIRS = ("jobs", "questions", "held-notes", "interaction-deliveries", "cards", "answer-cards", "projects",
             "verified-results", "inbound-messages")


# main-thread/tracks (core/track_ledger.py): a track's ledger record stays this long (the Temporary rule); the track's
# own Claude session file goes sooner, TRACK_SESSION_DAYS after its turn ended (TrackSessions).
TRACK_SESSION_DAYS = 3


# 代答 batches that ended (no state follows in BATCH_TRANSITIONS) go after this many days; open ones stay.
PROXY_BATCH_DAYS = 30


# projects/ (core/projects.py): a 专项's record that ended (done or cancelled) goes after this many days, its folder
# (<id>/, where its memory, library and inbox will be) with it; one still active or paused stays.
PROJECT_DAYS = 180
# What a project's memory and library keep (core/project_memory.py, core/project_library.py; COVEY_PROJECT_MEMORY=1): the files of
# a project that is done go PROJECT_FILES_DAYS after it ended (the index stays), the memory's entries go PROJECT_MEMORY_DAYS after
# they were written, one project's files stay under core/project_library.py PROJECT_LIMIT. A backup holds projects/ but not
# the files a library copied (core/backup.py BACKUP_SKIP).
PROJECT_FILES_DAYS = 30


PROJECT_MEMORY_DAYS = 180


def archive_file(path):
    folder = path.parent / (path.name + ".archive")
    folder.mkdir(mode=0o700, exist_ok=True)
    raw = folder / (str(time.time_ns()) + ".jsonl")
    path.replace(raw)  # A crash here leaves a readable uncompressed archive.
    compressed = raw.with_suffix(raw.suffix + ".gz")
    temp = compressed.with_suffix(".tmp")
    with raw.open("rb") as source, gzip.open(temp, "wb") as target:
        shutil.copyfileobj(source, target)
    temp.chmod(0o600)
    temp.replace(compressed)
    raw.unlink()
    return str(compressed)


def _touched(path):
    """When ``path`` last changed, or for a regular file was last read too (as systemd-tmpfiles
    ages /tmp). A directory's read time is left out: this walk itself reads directories."""
    info = os.lstat(path)
    times = [info.st_mtime, info.st_ctime] + ([info.st_atime] if stat.S_ISREG(info.st_mode) else [])
    return max(times)


def _untouched_since(path, cutoff):
    """Nothing in ``path`` (a file or a whole tree, symlinks not followed) changed after ``cutoff``."""
    try:
        if _touched(path) >= cutoff:
            return False
        if path.is_symlink() or not path.is_dir():
            return True
        for folder, dirs, files in os.walk(path):
            for name in dirs + files:
                if _touched(os.path.join(folder, name)) >= cutoff:
                    return False
    except OSError:
        return False
    return True


def diff_uploaded(state, folder):
    """Whether the task's Drive upload took ``folder``/diff.md as it is now: its artifact-drive
    ledger (app.artifacts.Artifacts.upload_artifacts) holds the file with the same digest."""
    key = folder.name  # job-diffs/<job key>: a job key is already a slug.
    raw = read_object(state / "jobs" / (key + ".json")).get("diff_artifact_path")
    files = upload_ledger(state, key).get("files")
    entry = files.get(artifact_key(raw)) if raw and isinstance(files, dict) else None
    if not isinstance(entry, dict) or not entry.get("sha256"):
        return False
    try:
        return hashlib.sha256((folder / "diff.md").read_bytes()).hexdigest() == entry["sha256"]
    except OSError:
        return False


def _finished(state, key):
    """Checked again just before a trace is gzipped: the task is not active and none of its task
    runners is alive (a job that starts now has its own key)."""
    record = read_job_record(job_file(state, key)) or {}
    run = state / RUNS / job_file(state, key).stem
    return record.get("status") not in NOT_ENDED and not runner_alive(run)


def _while_idle(idle, step=None, *args):
    """Run ``step`` under LOCK if no job is registered; False, and nothing run, otherwise.
    A submission registers its job under LOCK, so no job starts during the step."""
    with LOCK:
        if idle is not None and not idle():
            return False
        if step is not None:
            step(*args)
        return True


def _archive(path):
    with HISTORY_LOCK:
        if path.is_file():
            archive_file(path)


def _compress_checkpoint(state, key, path):
    if not path.is_file():
        return
    gz = path.with_suffix(".json.gz")
    with gzip.open(gz, "wb") as out:
        out.write(path.read_bytes())
    gz.chmod(0o600)
    # Housekeeping, not a move of the job: its updated_at stays (repoint_job_checkpoint), else every topic whose
    # checkpoint turns 30 days old came back on the web page (TOPIC_DAYS) and the 看板 as just ended.
    if not repoint_job_checkpoint(state, key, gz):
        gz.unlink(missing_ok=True)  # The record went meanwhile: its checkpoint stays as it was.
        return
    path.unlink()


def _remove_tree(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


FINISHED_BATCHES = frozenset(state for state, following in BATCH_TRANSITIONS.items() if not following)


def _ended_batch(path):
    return read_object(path).get("status") in FINISHED_BATCHES


def _ended_project(path):
    return read_object(path).get("state") in (DONE, CANCELLED)


class Run:
    """One maintenance pass over ``state``: what its rules read between them, once (the job records, the task
    runners in runs/), and ``idle`` for the cleanup (``_while_idle``)."""

    def __init__(self, state, now, days, *, history_bytes=None, idle=None):
        self.state, self.now, self.days, self.history_bytes, self.idle = state, now, days, history_bytes, idle

    def cutoff(self, days):
        """``days`` before now; None: the run's ``days``."""
        return self.now - (self.days if days is None else days) * DAY

    @cached_property
    def records(self):
        folder = self.state / "jobs"
        return [r for _, r in directory_store(folder).query()] if folder.is_dir() else []

    @cached_property
    def runners(self):
        """The job keys of the live task runners in runs/, and (directory, last change) of each ended one."""
        live, ended = set(), []
        folder = self.state / RUNS
        for run in sorted(folder.iterdir()) if folder.is_dir() else []:
            if not run.is_dir() or run.is_symlink():
                continue
            if runner_alive(run):
                info = runner_info(run)
                if isinstance(info, dict):
                    live.add(info.get("key"))
                continue
            # A finished task runner's directory: its record and process file stay in jobs/ and traces/.
            ended.append((run, max((p.stat().st_mtime for p in run.rglob("*") if p.is_file()),
                                   default=run.stat().st_mtime)))
        return live, ended

    @property
    def live(self):
        return self.runners[0]


class Rule:
    """One kind of stored data the plan bounds; RULES lists them all.

    ``select`` says what it would do now, reading only (``plan_maintenance``): the value of each of ``keys``.
    ``apply`` carries out what the plan holds for it (``_cleanup``), each item checked again; a rule of LOCKED returns
    False when a job kept one of its steps from running, and the locked rules after it wait for the Bridge's next look
    with no job registered (the others go ahead, CLEANUP). ``report`` is its part of
    ``--dry-run``: by default ``title`` with the count and size, then each item with its size and age.
    ``days``, on a rule that selects by age: how long an item stays unchanged before the rule takes it (None:
    the run's ``days``, 30 by default)."""
    keys = ()  # The plan's keys it fills, in the plan's order.
    title = ""

    def select(self, run):
        return None

    def apply(self, run, plan):
        return True

    def names(self, plan):
        """The paths its dry-run section lists."""
        return [item if isinstance(item, str) else item[1] for item in plan[self.keys[0]]]

    def report(self, out, plan):
        return out.section(self.title, self.names(plan))


class _Locked(Rule):
    """A rule whose every item is one step under LOCK, taken only while no job is registered."""

    def apply(self, run, plan):
        return all(_while_idle(run.idle, self.step, run, item) for item in plan[self.keys[0]])


class History(_Locked):
    """A topic's history.jsonl and job-progress.jsonl, once at ``history_bytes`` or old, unless a job of it is
    active: archived (gzipped into <name>.archive/, still read)."""
    keys = ("archive",)
    days = None
    title = "归档历史（压缩进 .archive/）"

    def select(self, run):
        busy_topics = {r.get("topic_id") for r in run.records if r.get("status") in NOT_ENDED}
        found, cutoff = [], run.cutoff(self.days)
        for topic in (run.state / "topics").iterdir() if (run.state / "topics").exists() else []:
            if not topic.is_dir() or topic.name in busy_topics or topic.is_symlink():
                continue
            for name in ("history.jsonl", "job-progress.jsonl"):
                path = topic / name
                if (
                    path.is_file()
                    and not path.is_symlink()
                    and (path.stat().st_size >= run.history_bytes or path.stat().st_mtime < cutoff)
                ):
                    found.append(str(path))
        return found

    def step(self, run, name):
        _archive(Path(name))


class Checkpoints(_Locked):
    """The checkpoint of a job no longer active, in checkpoints/ and old: gzipped, its record pointed at the .gz."""
    keys = ("compress_checkpoints",)
    days = None
    title = "压缩检查点（转 .json.gz）"

    def select(self, run):
        found, cutoff = [], run.cutoff(self.days)
        for record in run.records:
            if record.get("status") in NOT_ENDED:
                continue
            path = Path(record.get("checkpoint_path") or "")
            if (
                path.suffix == ".json"
                and path.is_file()
                and path.resolve().is_relative_to(run.state / "checkpoints")
                and path.stat().st_mtime < cutoff
            ):
                found.append((record["key"], str(path)))
        return found

    def step(self, run, item):
        key, name = item
        _compress_checkpoint(run.state, key, Path(name))


class Traces(Rule):
    """The process record (traces/) of a finished task, no task runner of it alive, unchanged that long:
    gzipped under its writer's lock (trace_store.compress_trace). Kept as task records, not deleted."""
    keys = ("compress_traces",)
    days = None
    title = "压缩已结束任务的过程记录（traces/ 转 .jsonl.gz）"

    def select(self, run):
        folder = run.state / "traces"
        plain = {p.name for p in folder.glob("*.jsonl")} if folder.is_dir() else set()
        found, cutoff = [], run.cutoff(self.days)
        for record in run.records:
            key = record.get("key")
            if not key or key in run.live or record.get("status") in NOT_ENDED:
                continue
            path = trace_path(run.state, key)
            try:
                if path.name in plain and not path.is_symlink() and path.stat().st_mtime < cutoff:
                    found.append((key, str(path)))
            except OSError:
                continue  # Compressed or removed meanwhile.
        return sorted(found)

    def apply(self, run, plan):
        for key, _ in plan[self.keys[0]]:
            try:
                compress_trace(run.state, key, older_than=run.cutoff(self.days),
                               finished=lambda key=key: _finished(run.state, key))
            except OSError:
                pass  # The plain file stays readable; the next run tries again.


class SlimRecords(Rule):
    """A finished job's record that still has fields nobody reads once it ended (FINISHED_UNREAD_FIELDS): they go.
    Every task's first read of jobs/ parses each record whole: 26 MB, 0.3-0.8 s of a runner's start (S41)."""
    keys = ("slim_records",)
    title = "已结束任务记录删去不再读取的历史快照等字段"

    def select(self, run):
        return sorted((r["key"], str(job_file(run.state, r["key"]))) for r in run.records
                      if r.get("key") and r["key"] not in run.live and r.get("status")
                      and r["status"] not in NOT_ENDED
                      and any(name in r for name in FINISHED_UNREAD_FIELDS))

    def apply(self, run, plan):
        for key, _ in plan[self.keys[0]]:
            try:
                if _finished(run.state, key):
                    slim_finished_job_record(run.state, key)
            except OSError:
                pass  # Left whole; the next run tries again.


class Temporary(Rule):
    """An entry of the scratch folders with nothing in it changed or read that long, unless a process works in it
    or holds a file of it open (paths_in_use): removed."""
    keys = ("remove_temporary",)
    days = TEMPORARY_DAYS
    # proxy/shots: 代答's failed-step screenshots; main-thread/opened: which topic each butler topic_start opened
    # (app/butler/butler_topics.py), kept so the same call opens no second one; main-thread/opened-calls: which request of a
    # butler turn made a call first (core/butler_opened.py first_call), so the same call made again is not; main-thread/relays: which topic turn's outcome
    # went back to the top level (app/butler/butler_relay.py), read for the RESULT_AGE the board and snapshot look back;
    # main-thread/dispatch: the 派发卡's records and conclusion notes (app/project/dispatch_cards.py); main-thread/tracks: the
    # ledger of what the butler's tracks answered (core/track_ledger.py; their session files go sooner,
    # TrackSessions); answer-cards: the cards an answer went out on, kept until their 产物 are uploaded (app/turns/answer_cards.py);
    # stranger-replies: the day's marks of the one line a person who is not the owner got (app/panels/strangers.py);
    # event-spool: events the SDK connection took in that no start handed over (feishu/event_spool.py; a start drops
    # the ones past their REPLAY_SECONDS itself, so only what no SDK-mode start read again stays this long);
    # turn-ends: turns handed to a task runner whose end no Bridge ran yet (app/turns/detached.py end_due; the next start runs
    # or drops each, so only one of a runner that outlives this stays this long); fold-cards: the relays whose
    # 这一轮中途的汇报 closes on a click on its text, as last written (app/clicks/fold_close.py; past this only its title closes it).
    folders = ("tmp", "artifact-upload", "inbound-messages", "proxy/shots", "main-thread/opened", "main-thread/opened-calls",
               "main-thread/relays", "main-thread/dispatch", "main-thread/tracks", "answer-cards", "stranger-replies",
               "event-spool", "turn-ends", "fold-cards")
    title = "删除 tmp/、artifact-upload/、proxy/shots/ 条目"

    def select(self, run):
        found, cutoff = [], run.cutoff(self.days)
        dirs = [run.state / name for name in self.folders]
        extra = tmpdir_override()
        if extra is not None:
            shared = {Path("/"), Path("/tmp").resolve(), Path("/var/tmp").resolve(),
                      Path("/dev/shm").resolve(), Path.home().resolve()}
            if extra != (run.state / "tmp").resolve() and extra not in shared:
                dirs.append(extra)
        for folder in dirs:
            old = [p for p in sorted(folder.iterdir()) if not p.is_symlink() and _untouched_since(p, cutoff)] \
                if folder.is_dir() else []
            used = paths_in_use(folder) if old else set()  # A process's cwd or open file: still in use.
            found += [str(p) for p in old if p not in used]
        return found

    def apply(self, run, plan):
        used = {}
        for name in plan[self.keys[0]]:
            path = Path(name)
            if path.parent not in used:
                used[path.parent] = paths_in_use(path.parent)
            if path not in used[path.parent] and _untouched_since(path, run.cutoff(self.days)):
                _remove_tree(path)


class Runs(Rule):
    """The runs/ directory of a task runner that is no longer alive and has no running 长命令, unchanged that long: removed."""
    keys = ("remove_runs",)
    days = TEMPORARY_DAYS
    title = "删除已结束任务进程的 runs/ 目录"

    def select(self, run):
        cutoff = run.cutoff(self.days)
        protected = bg.active_run_dirs(run.state)
        return [str(folder) for folder, newest in run.runners[1]
                if newest < cutoff and bg.normalize_task_dir(folder) not in protected]

    def apply(self, run, plan):
        protected = bg.active_run_dirs(run.state)
        for name in plan[self.keys[0]]:
            folder = Path(name)
            if not runner_alive(folder) and bg.normalize_task_dir(folder) not in protected:
                shutil.rmtree(name, ignore_errors=True)


class ProxyBatches(Rule):
    """A 代答 batch record that ended (no state follows in BATCH_TRANSITIONS) and is unchanged that long: removed.
    Open ones stay."""
    keys = ("remove_proxy_batches",)
    days = PROXY_BATCH_DAYS

    @property
    def title(self):
        return f"删除 {self.days} 天前已结束的代答批次"

    def select(self, run):
        folder = run.state / "proxy" / "batches"
        cutoff = run.cutoff(self.days)
        if not folder.is_dir():
            return []
        return [str(p) for p in sorted(folder.glob("*.json"))
                if not p.is_symlink() and _untouched_since(p, cutoff) and _ended_batch(p)]

    def apply(self, run, plan):
        for name in plan[self.keys[0]]:
            path = Path(name)
            if _ended_batch(path) and _untouched_since(path, run.cutoff(self.days)):
                path.unlink(missing_ok=True)


class ProjectRecords(Rule):
    """A 专项's record (projects/<id>.json, core/projects.py) that ended (done or cancelled) and is unchanged that long:
    removed with its folder projects/<id>/. An active or paused one stays."""
    keys = ("remove_projects",)
    days = PROJECT_DAYS
    title = "删除已结束的专项记录（projects/）"

    def select(self, run):
        folder, cutoff = run.state / "projects", run.cutoff(self.days)
        if not folder.is_dir():
            return []
        return [str(p) for p in sorted(folder.glob("*.json"))
                if valid_id(p.stem) and not p.is_symlink() and _untouched_since(p, cutoff) and _ended_project(p)]

    def apply(self, run, plan):
        for name in plan[self.keys[0]]:
            path = Path(name)
            if valid_id(path.stem) and _ended_project(path) and _untouched_since(path, run.cutoff(self.days)):
                path.unlink(missing_ok=True)
                _remove_tree(path.parent / path.stem)


def _project_ids(state):
    """The ids of the projects with a record in ``state``/projects (a plain file, a valid id)."""
    folder = state / "projects"
    if not folder.is_dir():
        return []
    return [p.stem for p in sorted(folder.glob("*.json")) if valid_id(p.stem) and not p.is_symlink()]


class ProjectLibraries(Rule):
    """The files in a project's library (projects/<id>/library/, core/project_library.py): all of them once the project is done and
    its record unchanged PROJECT_FILES_DAYS (the index keeps their names and hashes), and the oldest ones of a library over
    PROJECT_LIMIT bytes. The item is the library's folder."""
    keys = ("purge_project_files",)
    days = PROJECT_FILES_DAYS
    title = "清理专项资料库的文件（做完 30 天后，或单个专项超过 200 MB；索引留着）"

    def _due(self, run, pid):
        folder = project_library.library_dir(run.state, pid)
        if not folder.is_dir() or folder.is_symlink():
            return ""
        record = run.state / "projects" / f"{pid}.json"
        if read_object(record).get("state") == DONE and _untouched_since(record, run.cutoff(self.days)) and project_library.used_bytes(run.state, pid):
            return "ended"
        return "big" if project_library.used_bytes(run.state, pid) > project_library.PROJECT_LIMIT else ""

    def select(self, run):
        return [str(project_library.library_dir(run.state, pid)) for pid in _project_ids(run.state) if self._due(run, pid)]

    def apply(self, run, plan):
        for name in plan[self.keys[0]]:
            pid = Path(name).parent.name
            if not valid_id(pid) or Path(name) != project_library.library_dir(run.state, pid):
                continue
            due = self._due(run, pid)
            if due == "ended":
                project_library.purge_files(run.state, pid, run.now)
            elif due == "big":
                project_library.trim(run.state, pid, now=run.now)


class ProjectMemories(Rule):
    """The entries of the memory (projects/<id>/memory.json, core/project_memory.py) of a project that has ended (done or
    cancelled), written PROJECT_MEMORY_DAYS ago or earlier, deleted ones too; the style line stays. A project at work or paused keeps
    its memory whatever its age. The item is the file."""
    keys = ("trim_project_memory",)
    days = PROJECT_MEMORY_DAYS
    title = "删除已结束专项的记忆里 180 天前的条目（memory.json）"

    def _old(self, run, pid):
        if read_object(run.state / "projects" / f"{pid}.json").get("state") not in {DONE, CANCELLED}:
            return False
        before = run.cutoff(self.days)
        return any(0 < row["at"] < before and row["kind"] != "style"
                   for row in project_memory.stored(run.state, pid))

    def select(self, run):
        return [str(project_memory.memory_path(run.state, pid)) for pid in _project_ids(run.state) if self._old(run, pid)]

    def apply(self, run, plan):
        for name in plan[self.keys[0]]:
            pid = Path(name).parent.name
            if valid_id(pid) and Path(name) == project_memory.memory_path(run.state, pid) and self._old(run, pid):
                project_memory.forget(run.state, pid, run.cutoff(self.days))


class MemoryFiles(Rule):
    """The memory's own files (core/memstore.py upkeep): memory/log.jsonl past 90 days trimmed, each decisions.jsonl
    compacted (a void decision past 30 days gone), memory/topics.json made again from the topic directories, 待审核 left
    open 14 days closed as expired. Not in the plan or the dry run."""

    def apply(self, run, plan):
        try:
            memstore.upkeep(run.state, now=run.now)
        except OSError:
            pass


class TrackSessions(Rule):
    """The Claude session file of a track of the butler (core/butler_tracks.py) whose turn ended TRACK_SESSION_DAYS
    ago: removed. The track forks the butler's session on every request, so each leaves a transcript of its own
    (the pointer to it is cleared when the turn ends, app/butler/butler_tracks.py release_pointer); the ledger record
    (main-thread/tracks/<job key>.json) names it by ``session_id``. Only a file of that name under the projects store
    of CLAUDE_CONFIG_DIR (default ~/.claude) is touched, and not one changed or read since the cutoff."""
    keys = ("remove_track_sessions",)
    days = TRACK_SESSION_DAYS
    title = "删除管家同时在做的几件事用过的 Claude 会话文件"
    SESSION = re.compile(r"[0-9a-fA-F-]{8,64}")

    @staticmethod
    def projects():
        home = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
        return (Path(home).expanduser() if home else Path.home() / ".claude") / "projects"

    def select(self, run):
        found, cutoff = [], run.cutoff(self.days)
        folder = run.state / "main-thread" / "tracks"
        root = self.projects()
        if not folder.is_dir() or not root.is_dir():
            return found
        for ledger in sorted(folder.glob("*.json")):
            record = read_object(ledger)
            session = record.get("session_id")
            if not (isinstance(session, str) and self.SESSION.fullmatch(session)
                    and float(record.get("ended_at") or 0) < cutoff):
                continue
            for project in sorted(root.iterdir()):
                transcript = project / f"{session}.jsonl"
                if project.is_dir() and not project.is_symlink() and transcript.is_file() and not transcript.is_symlink() \
                        and _untouched_since(transcript, cutoff):
                    found.append(str(transcript))
        return found

    def apply(self, run, plan):
        for name in plan[self.keys[0]]:
            path = Path(name)
            if path.suffix == ".jsonl" and not path.is_symlink() and _untouched_since(path, run.cutoff(self.days)):
                path.unlink(missing_ok=True)


class Journals(Rule):
    """A store's journal (core/store.py) over JOURNAL_BYTES starts again: each store lists its directory once,
    then reads the new one. Not in the plan or the dry run."""

    def apply(self, run, plan):
        for name in JOURNALED:
            journal = run.state / name / JOURNAL
            try:
                if journal.stat().st_size > JOURNAL_BYTES:
                    journal.unlink()
            except OSError:
                pass


class Locks(Rule):
    """A lock file in LOCK_DIRS whose record is gone or unchanged that long: removed once no one holds it
    (locks.remove_unused_lock); the next write makes it again. With COVEY_LOCK_ROOT nothing: the locks are in that
    directory, which is never cleaned while writers run (docs/runtime-locks.md), and the .locks/ files left from before
    are neither used nor removed by remove_unused_lock; listing them cost ~17,000 reads of the cloud disk a day and the
    log said they went (T1136). After ``apply`` the plan names only the ones removed."""
    keys = ("remove_locks",)
    days = TEMPORARY_DAYS

    def select(self, run):
        if runtime_locks_enabled():
            return []
        found, cutoff = [], run.cutoff(self.days)
        for name in LOCK_DIRS:
            locks = run.state / name / ".locks"
            for lock in sorted(locks.glob("*.lock")) if locks.is_dir() else []:
                record = run.state / name / lock.name.removesuffix(".lock")
                try:
                    changed = record.stat().st_mtime
                except FileNotFoundError:
                    changed = 0
                if changed < cutoff:
                    found.append(str(record))
        return found

    def apply(self, run, plan):
        plan[self.keys[0]] = [name for name in plan[self.keys[0]] if remove_unused_lock(Path(name))]

    def report(self, out, plan):
        if runtime_locks_enabled():
            return ["删除锁文件：不扫（开着本机运行锁 COVEY_LOCK_ROOT，锁在那个目录里；状态目录 .locks/ 里以前的空文件不再用，也不删）"]
        by_dir = {}
        for name in plan["remove_locks"]:
            by_dir[Path(name).parent.name] = by_dir.get(Path(name).parent.name, 0) + 1
        return [f"删除锁文件：{len(plan['remove_locks'])} 个（.locks/ 里的空文件；"
                + "，".join(f"{k} {v}" for k, v in sorted(by_dir.items())) + "）"]


class Diffs(Rule):
    """job-diffs/ folders to remove: older than ``days``, then the oldest uploaded ones while over DIFF_BYTES; never
    one changed in the last day."""
    keys = ("remove_diffs",)
    days = DIFF_DAYS

    def select(self, run):
        remove, rows = [], []
        folder = run.state / "job-diffs"
        for job in sorted(folder.iterdir()) if folder.is_dir() else []:
            if job.is_symlink() or not job.is_dir():
                continue
            files = [p for p in job.iterdir() if p.is_file() and not p.is_symlink()]
            changed = max((p.stat().st_mtime for p in files), default=job.stat().st_mtime)
            rows.append((changed, sum(p.stat().st_size for p in files), job))
        total = sum(row[1] for row in rows)
        for changed, size, job in sorted(rows, key=lambda row: row[0]):
            if changed < run.now - DAY and (changed < run.cutoff(self.days)
                                            or total > DIFF_BYTES and diff_uploaded(run.state, job)):
                remove.append(str(job))
                total -= size
        return remove

    def apply(self, run, plan):
        for name in plan["remove_diffs"]:
            shutil.rmtree(name, ignore_errors=True)

    def report(self, out, plan):
        state = out.state
        lines = [f"删除 job-diffs/：{len(plan['remove_diffs'])} 个，共 {mib(sum(tree_bytes(n) for n in plan['remove_diffs']))}"
                 f"（现有 {mib(tree_bytes(state / 'job-diffs'))}，上限 {mib(DIFF_BYTES)}）"]
        for name in plan["remove_diffs"]:
            uploaded = "云空间上传已确认" if diff_uploaded(state, Path(name)) else f"上传未确认，满 {self.days} 天"
            lines.append(f"  {out.rel(name)} {mib(tree_bytes(name))} {out.changed(name):.1f} 天未改动 {uploaded}")
        return lines


class Backups(Rule):
    """backups/ past the newest BACKUP_KEEP or BACKUP_BYTES, and what an interrupted backup left a day ago
    (``old_backups``). ``maintain`` removes them after the run's own backup."""
    keys = ("remove_backups",)

    def select(self, run):
        return old_backups(run.state, now=run.now)

    def report(self, out, plan):
        state = out.state
        files = [p for p in backup_paths(state) if os.path.isfile(p) and not os.path.islink(p)]
        previous = next(((base, size) for base, size, complete, _ in backup_sets(state) if complete), None)
        removed = old_backups(state, now=out.now, incoming=previous[1] if previous else 0)
        return [f"备份：{len(files)} 个文件，未压缩 {mib(sum(tree_bytes(p) for p in files))}"
                + (f"；上一份 {previous[0]} 共 {mib(previous[1])}" if previous else ""),
                f"  备份后删除旧备份 {len(removed)} 份（按上一份的大小估算新备份）："
                + "".join(f"\n    {out.rel(n)} "
                          f"{mib(sum(tree_bytes(p) for p in Path(n).parent.glob(Path(n).name.split('.', 1)[0] + '.*')))}"
                          for n in removed)]


class Stale(Rule):
    """Waiting jobs and pending questions with no activity that long (``stale_records``): the Bridge's stale closer
    (app/stale.py, ``close_stale``) closes them with a note on their cards; offline they are only listed."""
    keys = ("stale_jobs", "stale_questions", "stale_since", "stale_undelivered")
    days = STALE_DAYS

    def select(self, run):
        stale = stale_records(run.state, run.records, run.live, run.now, days=self.days)
        return stale["jobs"], stale["questions"], stale["since"], stale["undelivered"]

    def report(self, out, plan):
        state = out.state
        lines = [f"陈旧关闭（Bridge 执行时逐条再核对，已登记或任务进程在跑的跳过；离线 --apply 不关闭）："
                 f"问题 {len(plan['stale_questions'])} 个，"
                 f"任务 {len(plan['stale_jobs'])} 个"]
        lines += stale_lines(state, plan, out.now)
        folder = state / "questions"
        unconfirmed = [q for _, q in directory_store(folder).query(status="uncertain")] if folder.is_dir() else []
        lines.append(f"不关闭：送达未确认的问题 {len(unconfirmed)} 个（卡片保留“核查已保存回答并继续”）"
                     + "".join(f"\n  问题 {q.get('token')} 任务 #{q.get('job_id')}" for q in unconfirmed))
        return lines


class ArchiveJobs(Rule):
    """按月归档 (core/job_archive.py), only with COVEY_ARCHIVE_DAYS set: the records of jobs that ended that many days ago or
    more, with their process records, into jobs/archive/<YYYY-MM>/ and traces/archive/<YYYY-MM>/ (job_archive.select says
    which stay). The cleanup takes them again from the records as they are then, BATCH at most a run, each under its lock
    with its job checked again; a run of the cleanup after this rule's compression of traces gzips them before they go."""
    keys = ("archive_jobs",)
    title = "按月归档已结束很久的任务记录（jobs/archive/、traces/archive/）"

    @staticmethod
    def due(run, records):
        days = job_archive.days()
        if days is None:
            return []
        try:
            pinned = topic_pins.all_pinned(run.state, strict=True)
        except Unreadable:
            return []
        # A topic the web page fetched back (取回) is drawn FETCH_DAYS as a pinned one is: its newest turns stay as theirs do.
        kept = {*pinned, *web_sync.fetched(run.state, run.now)}
        folder = run.state / "questions"
        questions = [row for _, row in directory_store(folder).query()] if folder.is_dir() else []
        return job_archive.select(records, run.live, run.now, days, questions, pinned=kept)

    def select(self, run):
        return self.due(run, run.records)

    def apply(self, run, plan):
        days = job_archive.days()
        if days is None or not plan[self.keys[0]]:
            return
        due = dict(self.due(run, run.records))  # The records as they are now: a topic that came back keeps its turns.
        cutoff, moved = run.cutoff(days), 0
        for key, month in plan[self.keys[0]][:job_archive.BATCH]:
            if due.get(key) != month:
                continue

            def still(record, key=key):
                return (job_archive.changed_at(record) or run.now) < cutoff and _finished(run.state, key)
            try:
                moved += job_archive.archive_one(run.state, job_file(run.state, key).name, month, still)
            except OSError:
                continue  # Left where it was; the next run looks again.
        plan["archived"] = moved

    def names(self, plan):
        return [key for key, _ in plan[self.keys[0]]]

    def report(self, out, plan):
        items, days = plan[self.keys[0]], job_archive.days()
        months: dict = {}
        for _, month in items:
            months[month] = months.get(month, 0) + 1
        folder = out.state / "jobs"
        hot = directory_store(folder).count() if folder.is_dir() else 0
        lines = [f"{self.title}：已结束超过 {days} 天的 {len(items)} 条（每次维护最多 {job_archive.BATCH} 条）；"
                 f"jobs/ 现有 {hot} 条，挪完剩 {hot - len(items)} 条；已归档 {job_archive.archived_count(out.state)} 条"]
        if months:
            lines.append("  按月：" + "，".join(f"{month} {count}" for month, count in sorted(months.items())))
        lines += [f"  {key}（{month}）" for key, month in items[:20]] + (["  …"] if len(items) > 20 else [])
        return lines


def _worktree_gitdir(path: Path) -> Path | None:
    """Resolve the linked worktree's gitdir under ``<main>/.git/worktrees/<name>``; None if not a valid linked worktree."""
    try:
        if not (path.is_dir() and not path.is_symlink()):
            return None
        dot_git = path / ".git"
        if not (dot_git.is_file() and not dot_git.is_symlink()):
            return None
        with dot_git.open("r", encoding="utf-8", errors="replace") as handle:
            text = handle.read(1024).strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    raw = text.splitlines()[0][len("gitdir:"):].strip()
    if not raw:
        return None
    target = Path(raw)
    if not target.is_absolute():
        target = path / target
    try:
        resolved = target.resolve()
    except OSError:
        return None
    if resolved.parent.name != "worktrees" or resolved.parent.parent.name != ".git":
        return None
    main_repo = resolved.parent.parent.parent
    if not (resolved.is_dir() and main_repo.is_dir() and main_repo != path.resolve()):
        return None
    return resolved


def _git_env() -> dict[str, str]:
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def _worktree_clean_and_merged(path: Path) -> bool:
    """True only when ``path`` is an unlocked linked worktree with no uncommitted changes and HEAD merged into trunk."""
    gitdir = _worktree_gitdir(path)
    if gitdir is None or (gitdir / "locked").exists():
        return False
    env = _git_env()
    try:
        status = subprocess.run(["git", "-C", str(path), "status", "--porcelain"],
                                capture_output=True, text=True, timeout=_WORKTREE_GIT_TIMEOUT, check=False, env=env)
        if status.returncode != 0 or any(line.strip() for line in status.stdout.splitlines()):
            return False
        head = subprocess.run(["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"],
                              capture_output=True, text=True, timeout=_WORKTREE_GIT_TIMEOUT, check=False, env=env)
        if head.returncode != 0:
            return False
        branch = head.stdout.strip()
        refs = list(_TRUNK_REFS)
        found_ref = False
        for ref in refs:
            if ref == branch:
                continue
            verify = subprocess.run(["git", "-C", str(path), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
                                    capture_output=True, text=True, timeout=_WORKTREE_GIT_TIMEOUT, check=False, env=env)
            if verify.returncode != 0:
                continue
            found_ref = True
            merged = subprocess.run(["git", "-C", str(path), "merge-base", "--is-ancestor", "HEAD", ref],
                                    capture_output=True, text=True, timeout=_WORKTREE_GIT_TIMEOUT, check=False, env=env)
            if merged.returncode == 0:
                return True
        if not found_ref:
            main_repo = gitdir.parent.parent.parent
            main_head = subprocess.run(["git", "-C", str(main_repo), "symbolic-ref", "--short", "HEAD"],
                                       capture_output=True, text=True, timeout=_WORKTREE_GIT_TIMEOUT, check=False,
                                       env=env)
            target = main_head.stdout.strip() if main_head.returncode == 0 else ""
            if target and target != branch and not target.startswith(("topic/", "bridge/")):
                merged = subprocess.run(["git", "-C", str(path), "merge-base", "--is-ancestor", "HEAD", target],
                                        capture_output=True, text=True, timeout=_WORKTREE_GIT_TIMEOUT, check=False,
                                        env=env)
                return merged.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
    return False


def _busy_bg_topics(state: Path) -> set[str]:
    """Topics with at least one active, unseen background command."""
    topics: set[str] = set()
    for record in bg.all_topic_records(state):
        if any(item.state == bg.STATE_RUNNING and not item.seen and not item.stopped for item in record.items):
            topics.add(record.topic_id)
    return topics


def _pending_revisit_topics(state: Path) -> set[str]:
    """Topics with a pending scheduled revisit."""
    folder = state / "revisits"
    if not folder.is_dir():
        return set()
    topics: set[str] = set()
    try:
        entries = list(folder.glob("*.json"))
    except OSError:
        return topics
    for entry in entries:
        data = read_object(entry)
        if data.get("state") == "pending" and isinstance(data.get("topic_id"), str) and data["topic_id"]:
            topics.add(data["topic_id"])
    return topics


def _archived_topic_records(state: Path) -> dict[str, list[dict]]:
    """Archived job metadata grouped by topic_id from ``jobs/archive/<YYYY-MM>/.manifest.jsonl``."""
    root = job_archive.folder(state)
    if not root.is_dir():
        return {}
    by_name: dict[str, tuple[str, dict]] = {}
    try:
        months = sorted(entry.name for entry in os.scandir(root)
                        if job_archive.MONTH.fullmatch(entry.name) and entry.is_dir())
    except OSError:
        return {}
    for month in months:
        manifest = root / month / job_archive.MANIFEST
        try:
            lines = manifest.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            name = row.get("name")
            if not isinstance(name, str):
                continue
            op = row.get("op")
            if op == "in" and isinstance(row.get("fields"), dict):
                by_name[name] = (month, row["fields"])
            elif op == "out" and by_name.get(name, ("",))[0] == month:
                by_name.pop(name, None)
    by_topic: dict[str, list[dict]] = {}
    for name, (_, fields) in by_name.items():
        tid = fields.get("topic_id")
        if isinstance(tid, str) and tid:
            by_topic.setdefault(tid, []).append({**fields, "key": name.removesuffix(".json")})
    return by_topic


def _topic_ended_for_worktree(state: Path, topics: list[str], id8: str, now: float,
                              live_keys: set, busy_bg: set[str], pending_revisits: set[str],
                              archived_by_topic: dict[str, list[dict]]) -> bool:
    ids = [name for name in topics if name.startswith(id8)] if id8 else []
    if len(ids) != 1:
        return False
    tid = ids[0]
    if tid in busy_bg or tid in pending_revisits:
        return False
    try:
        records = list(topic_job_records(state, tid))
    except (OSError, ValueError):
        return False
    records.extend(archived_by_topic.get(tid, ()))
    if not records:
        return False
    newest = None
    for record in records:
        if str(record.get("status") or "") not in ENDED or record.get("key") in live_keys:
            return False
        raw_stamp = record.get("updated_at")
        if not raw_stamp:
            raw_stamp = record.get("created_at")
        stamp = epoch_seconds(raw_stamp)
        if stamp is None:
            return False
        if newest is None or stamp > newest:
            newest = stamp
    return newest is not None and now - newest > WORKTREE_DAYS * DAY


def _worktrees_dir_for(state: Path) -> Path | None:
    override = worktree_root_override()
    if override is not None:
        return override
    data_dir = data_home_for(state)
    return (data_dir / "worktrees") if data_dir is not None else None


def _worktree_id8_under(root: Path, target: Path) -> str:
    """Return the 8-hex topic id if ``target`` is a direct or T<no>-<id8>/<repo> non-symlink entry under ``root``."""
    try:
        rel = target.relative_to(root)
    except ValueError:
        return ""
    if len(rel.parts) == 1:
        name = rel.parts[0]
        if name.startswith(".") or name == "_read" or (root / name).is_symlink():
            return ""
        match = _WORKTREE_OLD_LAYOUT.fullmatch(name)
        return match[1] if match else ""
    if len(rel.parts) == 2:
        parent_name, child_name = rel.parts
        if parent_name.startswith(".") or parent_name == "_read":
            return ""
        if (root / parent_name).is_symlink() or (root / parent_name / child_name).is_symlink():
            return ""
        match = _WORKTREE_NEW_LAYOUT.fullmatch(parent_name)
        return match[2] if match else ""
    return ""


class Worktrees(Rule):
    """Clean topic worktrees under ``worktree_root()`` whose topic ended over WORKTREE_DAYS ago, with no active
    runner, bg command, pending revisit, open process, uncommitted changes, lock or unmerged commits."""
    keys = ("remove_worktrees",)
    days = WORKTREE_DAYS
    title = "清理已结束话题且干净已合入的历史 worktree"

    def select(self, run):
        root = _worktrees_dir_for(run.state)
        topics_dir = run.state / "topics"
        if root is None or not root.is_dir() or not topics_dir.is_dir():
            return []
        root = root.resolve()
        try:
            topics = os.listdir(topics_dir)
            top = sorted(os.scandir(root), key=lambda entry: entry.name)
        except OSError:
            return []
        candidates: list[tuple[Path, str]] = []
        for first in top:
            if len(candidates) >= _WORKTREE_SCAN_LIMIT:
                break
            if first.name.startswith(".") or first.name == "_read":
                continue
            try:
                if not first.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            path = Path(first.path)
            if _worktree_gitdir(path) is not None:
                match = _WORKTREE_OLD_LAYOUT.fullmatch(first.name)
                if match:
                    candidates.append((path, match[1]))
                continue
            match = _WORKTREE_NEW_LAYOUT.fullmatch(first.name)
            if not match:
                continue
            try:
                second = sorted(os.scandir(path), key=lambda entry: entry.name)
            except OSError:
                continue
            for entry in second:
                if len(candidates) >= _WORKTREE_SCAN_LIMIT:
                    break
                ep = Path(entry.path)
                if _worktree_gitdir(ep) is not None:
                    candidates.append((ep, match[2]))
        if not candidates:
            return []
        used = paths_in_use(root)
        busy_bg = _busy_bg_topics(run.state)
        pending_revisits = _pending_revisit_topics(run.state)
        archived_by_topic = _archived_topic_records(run.state)
        found = []
        for wt, id8 in candidates:
            if wt in used or wt.parent in used:
                continue
            if (_topic_ended_for_worktree(run.state, topics, id8, run.now, run.live, busy_bg, pending_revisits,
                                          archived_by_topic)
                    and _worktree_clean_and_merged(wt)):
                found.append(str(wt))
        return found

    def apply(self, run, plan):
        items = plan.get(self.keys[0]) or []
        if not items:
            return
        root = _worktrees_dir_for(run.state)
        topics_dir = run.state / "topics"
        if root is None or not root.is_dir() or not topics_dir.is_dir():
            plan[self.keys[0]] = []
            return
        root = root.resolve()
        try:
            topics = os.listdir(topics_dir)
        except OSError:
            plan[self.keys[0]] = []
            return
        used = paths_in_use(root)
        busy_bg = _busy_bg_topics(run.state)
        pending_revisits = _pending_revisit_topics(run.state)
        archived_by_topic = _archived_topic_records(run.state)
        env = _git_env()
        pruned_mains: set[Path] = set()
        removed: list[str] = []
        for raw in items:
            wt = Path(raw)
            id8 = _worktree_id8_under(root, wt)
            if not id8 or wt in used or wt.parent in used:
                continue
            if not _topic_ended_for_worktree(run.state, topics, id8, run.now, run.live, busy_bg, pending_revisits,
                                             archived_by_topic):
                continue
            gitdir = _worktree_gitdir(wt)
            if gitdir is None or not _worktree_clean_and_merged(wt):
                continue
            main_repo = gitdir.parent.parent.parent
            try:
                res = subprocess.run(["git", "-C", str(main_repo), "worktree", "remove", str(wt)],
                                     capture_output=True, text=True, timeout=20, check=False, env=env)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if res.returncode == 0:
                removed.append(str(wt))
                pruned_mains.add(main_repo)
                parent = wt.parent
                if parent != root and parent.is_dir():
                    try:
                        if not any(parent.iterdir()):
                            parent.rmdir()
                    except OSError:
                        pass
        for main_repo in pruned_mains:
            try:
                subprocess.run(["git", "-C", str(main_repo), "worktree", "prune"],
                               capture_output=True, timeout=20, check=False, env=env)
            except (OSError, subprocess.TimeoutExpired):
                pass
        plan[self.keys[0]] = removed


def _service_roots_for(data_dir: Path) -> list[Path]:
    roots = [data_dir / "bridge-services"]
    if cenv.has("COVEY_SERVICE_ROOT"):
        configured = service_root().expanduser().resolve()
        if configured not in {r.resolve() for r in roots}:
            roots.append(configured)
    return roots


def _extract_release_names(text: str, releases_dir: Path, allow_generic: bool = True) -> set[str]:
    """Extract release directory names referenced under ``releases_dir`` (or generic ``/releases/`` when allowed)."""
    found: set[str] = set()
    if not text:
        return found
    resolved_dir = releases_dir.resolve()
    needles = [str(resolved_dir).rstrip("/") + "/"]
    raw_marker = str(releases_dir).rstrip("/") + "/"
    if raw_marker not in needles:
        needles.append(raw_marker)
    if allow_generic:
        needles.append("/releases/")
    for needle in needles:
        if needle not in text:
            continue
        for tail in text.split(needle)[1:]:
            head = tail.split("/", 1)[0].split()[0].strip("'\",;)]}")
            if head and head not in {".", ".."}:
                found.add(head)
    # Handle symlinked paths pointing into releases_dir when text is a single path token.
    stripped = text.strip().strip("'\"")
    if stripped.startswith("/") and "\n" not in stripped and " " not in stripped:
        try:
            resolved = Path(stripped).resolve()
            if resolved.is_relative_to(resolved_dir) and resolved != resolved_dir:
                found.add(resolved.relative_to(resolved_dir).parts[0])
        except (OSError, ValueError):
            pass
    return found


def _boot_release_names(releases_dir: Path, data_dir: Path, svc_roots: list[Path]) -> set[str]:
    """Release names referenced by boot-installation.json, boot.json, systemd units, launchd plists or cron lines."""
    protected: set[str] = set()
    data_resolved = data_dir.resolve()
    svc_resolved = {r.resolve() for r in svc_roots}
    boot_configs: list[tuple[Path, bool]] = []
    for svc in svc_roots:
        receipt = read_object(svc / "boot-installation.json")
        if not receipt:
            continue
        for key in ("line", "hook"):
            value = receipt.get(key)
            if isinstance(value, str):
                protected.update(_extract_release_names(value, releases_dir, allow_generic=True))
        cfg_path = receipt.get("config")
        if isinstance(cfg_path, str) and cfg_path.strip():
            boot_configs.append((Path(cfg_path).expanduser(), True))
        for file_key in ("unit", "plist"):
            unit_path = receipt.get(file_key)
            if isinstance(unit_path, str) and unit_path.strip():
                try:
                    content = Path(unit_path).expanduser().read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                protected.update(_extract_release_names(content, releases_dir, allow_generic=True))
    home = Path.home()
    for rel in _BOOT_CONFIG_RELS:
        boot_configs.append((home / rel, False))
    seen_configs: set[Path] = set()
    for cfg_path, from_receipt in boot_configs:
        try:
            resolved_cfg = cfg_path.resolve()
        except OSError:
            continue
        if resolved_cfg in seen_configs or not resolved_cfg.is_file():
            continue
        seen_configs.add(resolved_cfg)
        cfg = read_object(resolved_cfg)
        if not cfg:
            continue
        allow_generic = from_receipt
        root_value = cfg.get("root")
        if not allow_generic and isinstance(root_value, str) and root_value.strip():
            try:
                cfg_root = Path(root_value).expanduser().resolve()
                allow_generic = cfg_root in svc_resolved or cfg_root.is_relative_to(data_resolved)
            except (OSError, ValueError):
                allow_generic = False
        cmd = cfg.get("command")
        if isinstance(cmd, list):
            for arg in cmd:
                if isinstance(arg, str):
                    protected.update(_extract_release_names(arg, releases_dir, allow_generic=allow_generic))
        elif isinstance(cmd, str):
            protected.update(_extract_release_names(cmd, releases_dir, allow_generic=allow_generic))
        hook = cfg.get("hook")
        if isinstance(hook, str):
            protected.update(_extract_release_names(hook, releases_dir, allow_generic=allow_generic))
    return protected


def _live_release_names(releases_dir: Path, data_dir: Path) -> set[str]:
    """Every release directory name currently referenced by code, install.json, service manifests, deploy.lock,
    boot configuration or live processes of this user."""
    protected: set[str] = set()
    svc_roots = _service_roots_for(data_dir)
    install_file = data_dir / "install.json"
    if install_file.is_file():
        install_data = read_object(install_file)
        for value in install_data.values():
            if isinstance(value, str):
                protected.update(_extract_release_names(value, releases_dir, allow_generic=True))
    for svc in svc_roots:
        services_dir = svc / "services"
        if services_dir.is_dir():
            try:
                manifest_files = sorted(services_dir.glob("*.json"))
            except OSError:
                manifest_files = []
            for mf in manifest_files:
                manifest = read_object(mf)
                cmd = manifest.get("command")
                if isinstance(cmd, list):
                    for arg in cmd:
                        if isinstance(arg, str):
                            protected.update(_extract_release_names(arg, releases_dir, allow_generic=True))
        lock_file = svc / "deploy.lock"
        if lock_file.is_file():
            lock_data = read_object(lock_file)
            rel_id = str(lock_data.get("release_id") or "").strip()
            if rel_id and "/" not in rel_id and rel_id not in {".", ".."}:
                protected.add(rel_id)
    protected.update(_boot_release_names(releases_dir, data_dir, svc_roots))
    protected.update(_extract_release_names(str(Path(__file__).resolve()), releases_dir, allow_generic=False))
    for used_path in paths_in_use(releases_dir):
        protected.add(used_path.name)
    if Path("/proc").is_dir():
        uid = os.getuid()
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            proc = Path("/proc") / entry
            try:
                if proc.stat().st_uid != uid:
                    continue
            except OSError:
                continue
            try:
                cwd = os.readlink(proc / "cwd")
                protected.update(_extract_release_names(cwd, releases_dir, allow_generic=False))
            except OSError:
                pass
            try:
                raw_args = (proc / "cmdline").read_bytes().split(b"\x00")
            except OSError:
                continue
            for raw_arg in raw_args:
                if not raw_arg:
                    continue
                arg = raw_arg.decode("utf-8", "ignore")
                protected.update(_extract_release_names(arg, releases_dir, allow_generic=False))
                _, sep, rhs = arg.partition("=")
                if sep and rhs:
                    protected.update(_extract_release_names(rhs, releases_dir, allow_generic=False))
    return protected


def _release_mtime(folder: Path) -> float:
    try:
        stamp = folder.stat().st_mtime
    except OSError:
        return 0.0
    manifest = folder / "RELEASE_MANIFEST"
    try:
        if manifest.is_file() and not manifest.is_symlink():
            stamp = max(stamp, manifest.stat().st_mtime)
    except OSError:
        pass
    return stamp


class Releases(Rule):
    """Unreferenced historic releases under ``<data_home>/releases/`` past the newest KEEP_RELEASES rollback copies.
    Never removes any release referenced by running processes, install.json, service manifests, boot.json or
    deploy.lock, nor releases modified within RELEASE_GRACE_SECONDS."""
    keys = ("remove_releases",)
    title = f"清理未引用且超出最近 {KEEP_RELEASES} 个回滚版的旧 releases/"

    def select(self, run):
        data_dir = data_home_for(run.state)
        if data_dir is None:
            return []
        folder = data_dir / "releases"
        if not folder.is_dir():
            return []
        entries = [p for p in folder.iterdir()
                   if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")]
        protected = _live_release_names(folder, data_dir)
        if not (protected & {p.name for p in entries}):
            return []
        grace_cutoff = run.now - RELEASE_GRACE_SECONDS
        unused = sorted(
            (p for p in entries if p.name not in protected and _release_mtime(p) <= grace_cutoff),
            key=_release_mtime,
            reverse=True,
        )
        return [str(p) for p in unused[KEEP_RELEASES:]]

    def apply(self, run, plan):
        items = plan.get(self.keys[0]) or []
        if not items:
            return
        data_dir = data_home_for(run.state)
        if data_dir is None:
            plan[self.keys[0]] = []
            return
        folder = data_dir / "releases"
        if not folder.is_dir():
            plan[self.keys[0]] = []
            return
        entries = [p for p in folder.iterdir()
                   if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")]
        protected = _live_release_names(folder, data_dir)
        if not (protected & {p.name for p in entries}):
            plan[self.keys[0]] = []
            return
        grace_cutoff = run.now - RELEASE_GRACE_SECONDS
        unused = sorted(
            (p for p in entries if p.name not in protected and _release_mtime(p) <= grace_cutoff),
            key=_release_mtime,
            reverse=True,
        )
        keep_rollback = {p.name for p in unused[:KEEP_RELEASES]}
        folder_resolved = folder.resolve()
        removed: list[str] = []
        for raw in items:
            target = Path(raw)
            if (target.is_dir() and not target.is_symlink() and target.parent.resolve() == folder_resolved
                    and target.name not in protected and target.name not in keep_rollback
                    and _release_mtime(target) <= grace_cutoff):
                _remove_tree(target)
                removed.append(str(target))
        plan[self.keys[0]] = removed


def _locked_deploy_dirs(data_dir: Path) -> set[Path]:
    locked: set[Path] = set()
    for svc in _service_roots_for(data_dir):
        lock_file = svc / "deploy.lock"
        if not lock_file.is_file():
            continue
        raw = str(read_object(lock_file).get("run_dir") or "").strip()
        if raw:
            try:
                locked.add(Path(raw).expanduser().resolve())
            except OSError:
                pass
    return locked


class DeployRuns(Rule):
    """Old deployment log directories under ``<data_home>/deploy-runs/`` past DEPLOY_RUN_DAYS."""
    keys = ("remove_deploy_runs",)
    days = DEPLOY_RUN_DAYS
    title = f"清理超过 {DEPLOY_RUN_DAYS} 天的旧 deploy-runs/ 日志"

    def select(self, run):
        data_dir = data_home_for(run.state)
        if data_dir is None:
            return []
        folder = data_dir / "deploy-runs"
        if not folder.is_dir():
            return []
        folder = folder.resolve()
        cutoff = run.cutoff(self.days)
        locked = _locked_deploy_dirs(data_dir)
        old = [p for p in sorted(folder.iterdir())
               if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")
               and p.resolve() not in locked and _untouched_since(p, cutoff)]
        used = (paths_in_use(folder) | paths_in_commands(old)) if old else set()
        return [str(p) for p in old if p not in used]

    def apply(self, run, plan):
        items = plan.get(self.keys[0]) or []
        if not items:
            return
        data_dir = data_home_for(run.state)
        if data_dir is None:
            plan[self.keys[0]] = []
            return
        folder = data_dir / "deploy-runs"
        if not folder.is_dir():
            plan[self.keys[0]] = []
            return
        folder = folder.resolve()
        locked = _locked_deploy_dirs(data_dir)
        targets = [Path(raw) for raw in items]
        used = paths_in_use(folder) | paths_in_commands(targets)
        cutoff = run.cutoff(self.days)
        removed: list[str] = []
        for target in targets:
            if (target.is_dir() and not target.is_symlink() and target.parent.resolve() == folder
                    and target.resolve() not in locked and target not in used and _untouched_since(target, cutoff)):
                _remove_tree(target)
                removed.append(str(target))
        plan[self.keys[0]] = removed


HISTORY, CHECKPOINTS, TRACES, SLIM_RECORDS = History(), Checkpoints(), Traces(), SlimRecords()
TEMPORARY, RUNS_DIRS, PROXY_BATCHES, JOURNALS = Temporary(), Runs(), ProxyBatches(), Journals()
LOCKS, DIFFS, BACKUPS, STALE = Locks(), Diffs(), Backups(), Stale()
TRACK_SESSIONS, PROJECT_RECORDS = TrackSessions(), ProjectRecords()
PROJECT_LIBRARIES, PROJECT_MEMORIES, MEMORY_FILES = ProjectLibraries(), ProjectMemories(), MemoryFiles()
ARCHIVE_JOBS = ArchiveJobs()
WORKTREES, RELEASES, DEPLOY_RUNS = Worktrees(), Releases(), DeployRuns()


# Every rule, in the order of the plan's keys (then "backup", the run's own, named by maintain).
RULES = (HISTORY, CHECKPOINTS, TRACES, SLIM_RECORDS, TEMPORARY, RUNS_DIRS, PROXY_BATCHES, LOCKS, DIFFS,
         BACKUPS, STALE, JOURNALS, TRACK_SESSIONS, PROJECT_RECORDS, PROJECT_LIBRARIES, PROJECT_MEMORIES,
         MEMORY_FILES, ARCHIVE_JOBS, WORKTREES, RELEASES, DEPLOY_RUNS)


# The order the cleanup carries them out in. LOCKED first: each step under LOCK, only while no job is registered.
# Then FREE, outside LOCK: nothing a job uses, and each item is checked again (a runner alive, a finished job, a
# process in a folder, a lock held, an age), so they go ahead whether jobs run or not. They used to wait for a moment
# with no job at all, which a day of long tasks never has: from 11-25 to 12-01 none came, and runs/ grew to 5,000
# directories (T1138). Old backups go in maintain, stale records in close_stale.
LOCKED = (HISTORY, CHECKPOINTS)
FREE = (TRACK_SESSIONS, TEMPORARY, RUNS_DIRS, PROXY_BATCHES, PROJECT_LIBRARIES, PROJECT_MEMORIES, PROJECT_RECORDS, TRACES,
        SLIM_RECORDS, JOURNALS, MEMORY_FILES, LOCKS, DIFFS, ARCHIVE_JOBS, WORKTREES, RELEASES, DEPLOY_RUNS)
CLEANUP = LOCKED + FREE


# The plan's keys of what a cleanup removed, in RULES' order: maintenance_loop logs how many of each.
REMOVALS = tuple(key for rule in RULES for key in rule.keys if key.startswith("remove_"))
# The order --dry-run lists them in.
DRY_RUN = (BACKUPS, HISTORY, CHECKPOINTS, TRACES, SLIM_RECORDS, TEMPORARY, TRACK_SESSIONS, PROXY_BATCHES, PROJECT_LIBRARIES,
           PROJECT_MEMORIES, PROJECT_RECORDS,
           RUNS_DIRS, LOCKS, DIFFS, STALE, ARCHIVE_JOBS, WORKTREES, RELEASES, DEPLOY_RUNS)
