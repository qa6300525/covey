"""Starting a job's task runner, the Bridge side of app/detached.py: the job as a handoff or queued file
saves it (dump_job, load_job), the runner's command line and environment (runner_argv, runner_env), a
runner started before its job's card and record (prestart_runner, await_handoff), the handoff itself
(start_runner, register_runner, registered) and the butler's compaction runner (compaction_launch)."""
from __future__ import annotations

import dataclasses
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from covey.core import env as cenv
from covey.core.state import ensure_private_dir, read_json, write_json
from covey.app import idle_compaction
from covey.app.task_card import StreamingReply
from covey.core.jobs import BridgeReplyJob
from covey.core.process import process_identity, signal_group
from covey.core.run_dir import (ACKS, DONE, EXIT, HANDOFF, INBOX, LOG, REPLIES, REQUESTS, RUNNER, WAKE,
                                         queued_path, read_steady, run_dir, runner_here as here, runner_info)
from covey.core.task_processes import OWNER_JOB_ENV, OWNER_TOPIC_ENV, format_owner_job

RUNNER_PYTHONPATH = "COVEY_RUNNER_PYTHONPATH"
# A runner started before its handoff (prestart_runner) waits this long for it, then exits having run
# nothing; the bridge hands it a job only while it is younger than PRESTART_USE.
PRESTART_WAIT = 30.0
PRESTART_USE = 20.0

_SKIP_FIELDS = {"runtime", "cancel_event", "backend_process", "execution_lock", "progress", "early_runner",
                "start_held_until"}
_PATH_FIELDS = {"workdir", "history_path", "session_path", "sessions_dir"}


def _jsonable(value) -> bool:
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return False
    return True


def _default(f):
    return f.default_factory() if f.default is dataclasses.MISSING else f.default


def dump_job(job) -> dict:
    declared = dataclasses.fields(job)
    names = {f.name for f in declared}
    fields, extras = {}, {}
    for f in declared:
        if f.name in _SKIP_FIELDS:
            continue
        value = getattr(job, f.name)
        if f.metadata.get("extra"):
            # State that used to be set ad hoc: "extras", once set, is where every release reads it.
            if _jsonable(value) and value != _default(f):
                extras[f.name] = value
            continue
        value = str(value) if isinstance(value, Path) else value
        if _jsonable(value):
            fields[f.name] = value
    fields["execution_started"] = False  # The runner's worker starts it, like a fresh dequeue.
    extras.update({k: v for k, v in vars(job).items() if k not in names and not k.startswith("_") and _jsonable(v)})
    progress = None
    if job.progress is not None:
        progress = {k: v for k, v in vars(job.progress).items() if _jsonable(v)}
    return {"fields": fields, "extras": extras, "progress": progress, "cancelled": job.cancel_event.is_set()}


def load_job(data: dict):
    fields = dict(data["fields"])
    for name in _PATH_FIELDS:
        if fields.get(name):
            fields[name] = Path(fields[name])
    init = {f.name for f in dataclasses.fields(BridgeReplyJob) if f.init}
    job = BridgeReplyJob(**{k: v for k, v in fields.items() if k in init})
    for key, value in (data.get("extras") or {}).items():
        setattr(job, key, value)
    if data.get("progress"):
        known = {f.name for f in dataclasses.fields(StreamingReply)}
        progress = StreamingReply(**{k: v for k, v in data["progress"].items() if k in known})
        for key, value in data["progress"].items():
            if key not in known:
                setattr(progress, key, value)
        job.progress = progress
    if data.get("cancelled"):
        job.cancel_event.set()
    return job


class RunnerAlive(RuntimeError):
    """start_runner found a live task runner in the job's run directory and changed nothing there: clearing its files
    would hide it from the Bridge, and a second runner would run its job again (T740). ``info``: its runner.json, None
    when only its wake.json or run lock names it."""

    def __init__(self, directory: Path, info):
        super().__init__("a live task runner holds this run directory")
        self.directory, self.info = Path(directory), info


def register_runner(directory: Path, pid: int, release: Path, job_id, key: str, harness: str) -> None:
    identity = None
    if isinstance(pid, int) and pid > 0:
        from covey.core import procfs
        for attempt in range(3):
            identity = process_identity(pid)
            if identity is not None or procfs.is_zombie_or_gone(pid) is True:
                break
            if attempt < 2:
                time.sleep(0.05)
    identity = identity or {"pid": pid}
    write_json(Path(directory) / RUNNER, {
        **identity, "release": str(release), "started_at": time.time(), "job_id": job_id,
        "key": key, "harness": harness})


def registered(directory: Path, pid: int, release: Path, job_id, key: str, harness: str) -> bool:
    """runner.json already says what register_runner would (but for its time): process ``pid`` by its start time and boot,
    of ``release``, the runner of this job and Harness. A runner asks before it registers itself, so that the Bridge's own
    write, made before a prestarted runner's handoff, stays the only one (T740)."""
    info, identity = runner_info(directory), process_identity(pid)
    return (isinstance(info, dict) and identity is not None and all(info.get(k) == v for k, v in identity.items())
            and info.get("release") == str(release) and info.get("job_id") == job_id and info.get("key") == key
            and info.get("harness") == harness)


def _format_owner_topic(state_dir, topic_id: str) -> str:
    """Human-readable topic ownership tag: ``T<number>`` when numbered, else ``topic_id``."""
    tid = str(topic_id or "").strip()
    if not tid:
        return ""
    if state_dir:
        try:
            data = read_json(Path(state_dir) / "topics" / tid / "topic.json", None)
            num = data.get("topic_number") if isinstance(data, dict) else None
            if type(num) is int and num > 0:
                return f"T{num}"
        except (OSError, ValueError):
            pass
    return tid


def runner_env(job=None, ctx=None) -> dict:
    """The bridge's environment for a task runner, without PYTHONPATH entries resolved against the cwd.

    An empty or relative entry makes the interpreter read its cwd before it runs any code, and a
    NAS cwd that cannot be read at that moment ends the runner at startup. The runner puts the
    original back, so the commands its task runs see the bridge's PYTHONPATH. When ``job`` is supplied,
    stamps internal process-ownership markers (``COVEY_OWNER_TOPIC`` / ``COVEY_OWNER_JOB``) so the
    watchdog can attribute high-I/O process groups from /proc alone."""
    env = os.environ.copy()
    if "PYTHONPATH" in env:
        entries = env["PYTHONPATH"].split(os.pathsep)
        kept = [entry for entry in entries if os.path.isabs(entry)]
        if kept != entries:
            cenv.put(env, RUNNER_PYTHONPATH, env["PYTHONPATH"])
            env["PYTHONPATH"] = os.pathsep.join(kept)
    if job is not None:
        state_dir = getattr(ctx, "state_dir", None) if ctx is not None else None
        topic_id = str(getattr(job, "topic_id", "") or (getattr(ctx, "topic_id", "") if ctx is not None else "") or "")
        topic_tag = _format_owner_topic(state_dir, topic_id)
        if topic_tag:
            env[OWNER_TOPIC_ENV] = topic_tag
        else:
            env.pop(OWNER_TOPIC_ENV, None)
        job_tag = format_owner_job(getattr(job, "job_id", None))
        if job_tag:
            env[OWNER_JOB_ENV] = job_tag
        else:
            env.pop(OWNER_JOB_ENV, None)
    return env


# Bridge options holding a path, which the bridge read against its own cwd.
_PATH_OPTIONS = ("--harness-config", "--pairing-file")


def runner_argv(argv, ctx) -> list:
    """The bridge's arguments for a task runner, which starts in its run directory: its path
    options made absolute, then the state and default workspace directories the bridge
    resolved (the last occurrence of an option wins), so the runner never reads a cwd."""
    out, rest = [], list(argv)
    while rest:
        arg = rest.pop(0)
        name, eq, value = arg.partition("=")
        if eq and name in _PATH_OPTIONS:
            arg = name + "=" + str(Path(value).absolute())
        elif arg in _PATH_OPTIONS and rest:
            out.append(arg)
            arg = str(Path(rest.pop(0)).absolute())
        out.append(arg)
    return [*out, "--state-dir", str(ctx.state_dir), "--workdir", str(ctx.default_workdir)]


def _spawn(runtime, directory: Path, *args, job=None, ctx=None):
    """A task runner of the bridge's own release in ``directory``: (process, release)."""
    # The runner is the bridge's own release: the same code from start to delivery.
    release = Path(runtime.script_path).resolve().parents[1]
    command = [sys.executable, "-B", str(release / "bin" / "covey_runner.py"), "--run-dir", str(directory), *args]
    fd = os.open(directory / LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        # Its own session: stopping the bridge's process group never reaches it. Its cwd is its run
        # directory, which exists: the bridge's (a NAS checkout) once failed to read at interpreter start.
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=fd, stderr=fd, cwd=directory,
                                   start_new_session=True, env=runner_env(job=job, ctx=ctx))
    finally:
        os.close(fd)
    try:
        threading.Thread(target=process.wait, daemon=True, name="task-runner-reaper").start()
    except BaseException:
        _abandon(process)  # Nothing would reap it, and the bridge reports this start as failed.
        raise
    return process, release


def _abandon(process) -> None:
    """End a runner whose start the bridge could not record, before it can take its job: start_runner
    then raises and run_detached reports the job as not started."""
    signal_group(process, signal.SIGKILL)
    try:
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):  # its reaper may hold it; it was killed either way
        pass


def prestart_runner(runtime, job, ctx) -> None:
    """Start the task runner of a job about to run before its task card and record are written: it
    imports its code and builds its Bridge meanwhile (0.8 s of each task's start, S34) and waits for
    the handoff that names it (``--await-handoff``). start_runner hands it the job as it would a new
    runner; one it cannot use (ended, too old) is left to exit by itself, having run nothing. Only
    the live bridge, and never into a directory whose runner is alive."""
    if not runtime.detached() or job.early_runner is not None:
        return
    directory = run_dir(ctx.state_dir, job.message_id)
    if here(directory):
        return
    nonce = secrets.token_hex(8)
    try:
        ensure_private_dir(directory)
        process, _ = _spawn(runtime, directory, "--await-handoff", nonce, job=job, ctx=ctx)
    except Exception as exc:  # noqa: BLE001 - never the submission's failure: the dispatch starts one as before
        runtime.log(f"task runner prestart unavailable: {type(exc).__name__}")
        return
    job.early_runner = SimpleNamespace(process=process, nonce=nonce, started=time.monotonic())


def start_runner(runtime, name: str, job, ctx) -> Path:
    """Hand ``job`` to a task runner in its run directory, the prestarted one (``job.early_runner``) while it is young
    enough, else a new one; the directory. Raises RunnerAlive, having changed nothing, when another live runner holds
    the directory; anything else it raises, no runner has the job (one it could not record is ended)."""
    directory = run_dir(ctx.state_dir, job.message_id)
    early, job.early_runner = job.early_runner, None
    if early is not None and (early.process.poll() is not None or time.monotonic() - early.started > PRESTART_USE):
        early = None  # Ended, or close to giving up: a new runner instead.
    # Never over a live runner: its runner.json and inbox go below. A prestarted runner's directory has no runner.json
    # until its handoff (prestart_runner asked before it started there), so that one is read once, not waited for.
    if here(directory, patient=early is None) and _handed(directory):
        raise RunnerAlive(directory, runner_info(directory))
    ensure_private_dir(directory)
    for stale in (RUNNER, EXIT, WAKE, DONE):
        (directory / stale).unlink(missing_ok=True)
    for folder in (INBOX, ACKS, REQUESTS, REPLIES):
        ensure_private_dir(directory / folder)
        for path in (directory / folder).glob("*.json"):
            path.unlink(missing_ok=True)
    handoff = {"schema_version": 1, "harness": name, "argv": runner_argv(runtime.cli_argv, ctx),
               "owner": runtime.owner_open_id or "", "script_path": str(Path(runtime.script_path).resolve()),
               "job": dump_job(job), "created_at": time.time()}
    if early is not None:
        handoff["prestart"] = early.nonce  # Only that runner takes it; any other waiting here ignores it.
        process, release = early.process, Path(runtime.script_path).resolve().parents[1]
        # Its runner.json first, then the handoff it waits for: the runner finds itself named there and leaves the file
        # alone (app/runner.py). Written by both at once, a read of it failed on ByteFuse; the Bridge took this runner,
        # just handed its job, for dead and started a second one for the same job (T740).
        _register(directory, process, release, job, name)
        try:
            write_json(directory / HANDOFF, handoff, ensure_ascii=False)
        except BaseException:
            _abandon(process)  # It may not take a job whose handoff the Bridge reports as failed.
            (directory / RUNNER).unlink(missing_ok=True)
            raise
    else:
        write_json(directory / HANDOFF, handoff, ensure_ascii=False)
        process, release = _spawn(runtime, directory, job=job, ctx=ctx)
        try:
            _register(directory, process, release, job, name)
        except BaseException:
            (directory / HANDOFF).unlink(missing_ok=True)
            raise
    try:
        queued_path(ctx.state_dir, job.message_id).unlink(missing_ok=True)  # As detached.forget_queued.
    except OSError as exc:  # The runner has the job: a copy left in queued/ is not queued again once it runs.
        runtime.log(f"queued copy of job #{job.job_id} not removed: {type(exc).__name__}")
    return directory


def _handed(directory: Path) -> bool:
    """A handoff is in ``directory``, so a live runner there may run its job. Without one, the live runner is a prestarted
    one still waiting for its own (its Bridge stopped between naming it in runner.json and writing that): it runs nothing,
    exits by itself, and ignores a handoff that does not name it. One that cannot be read counts as there."""
    try:
        read_steady(Path(directory) / HANDOFF)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    return True


def _register(directory: Path, process, release: Path, job, name: str) -> None:
    """register_runner for ``process``; a runner the bridge has no record of would run the job unwatched, so one whose
    record cannot be written is ended before it can take the job, and what failed is raised."""
    try:
        register_runner(directory, process.pid, release, job.job_id, job.message_id, name)
    except BaseException:
        _abandon(process)
        raise


def await_handoff(directory: Path, nonce: str, wait: float | None = None) -> dict | None:
    """The handoff naming this prestarted runner, or None when none came in ``wait`` (PRESTART_WAIT)."""
    deadline = time.monotonic() + (PRESTART_WAIT if wait is None else wait)
    while True:
        try:
            handoff = read_json(Path(directory) / HANDOFF)
        except (OSError, ValueError):
            handoff = None
        if isinstance(handoff, dict) and handoff.get("prestart") == nonce:
            return handoff
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.02)


def compaction_launch(runtime, app, job, ctx) -> SimpleNamespace:
    """How app/idle_compaction.py starts the butler's compaction runner: this turn's ``handoff()`` (as
    start_runner writes one) and ``spawn(directory)``, a runner of this release with ``--compact-only``."""
    def handoff():
        return {"harness": app.spec.name, "argv": runner_argv(runtime.cli_argv, ctx),
                "owner": runtime.owner_open_id or "", "script_path": str(Path(runtime.script_path).resolve()),
                "job": dump_job(job)}
    return SimpleNamespace(
        handoff=handoff,
        spawn=lambda directory: _spawn(runtime, directory, idle_compaction.ARG, job=job, ctx=ctx)[0],
    )
