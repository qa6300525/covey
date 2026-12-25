"""The daily backup of a state directory: what it holds, writing and verifying one, restoring it, and which old ones go.

A backup copies with no lock held (core/maintenance.py says why that is safe); ``back_up`` is today's alone,
jobs running or not. A SQLite database goes in as a consistent copy (its backup API), never as its file and WAL read
one after the other; the record stores' caches go in not at all (``CACHE_DBS``), nor does a key file."""

from __future__ import annotations

import hashlib
import io
import os
import sqlite3
import stat
import tarfile
import tempfile
import time
from contextlib import closing
from pathlib import Path

from covey.core import search_index, sqlite_cache, web_backup
from covey.core.state import DAY, read_json, read_object, write_json


BACKUP_KEEP = 7


BACKUP_BYTES = 400 * 1024 * 1024  # The newest backup is kept whatever its size.


BACKUP_DIRS = {
    "topics",
    "jobs",
    "checkpoints",
    "browse-cards",
    "artifact-deliveries",
    "questions",
    "held-notes",  # The notes kept while several questions wait: they go with the answer (questions/ is backed up).
    "interaction-deliveries",
    "result-files",
    "model-settings",
    "verified-results",
    "native-session-guards",
    "system-rules-sessions",
    "delivery-receipts",
    "backend-health",
    "launch-forms",
    "workspace-managers",
    "traces",
    "queued",
    "groups",  # Which groups serve their members: a group the owner turned off stays off after a restore.
    "launch-defaults",  # Each chat's last launch, one small file per chat: launch cards preselect as before a restore.
    # 代答: of proxy/ only its settings, whitelist and the owner's style note; never web/
    # (the owner's Feishu web login), send-as-user/ (the send tool's credentials), shots/, batches/ or tmp/.
    "proxy/contacts",
    # 专项 (core/projects.py) and 整理专项's decisions (projects/tidy/); of a project's folder its memory, index and inbox,
    # not the files its library copied (BACKUP_SKIP).
    "projects",
    "rules",  # What the owner added to the butler's and the lead's rules (core/role_rules.py).
    "knowledge",  # 知识条目 (core/knowledge.py): what the owner asked to be remembered.
    "status-cards",  # 手上的事's topic cards it pinned: Feishu lists no pins of a private chat (app/pins.py).
    # 网页工作台 (core/web_sync.py): the ledger of the page's operations, so a restore does none of them twice. Not its key
    # (web-openapi.key, CREDENTIALS) nor the 妙搭 deploy's mirror of the app's repository (repo/, BACKUP_SKIP).
    "web",
    # @模型 子 Agent (core/subagents.py): their cards and turns, the page's record of them, and whether each was handed
    # over (a restore hands nothing over twice); not each run's scratch folder runs/ (BACKUP_SKIP).
    "subagents",
}


# model-usage.json: the chats' recent model selections, so the model selects keep their order after a restore.
# principles.json, main-thread.json and redaction/config.json are the owner's: his principles (and so his memory's,
# core/memory.py), the butler's settings and the sensitive terms. owner-chat.json names the private chat the menu,
# 手上的事 and the digests go to; migrations.json the migrations the records backed up with it have had (core/migrate.py).
# The pinned board's records (pinned-overview.json, pinned-topics.json, board-priority.json, topic-seen.json) and
# digest.json: what is pinned and sent is known from them alone, so a restore pins and sends nothing twice; so is the
# welcome card's (welcome.json, core/welcome.py), sent once a deployment. top-notices.json: the alerts sent at the top
# level of a chat (app/pins.py remember_notice), so a reply to one is still the butler's after a restore. memory-candidates.json: the evening digest's
# 你反复说的 and what the owner decided (app/memory_candidates.py): what he declined is not offered again after a restore.
BACKUP_FILES = {"workspace-config.json", "workspace-checks.json", "session_index.jsonl", "bot-identity.json", "launch-defaults.json",
                "model-usage.json", "proxy/settings.json", "proxy/style.md", "proxy/owner-context.md",
                "principles.json", "main-thread.json", "redaction/config.json", "owner-chat.json", "migrations.json",
                "pinned-overview.json", "pinned-topics.json", "board-priority.json", "topic-seen.json", "digest.json",
                "welcome.json", "memory-candidates.json", "top-notices.json"}


# Folders under a backed-up directory that a backup leaves out, by the directory: a project's library/ holds copies of
# the files the owner gave it, up to core/project_library.py PROJECT_LIMIT a project; its index library.json goes.
BACKUP_SKIP = {"projects": frozenset({"library"}),
               # The 妙搭 deploy's checkout of the app's repository with its node_modules (web/deploy/miaoda/deploy.py): some
               # 96,000 files, 92% of a backup, that pushed the backups past BACKUP_BYTES (two days kept of seven; T86 体检第 1 条).
               # The next deploy makes it again.
               "web": frozenset({"repo"}),
               "subagents": frozenset({"runs"})}


# A file of these never goes into a backup, in whatever directory: a credential (the page's open-interface key
# web/web-openapi.key was in every backup before T86 体检第 1 条, against core/web_backup.py's word).
CREDENTIALS = (".key", ".pem")


# SQLite databases a backup leaves out: the record stores' caches (core/sqlite_cache.py; a cached record counts only while
# its file's inode, mtime and size are the same, which no restored file's are) and the search index (core/search_index.py,
# built again from the turns and checkpoints). A database's -wal, -shm and -journal never go in: what it holds goes in
# whole, from its backup API (``_sqlite_bytes``).
CACHE_DBS = frozenset({sqlite_cache.DB_FILENAME, search_index.DB_FILENAME})
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
SQLITE_MAGIC = b"SQLite format 3\x00"


# What a backup leaves out of a state directory, and why. With BACKUP_DIRS and BACKUP_FILES it decides every entry
# docs/operations.md's 状态目录 lists (tests/test_maintenance.py BackupListTest): an entry added there, or a new name
# the code puts under a state directory, says here or there whether a backup holds it. A directory backed up in
# part (proxy/, redaction/) is decided by its parts in the two lists.
NOT_BACKED_UP = {
    "bridge.pid": "the running Bridge's process number",
    ".search-fts.sqlite3*": "the search index of turns and checkpoints (core/search_index.py), built again from them",
    "bridge.log*": "logs",
    "bridge-console.log*": "logs",
    "background-usage.jsonl": "diagnostic usage log, never replayed on restore",
    "maintenance-status.json": "what the last maintenance of this directory did",
    "backups": "the backups themselves",
    "tmp": "temporary files of the Bridge and its task runners",
    "runs": "task runners' run directories: a restore starts no task",
    "inbound-messages": "marks against Feishu delivering a message twice, kept 7 days",
    "event-spool": "events taken in and not handled yet, which the next start hands over: a restore hands none over",
    "pending-intents": "in-flight submission/send intents against Bridge restarts: a restore starts no send",
    "turn-ends": "turns handed to a task runner whose end the next start runs: a restore runs none",
    "revisits": "到点回来看's turns to queue: a restore starts no task",
    "limit-notices": "the once-only record of a notice already sent: a restore sends nothing again",
    "stranger-replies": "marks of the one line a day a person who is not the owner got, kept 7 days",
    "answer-cards": "answer cards of the last 7 days, for their 产物 links",
    "job-diffs": "each turn's diff report, up to 200 MiB, uploaded to the cloud space",
    "artifact-drive": "the uploads of 产物 to the cloud space",
    "artifact-upload": "files on their way to the cloud space",
    "turn-exports": "下载请求与结果's packs of sent cards",
    "policy-stops": "official refusals' stop records (policy-stop.md)",
    "policy-inbox": "the feed of official refusals to the running Bridge",
    "policy-source*.json": "the feed of official refusals to the running Bridge",
    "cards": "card locks",
    "switch-forms": "the state of cards already sent",
    "rewind-forms": "the state of cards already sent",
    "menu-panels.json": "the state of cards already sent",
    "settings-cards": "the state of cards already sent",
    "group-managers": "the state of cards already sent",
    "main-thread-panels": "the state of cards already sent",
    "weekly-usage-cards": "the state of cards already sent",
    "digest-boards": "the state of cards already sent",
    "dashboard-links": "the state of cards already sent",
    "topic-links.json": "a cache of what Feishu said of messages (app/topic_links.py)",
    "main-thread": "the butler's tool requests and send-once ledgers, kept 7 days",
    "app-setup": "自动补齐飞书应用's runs",
    "owner-send": "代发's drafts and sends, tied to cards already sent",
    "butler-asks": "话题转交管家's send-once records of messages already sent: a restore hands nothing on again",
    "patrol": "what the butler would have said (COVEY_PATROL=shadow), kept 14 days",
    "devices": "a device's working files on the hub",
    "nodes": "节点's keys (credentials) and samples",
    "stuck-check": "the working directory of a small model's run",
    "track-judge": "the working directory of a small model's run",
    "memory-candidates": "the working directory of a small model's run",
    "codex-judge": "the working directory of a small model's run",
    "agy-judge": "the working directory of a small model's run",
    "launch-models": "model lists, asked again",
    "native-models": "model lists, asked again",
    "pi-sessions": "a backend's own sessions: no Harness's session store is backed up",
    "<网关名>": "a model gateway's relay log",
    "<扩展>-sessions": "a backend's own sessions: no Harness's session store is backed up",
    "claude-diagnostics": "diagnostics",
    "<扩展>-diagnostics": "diagnostics",
}


def backed_up_name(name, folder):
    """Whether a file named ``name`` in a backed-up directory goes into a backup: not a writer's temporary file, a
    credential (CREDENTIALS), a cache database (CACHE_DBS) or a database's WAL, shared memory or journal."""
    if name.startswith(".") and name.endswith(".tmp"):
        return False
    if name.endswith(CREDENTIALS) or name in CACHE_DBS:
        return False
    for side in SQLITE_SIDECARS:
        if name.endswith(side):
            base = name[:-len(side)]
            if base in CACHE_DBS or base.lower().endswith(('.sqlite3', '.sqlite', '.db')):
                return False
            # An extensionless database has sidecars too. Ordinary attachments can also end in '-journal'.
            sibling = Path(folder) / base
            try:
                if sibling.is_file() and not sibling.is_symlink() and not base.endswith(CREDENTIALS):
                    with sibling.open('rb') as source:
                        return source.read(len(SQLITE_MAGIC)) != SQLITE_MAGIC
            except FileNotFoundError:
                pass
    return True


def backup_paths(state):
    """The files a backup holds: no lock files, writers' temporary files, symlinked folders, ``BACKUP_SKIP`` or what
    ``backed_up_name`` leaves out."""
    paths = [state / name for name in sorted(BACKUP_FILES)]
    for name in sorted(BACKUP_DIRS):
        if (state / name).is_symlink():
            continue
        skipped = BACKUP_SKIP.get(name, frozenset())
        for folder, dirs, files in os.walk(state / name):
            dirs[:] = sorted(d for d in dirs if d != ".locks" and d not in skipped)
            paths += [Path(folder) / f for f in sorted(files) if backed_up_name(f, folder)]
    return paths


def _sqlite_bytes(path):
    """Snapshot committed pages, including WAL. Fail the backup if a stable copy cannot be obtained."""
    deadline = time.monotonic() + 60

    def check_deadline(status, remaining, total):
        if remaining or status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            if time.monotonic() >= deadline:
                raise TimeoutError(f'SQLite backup timed out: {path.name}')

    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / 'copy.sqlite3'
        with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True)) as source, \
                closing(sqlite3.connect(copy)) as target:
            source.backup(target, pages=256, progress=check_deadline, sleep=0.05)
        return copy.read_bytes()


def _backup_bytes(path):
    """One file's content for the backup; None when it is gone or not a regular file.

    Records are replaced whole, so this reads one version of them. An append-only log
    (.jsonl) may be mid-append: its copy ends at the last complete line."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with path.open('rb') as handle:
            prefix = handle.read(len(SQLITE_MAGIC))
            if prefix == SQLITE_MAGIC:
                return _sqlite_bytes(path)
            data = prefix + handle.read()
    except FileNotFoundError:
        return None
    return data[:data.rfind(b"\n") + 1] if path.suffix == ".jsonl" else data


def create_backup(state, extra=()):
    """Write a verified backup of ``state``; it takes no lock (see the module docstring). ``extra``: (member name, bytes) pairs
    written into the package and its manifest besides the state's files (the self-hosted page's database, core/web_backup.py)."""
    folder = state / "backups"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    base = folder / f"bridge-{time.time_ns()}"
    archive = base.with_suffix(".tar.gz")
    temporary = base.with_suffix(".tmp")
    manifest = {}
    with tarfile.open(temporary, "w:gz") as tar:
        for path in backup_paths(state):
            data = _backup_bytes(path)
            if data is None:
                continue
            rel = str(path.relative_to(state))
            manifest[rel] = hashlib.sha256(data).hexdigest()
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mode = 0o600
            tar.addfile(info, io.BytesIO(data))
        for rel, data in extra:
            if Path(rel).is_absolute() or ".." in Path(rel).parts or rel in manifest:
                raise ValueError("额外的备份成员名不安全")
            manifest[rel] = hashlib.sha256(data).hexdigest()
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mode = 0o600
            tar.addfile(info, io.BytesIO(data))
    os.chmod(temporary, 0o600)
    write_json(base.with_suffix(".manifest.json"), manifest, ensure_ascii=False, indent=2)
    write_json(base.with_suffix(".metadata.json"), {"source_state": str(state.resolve()), "created_at": time.time()})
    verify_backup(temporary, manifest)
    # Last: a .tar.gz is always complete and verified. Earlier leftovers are swept (old_backups).
    temporary.replace(archive)
    return archive


def verify_backup(archive, manifest=None):
    """Check every file of ``archive`` against ``manifest`` (default: its .manifest.json)."""
    if manifest is None:
        manifest = read_json(archive.with_name(archive.name.removesuffix(".tar.gz") + ".manifest.json"))
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        if len(members) != len(manifest):
            raise ValueError("备份文件数不一致")
        for member in members:
            relative = Path(member.name)
            if not member.isfile() or relative.is_absolute() or ".." in relative.parts:
                raise ValueError("备份包含不安全路径")
            if hashlib.sha256(tar.extractfile(member).read()).hexdigest() != manifest.get(member.name):
                raise ValueError("备份校验失败")
    return manifest


def restore_backup(archive, destination):
    verify_backup(archive)
    if destination.exists():
        raise ValueError("恢复目标必须是尚不存在的新目录")
    destination.mkdir(parents=True, mode=0o700)
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            if member.name.startswith(web_backup.PREFIX):
                continue  # The page's database: web_selfhost.restore_db puts it back, not a state directory's restore.
            target = destination / member.name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with target.open("wb") as output:
                output.write(tar.extractfile(member).read())
            target.chmod(0o600)
    metadata = archive.with_name(archive.name.removesuffix(".tar.gz") + ".metadata.json")
    if metadata.exists():
        old_root = read_json(metadata)["source_state"]

        def relocate(value):
            if isinstance(value, str) and value.startswith(old_root + "/"):
                return str(destination.resolve()) + value[len(old_root) :]
            if isinstance(value, dict):
                return {k: relocate(v) for k, v in value.items()}
            if isinstance(value, list):
                return [relocate(v) for v in value]
            return value

        for path in destination.rglob("*.json"):
            write_json(path, relocate(read_json(path)), ensure_ascii=False)


def backup_sets(state):
    """The backups in backups/, newest first: (base name, bytes, complete, last change). One is
    complete once its .tar.gz exists (create_backup renames it last); before that it is a
    backup being written, or what a stop in the middle left (.tmp, manifest, metadata)."""
    sets = {}
    folder = state / "backups"
    for path in folder.glob("bridge-*") if folder.is_dir() else []:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        entry = sets.setdefault(path.name.split(".", 1)[0], [0, False, 0.0])
        entry[0] += info.st_size
        entry[1] = entry[1] or path.name.endswith(".tar.gz")
        entry[2] = max(entry[2], info.st_mtime)
    return [(base, *entry) for base, entry in sorted(sets.items(), reverse=True)]


def old_backups(state, keep=BACKUP_KEEP, max_bytes=BACKUP_BYTES, *, now=None, incoming=None):
    """Backups to remove: past the newest ``keep`` or past ``max_bytes`` in total, newest kept
    first, and what an interrupted backup left a day ago. A backup still being written counts
    towards ``max_bytes`` and is never removed. ``incoming``: the size of a backup about to be
    written, counted as the newest (a preview). Each is named by its .tar.gz, or its base name."""
    now = time.time() if now is None else now
    total, number, old = incoming or 0, 0 if incoming is None else 1, []
    for base, size, complete, changed in backup_sets(state):
        name = str(state / "backups" / (base + ".tar.gz" if complete else base))
        total += size
        if not complete:
            if changed < now - DAY:
                old.append(name)
            continue
        if number and (number >= max(1, keep) or total > max_bytes):
            old.append(name)
        number += 1
    return old


def remove_backup(name):
    """Remove one backup of ``old_backups``: its archive or leftover .tmp, manifest and metadata."""
    path = Path(name)
    base = path.name.removesuffix(".tar.gz")
    for suffix in (".tar.gz", ".tmp", ".manifest.json", ".metadata.json"):
        (path.parent / (base + suffix)).unlink(missing_ok=True)


def web_extra(now):
    """(extra members for ``create_backup``, the ``web_backup`` entry of maintenance-status.json) of the self-hosted page's database
    now: ((), None) with COVEY_WEB_SELFHOST off, nothing asked of anyone. A failure is only recorded: the state directory's backup
    never depends on the page."""
    name, data, info = web_backup.snapshot()
    if not info:
        return (), None
    return ((((name, data),) if data is not None else ()), {"at": now, **info})


def back_up(state, *, keep=BACKUP_KEEP, now=None):
    """Today's backup alone, jobs running or not: it reads the state and holds no lock (``create_backup``), and
    the oldest backups go as after any. ``last_backup`` in maintenance-status.json says when; the cleanup's
    ``last_completed`` and plan stay as they were."""
    state = state.resolve()
    now = time.time() if now is None else now
    extra, web = web_extra(now)
    backup = create_backup(state, extra)
    for name in old_backups(state, keep, now=now):
        remove_backup(name)
    status = state / "maintenance-status.json"
    write_json(status, {**read_object(status), "last_backup": now, **({"web_backup": web} if web else {})}, ensure_ascii=False)
    return backup


def last_backup(status):
    """When the last daily backup was made, from maintenance-status.json: ``last_backup``, or before there was
    one (an older release's) the last maintenance, which always made one."""
    return float(status.get("last_backup") or status.get("last_completed") or 0)
