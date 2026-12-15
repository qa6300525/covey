"""A handoff summary from an Antigravity (``agy``) conversation the topic is leaving or rolling over
(🔁 换配置, app/switch_handoff.py; 300k auto-rollover, app/session_recovery.py).

``agy`` has no native ``--fork-session`` flag, so resuming the real conversation directly would append the summary turn
to it. Instead, we take a read-only SQLite snapshot (``sqlite3.Connection.backup``) of ``<session_id>.db`` into an
isolated ``HandoffHome`` (a ``ScratchHome`` under ``<state>/tmp/agy-handoff-*``, removed afterwards: login linked, no
MCP server, hook, rule, plugin or setting of the owner's), then run one ``agy --output-format stream-json
--input-format stream-json --disable-slash-commands --conversation <session_id>`` with ``READ_ONLY_SETTINGS`` and
without ``--dangerously-skip-permissions``. The original conversation database and real ``HOME`` are never written.
It never raises: ``summarize`` returns ``(text, outcome)``, with ``text`` empty unless it succeeded.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

from covey.core.agy_home import ScratchHome
from covey.core.harness import JobCancelled, UUID_RE
from covey.core.process import stream_subprocess_lines

SUMMARY_SECONDS = 45  # The new turn waits at most this long for the summary, then starts without it.
HEAVY_EFFORTS = frozenset({"high", "xhigh", "max"})
NOT_REDACTED = "开启了敏感词脱敏，Antigravity 不能脱敏"
CONVERSATIONS = Path(".gemini") / "antigravity-cli" / "conversations"
SQLITE_WAIT = 0.5
SNAPSHOT_POLL = 0.05
BACKUP_PAGES = 128

# Active summarize() budget propagated into snapshot_db() without breaking its 2-arg signature.
_SNAPSHOT_BUDGET: contextvars.ContextVar[tuple[float, object, float] | None] = contextvars.ContextVar(
    "agy_snapshot_budget", default=None
)


class HandoffHome(ScratchHome):
    """A scratch home for one Antigravity handoff summary: ``<state>/tmp/agy-handoff-*``, removed with it."""

    PREFIX = "agy-handoff-"


def _has_wal_sidecars(source: Path) -> bool:
    return any(Path(f"{source}{suffix}").exists() for suffix in ("-wal", "-shm", "-journal"))


def _is_lock_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _check_budget(deadline: float | None, cancel, total_seconds: float | None) -> float:
    if cancel is not None and cancel.is_set():
        raise JobCancelled("已停止")
    if deadline is None:
        return SQLITE_WAIT
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired("sqlite3.backup", total_seconds or 0)
    return remaining


def snapshot_db(source: Path, dest: Path) -> None:
    """Copy SQLite WAL database ``source`` into a self-contained ``dest`` without writing to ``source``'s directory.

    For a cleanly closed WAL database (no ``-wal``/``-shm`` sidecars), copies the main file directly so SQLite never
    creates ``-shm``/``-wal`` files in the source directory. When active sidecars exist, acquires a read lock with a
    short busy timeout loop that respects the active summarize deadline and cancel event before running ``backup()``.
    """
    dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    budget = _SNAPSHOT_BUDGET.get()
    deadline, cancel, total_seconds = budget if budget is not None else (None, None, None)
    _check_budget(deadline, cancel, total_seconds)

    # Cleanly closed database (no -wal/-shm): direct file copy avoids opening source with SQLite,
    # which would otherwise create .db-shm/.db-wal sidecar files in the source directory.
    if not _has_wal_sidecars(source):
        before = source.stat()
        shutil.copyfile(source, dest)
        after = source.stat()
        if (not _has_wal_sidecars(source)
                and before.st_size == after.st_size
                and before.st_mtime_ns == after.st_mtime_ns):
            with contextlib.closing(sqlite3.connect(str(dest), timeout=SQLITE_WAIT)) as check:
                check.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return

    snap_deadline = deadline if deadline is not None else time.monotonic() + SQLITE_WAIT
    uri = source.resolve().as_uri() + "?mode=ro"
    while True:
        remaining = _check_budget(snap_deadline, cancel, total_seconds)
        step_wait = min(SNAPSHOT_POLL, remaining)
        try:
            with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=step_wait)) as src:
                src.execute(f"PRAGMA busy_timeout = {max(1, int(step_wait * 1000))}")
                src.execute("BEGIN DEFERRED")
                src.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()

                def _progress(_status, _remaining, _total):
                    _check_budget(snap_deadline, cancel, total_seconds)

                with contextlib.closing(sqlite3.connect(str(dest))) as dst:
                    src.backup(dst, pages=BACKUP_PAGES, progress=_progress, sleep=SNAPSHOT_POLL)
                return
        except sqlite3.OperationalError as exc:
            if not _is_lock_error(exc):
                raise
            rem = _check_budget(snap_deadline, cancel, total_seconds)
            wait_s = min(SNAPSHOT_POLL, rem)
            if cancel is not None:
                if cancel.wait(wait_s):
                    raise JobCancelled("已停止") from None
            else:
                time.sleep(wait_s)


def summary_effort(levels: list[str] | None, effort: str) -> str:
    """Downgrade heavy reasoning budgets (high/xhigh/max) for handoff summaries when the model offers a lighter level."""
    if levels == []:
        return ""
    if not effort or not levels:
        return effort
    if effort in HEAVY_EFFORTS:
        for light in ("low", "medium"):
            if light in levels:
                return light
    return effort


def summary_argv(backend, ctx, session_id: str, settings: dict) -> list[str]:
    """``agy`` command line for one read-only summary turn on the isolated copy of ``session_id``."""
    levels = backend.levels(ctx, ctx.model)
    model = ctx.model
    effort = summary_effort(levels, ctx.effort)
    if model and effort and levels and effort in levels and not model.endswith(f"-{effort}"):
        model = f"{model}-{effort}"
        effort = ""
    return [
        *ctx.backend_cmd,
        "--output-format", "stream-json",
        "--input-format", "stream-json",
        "--disable-slash-commands",
        "--conversation", session_id,
        *(["--model", model] if model else []),
        *(["--effort", effort] if effort else []),
        "--settings", json.dumps(settings, separators=(",", ":")),
    ]


class SummaryRows:
    """Collect the terminal ``result`` row from ``agy --output-format stream-json``."""

    def __init__(self) -> None:
        self.result = None

    def on_line(self, line: str) -> None:
        try:
            row = json.loads(line)
        except ValueError:
            return
        if isinstance(row, dict) and row.get("event") == "result" and isinstance(row.get("result"), dict):
            self.result = row["result"]

    def outcome(self, rc: int | None) -> tuple[str, str]:
        if self.result is None:
            return "", "Antigravity 没有回答" if rc == 0 else "Antigravity 进程提前结束"
        if self.result.get("status") != "SUCCESS" or rc != 0:
            return "", "Antigravity 报告失败"
        text = self.result.get("response")
        if not isinstance(text, str) or not text.strip():
            return "", "回答为空"
        return text.strip(), "写好了"


def summarize(backend, ctx, source: Path, session_id: str, prompt: str, env: dict, settings: dict, *,
              cancel=None, seconds: int = SUMMARY_SECONDS) -> tuple[str, str]:
    """``(summary text, outcome words)`` from a read-only isolated copy of ``source``."""
    if not isinstance(session_id, str) or not UUID_RE.fullmatch(session_id):
        return "", "原会话标识不对"
    if not source.is_file():
        return "", "找不到原会话文件"
    if cancel is not None and cancel.is_set():
        return "", "已停止"
    stdin_text = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
    rows = SummaryRows()
    deadline = time.monotonic() + seconds if seconds > 0 else None
    token = _SNAPSHOT_BUDGET.set((deadline, cancel, seconds))
    try:
        with HandoffHome(Path(ctx.state_dir) / "tmp", env) as home:
            snapshot_db(source, home / CONVERSATIONS / f"{session_id}.db")
            remaining = _check_budget(deadline, cancel, seconds) if deadline is not None else 0
            rc, _ = stream_subprocess_lines(
                summary_argv(backend, ctx, session_id, settings),
                stdin_text=stdin_text,
                timeout=remaining,
                on_line=rows.on_line,
                env={**env, "HOME": str(home)},
                cwd=str(ctx.workdir),
                cancel_event=cancel,
            )
        return rows.outcome(rc)
    except JobCancelled:
        return "", "已停止"
    except subprocess.TimeoutExpired:
        return "", f"超过 {seconds} 秒"
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        return "", f"出错（{type(exc).__name__}）"
    finally:
        _SNAPSHOT_BUDGET.reset(token)
