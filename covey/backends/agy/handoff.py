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
import json
import sqlite3
import subprocess
from pathlib import Path

from covey.core.agy_home import ScratchHome
from covey.core.harness import JobCancelled, UUID_RE
from covey.core.process import stream_subprocess_lines

SUMMARY_SECONDS = 180  # The new turn waits at most this long for the summary, then starts without it.
NOT_REDACTED = "开启了敏感词脱敏，Antigravity 不能脱敏"
CONVERSATIONS = Path(".gemini") / "antigravity-cli" / "conversations"
SQLITE_WAIT = 0.5


class HandoffHome(ScratchHome):
    """A scratch home for one Antigravity handoff summary: ``<state>/tmp/agy-handoff-*``, removed with it."""

    PREFIX = "agy-handoff-"


def snapshot_db(source: Path, dest: Path) -> None:
    """Copy SQLite WAL database ``source`` into a self-contained ``dest`` without writing to ``source``."""
    dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with contextlib.closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=SQLITE_WAIT)) as src:
        with contextlib.closing(sqlite3.connect(str(dest))) as dst:
            src.backup(dst)


def summary_argv(backend, ctx, session_id: str, settings: dict) -> list[str]:
    """``agy`` command line for one read-only summary turn on the isolated copy of ``session_id``."""
    levels = backend.levels(ctx, ctx.model)
    model = ctx.model
    effort = "" if levels == [] else ctx.effort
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
    stdin_text = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
    rows = SummaryRows()
    try:
        with HandoffHome(Path(ctx.state_dir) / "tmp", env) as home:
            snapshot_db(source, home / CONVERSATIONS / f"{session_id}.db")
            rc, _ = stream_subprocess_lines(
                summary_argv(backend, ctx, session_id, settings),
                stdin_text=stdin_text,
                timeout=seconds,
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
