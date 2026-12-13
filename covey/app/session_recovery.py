"""Session recovery, trajectory-rewind digest, and high-water context rollover for topics.

Handles three gaps in native session continuity:
1. High-water context rollover (``settle_session``): ordinary topics are left to the Harness's own
   compaction by default; only the butler on a Harness without native ``/compact`` (threshold: its
   ``compact_tokens``) or an ordinary topic with ``COVEY_TOPIC_ROLLOVER_TOKENS`` set to a positive
   number rolls over. When the previous turn ended ``done`` past that threshold (or
   ``ROLLOVER_SHARE`` of ``context_window``), drop the session pointer and record
   ``<topic>/handoff/rollover.json`` so the next turn starts a clean native session carrying a fork
   summary (when supported), a local checkpoint/gist digest, and the full
   ``transcript-r<revision>.md`` path. Leads, tracks and 代答 topics never roll over here.
   The net under an ordinary topic left to its Harness (``near_window``): a turn that ended past
   ``ROLLOVER_SHARE`` of the model's window means the Harness did not compact, so the next turn compacts the
   session first where the Harness can (a compaction request, app/compaction.py: the session stays) and rolls
   over where it cannot. At ``net_compact_tokens`` (COVEY_TOPIC_COMPACT_TOKENS, default 300K): where the
   Harness can compact natively, native compaction always takes priority over rollover; where it cannot
   (and does not handle native ``auto_compaction`` on its own) and the model has a large window
   (``ROLLOVER_SHARE * window > line``, e.g. 1M), a completed turn (``done``) rolls over at that line so
   the session does not drift to 820K. Where the Harness enables native ``auto_compaction`` (e.g.
   Antigravity with ``AGY_CLI_AUTO_COMPACT_OVERRIDE``), ordinary topics skip the 300K rollover line and
   keep only the ``ROLLOVER_SHARE`` (82%) window net.
2. Mid-topic session reset recovery (``recover_turn``): when ``session_id`` was cleared after a stop
   or failure on a topic with more history than ``recent_history`` keeps (12 rows / 6 rounds), write
   the full ``transcript-r<revision>.md`` and attach a structured checkpoint + ``topic_gist`` digest
   so earlier rounds are never silently forgotten.
3. Web ``edit_resend`` trajectory truncation (``record_rewind`` / ``recover_turn``): filter out
   checkpoints from discarded future turns and surface pre-truncation context cleanly.
"""
from __future__ import annotations

import logging
import dataclasses
import json
import time
from pathlib import Path
from typing import Any

from covey.app.switch_handoff import (
    HANDOFF_ROUNDS,
    MESSAGE_CHARS,
    SUMMARY_CHARS,
    SUMMARY_PROMPT,
    SUMMARY_ROUNDS,
    refused_session,
    write_transcript,
)
from covey.core import butler, butler_settings, butler_tracks, devices, topic_gist
from covey.core import env as cenv
from covey.core.checkpoint import checkpoint_delivery, read_checkpoint
from covey.core.history_storage import history_lines, recent_rounds
from covey.core.jobs import topic_job_records
from covey.core.redaction import topic_redaction
from covey.core.state import epoch_seconds, read_object, write_json, write_private_text
from covey.core.statuses import ENDED
from covey.core.text import cut
from covey.core.topics import proxy_topic, read_topic

DEFAULT_ROLLOVER_TOKENS = 200_000
MIN_SHARE_TOKENS = 120_000
ROLLOVER_SHARE = 0.82
ROLLOVER_FILE = "rollover.json"
REWOUND_FILE = "rewound.json"
MAX_DIGEST_CHECKPOINTS = 5
# Ordinary topics leave compaction to the Harness unless this is set to a positive token count.
TOPIC_ROLLOVER_ENV = "COVEY_TOPIC_ROLLOVER_TOKENS"
# Only a turn that ended ``done`` counts for the high-water check. One that asked the owner a question
# (``waiting_user``, ``continued`` once it is answered) never does: the answer must reach the session that asked,
# not a new one that has only a summary of the question.
ROLLOVER_STATUSES = frozenset({"done"})
# The net under an ordinary topic left to its Harness's own compaction (``near_window``) holds after a question too:
# left alone, a context this near the window overflows it in the next turn, answer or not.
NET_STATUSES = frozenset({"done", "continued", "waiting_user"})
# A turn the owner stopped or a rate limit ended whose session the next turn goes on in (``session_kept``, Claude Code's
# resume_interrupted): its context goes on too, so native compaction looks at it as at a finished turn. Never a rollover:
# the next turn resumes it.
KEPT_STATUSES = frozenset({"cancelled", "failed", "interrupted"})
# What the compaction's step says on the card when the net asked for it (backends/claude/compaction.py).
NET_WHY = "上一轮结束时上下文接近模型窗口上限，先压缩再接着做"
# Where the Harness compacts natively, the net also compacts a session whose previous turn ended at this many tokens,
# whatever the window: at ROLLOVER_SHARE alone a 1M window waits for 820K, every model request of a turn carrying it.
NET_COMPACT_ENV = "COVEY_TOPIC_COMPACT_TOKENS"
DEFAULT_NET_COMPACT_TOKENS = 300_000


def topic_rollover_tokens(environ=None) -> int:
    """COVEY_TOPIC_ROLLOVER_TOKENS: the token ceiling at which an ordinary topic rolls over to a new session;
    0 (the default, and anything not a whole number) never does, leaving compaction to the Harness."""
    raw = str(cenv.get(TOPIC_ROLLOVER_ENV, "", environ) or "").strip()
    try:
        tokens = int(raw)
    except ValueError:
        return 0
    return max(0, tokens)


def net_compact_tokens(environ=None) -> int:
    """COVEY_TOPIC_COMPACT_TOKENS: the context at which the net compacts an ordinary topic's session where its Harness
    compacts natively, whatever the model's window. DEFAULT_NET_COMPACT_TOKENS when unset or not a whole number; 0 (or
    less) leaves only ROLLOVER_SHARE of the window."""
    raw = str(cenv.get(NET_COMPACT_ENV, "", environ) or "").strip()
    try:
        tokens = int(raw)
    except ValueError:
        return DEFAULT_NET_COMPACT_TOKENS
    return max(0, tokens)


def net_tokens_why(line: int) -> str:
    """What the compaction's step says when the net asked for it at ``line`` tokens (not near the window)."""
    amount = f"{line // 10_000} 万" if line % 10_000 == 0 else f"{line:,}"
    return f"上一轮结束时上下文超过 {amount} token，先压缩再接着做"


def rollover_threshold(state_dir: Path, *, is_butler: bool = False) -> int:
    """Token ceiling for automatic session rollover; <=0 disables. The butler uses its ``compact_tokens``, an
    ordinary topic ``topic_rollover_tokens`` (0 by default: not the butler's setting)."""
    if not is_butler:
        return topic_rollover_tokens()
    try:
        configured = int(butler_settings.load(state_dir).compact_tokens)
    except (OSError, ValueError, TypeError):
        return DEFAULT_ROLLOVER_TOKENS
    return max(0, configured)


def _over_water(record: dict | None, threshold: int) -> tuple[bool, int, int]:
    if threshold <= 0 or not isinstance(record, dict):
        return False, 0, 0
    tokens = record.get("context_tokens")
    window = record.get("context_window")
    window = window if type(window) is int and window > 0 else 0
    if type(tokens) is not int or tokens <= 0:
        return False, 0, window
    if tokens >= threshold:
        return True, tokens, window
    if window > 0 and tokens >= MIN_SHARE_TOKENS and tokens >= ROLLOVER_SHARE * window:
        return True, tokens, window
    return False, tokens, window


def near_window(record: dict | None) -> tuple[bool, int, int]:
    """Whether the turn of ``record`` ended with its context past ROLLOVER_SHARE of the model's window, and at least
    MIN_SHARE_TOKENS: (it did, tokens, window). A context or a window the backend did not report says no."""
    tokens, window = (record or {}).get("context_tokens"), (record or {}).get("context_window")
    tokens = tokens if type(tokens) is int and tokens > 0 else 0
    window = window if type(window) is int and window > 0 else 0
    return bool(window and tokens >= MIN_SHARE_TOKENS and tokens >= ROLLOVER_SHARE * window), tokens, window


def _previous_done_turn(state_dir: Path, topic_id: str, exclude_job_id: int) -> dict | None:
    try:
        records = [
            r for r in topic_job_records(state_dir, topic_id)
            if int(r.get("job_id") or 0) != int(exclude_job_id or 0)
            and (r.get("status") in ENDED or r.get("status") == "waiting_user")
        ]
    except (OSError, ValueError, TypeError):
        return None
    return max(records, key=lambda r: int(r.get("job_id") or 0), default=None)


def settle_session(
    ctx,
    job,
    sessions,
    runtime,
    revision: int,
    session_id: str | None,
    *,
    compaction=None,
    harness_name: str = "",
    now: float | None = None,
) -> tuple[int, str | None]:
    """Drop ``session_id`` before the turn starts when the previous turn ended ``done`` past the
    high-water limit (``rollover_threshold``: the butler without native ``/compact`` coverage, or an ordinary topic
    with COVEY_TOPIC_ROLLOVER_TOKENS set), recording ``handoff/rollover.json`` for ``recover_turn``. An ordinary
    topic whose previous turn left this session near the model's window (``near_window``, the net) has it compacted
    first where the Harness can (``compaction``: a request the turn takes, the session kept) and rolls over where
    it cannot."""
    topic_id = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
    chat_id = str(getattr(job, "chat_id", "") or "")
    if not session_id or not topic_id or proxy_topic(ctx):
        return revision, session_id
    if butler.is_lead(topic_id, chat_id) or butler_tracks.track_of(topic_id, chat_id):
        return revision, session_id
    is_main = butler.is_butler_topic(topic_id, chat_id)
    can_compact = compaction is not None and compaction.supported(ctx)
    has_auto_compact = compaction is not None and bool(getattr(compaction, "auto_supported", lambda _ctx: False)(ctx))
    if is_main and can_compact:
        return revision, session_id
    last = _previous_done_turn(ctx.state_dir, topic_id, int(getattr(job, "job_id", 0) or 0))
    if last is None:
        return revision, session_id
    kept = last.get("status") in KEPT_STATUSES and last.get("session_kept") is True
    same_session = str(last.get("session_id") or "") == session_id
    if not is_main and can_compact and (last.get("status") in NET_STATUSES or kept) and same_session:
        # Native compaction always takes priority over rollover once a compaction line is reached,
        # so an explicit COVEY_TOPIC_ROLLOVER_TOKENS never steals a Claude Code session from /compact.
        near, tokens, window = near_window(last)
        line = net_compact_tokens()
        if near or (line and tokens >= line):
            threshold, why = (int(ROLLOVER_SHARE * window), NET_WHY) if near else (line, net_tokens_why(line))
            try:
                compaction.set_requested(ctx, int(getattr(job, "job_id", 0) or 0), tokens=tokens,
                                         threshold=threshold, why=why)
                runtime.log(f"session context net: compaction requested job=#{job.job_id} "
                            f"topic={topic_id[:12]} tokens={tokens} window={window or '-'} threshold={threshold}")
            except (OSError, ValueError) as exc:
                runtime.log(f"session context net: compaction not requested job=#{job.job_id}: {type(exc).__name__}")
            return revision, session_id
    threshold = rollover_threshold(ctx.state_dir, is_butler=is_main)
    over, tokens, window = _over_water(last, threshold) if last.get("status") in ROLLOVER_STATUSES else (False, 0, 0)
    if not over and not is_main and not can_compact and (last.get("status") in NET_STATUSES or kept) and same_session:
        # The net under an ordinary topic without Bridge-triggered native compaction:
        # - near_window (82% of window): rolls over after done/continued/waiting_user to prevent overflow.
        # - large-window line (net_compact_tokens when ROLLOVER_SHARE * window > line): rolls over after a
        #   completed turn (done) when the Harness also lacks native auto_compaction; when auto_compaction is
        #   enabled (e.g. Antigravity AGY_CLI_AUTO_COMPACT_OVERRIDE), let native auto-compaction handle it and
        #   keep only the 82% window net.
        # - a stopped/rate-limited turn with session_kept never rolls over.
        if kept:
            return revision, session_id
        near, tokens, window = near_window(last)
        line = net_compact_tokens()
        if near:
            over, threshold = True, int(ROLLOVER_SHARE * window)
        elif (not has_auto_compact and last.get("status") in ROLLOVER_STATUSES and line and window > 0
              and ROLLOVER_SHARE * window > line and tokens >= line):
            over, threshold = True, line
    if not over:
        return revision, session_id
    with runtime.session_lock:
        cleared = sessions.clear_session(ctx, revision, session_id)
    if not cleared:
        return revision, session_id
    try:
        redacted = bool(topic_redaction(ctx.state_dir, topic_id))
    except ValueError:
        redacted = False
    handoff_dir = ctx.history_path.parent / "handoff"
    try:
        write_json(
            handoff_dir / ROLLOVER_FILE,
            {
                "version": 1,
                "session_id": session_id,
                "harness_id": harness_name or str(last.get("harness_id") or last.get("backend") or ""),
                "model": str(last.get("model") or ctx.model or ""),
                "effort": str(last.get("effort") or ctx.effort or ""),
                "workdir": str(ctx.workdir),
                "workspace": str(ctx.workspace_name or ""),
                "redaction": redacted,
                "context_tokens": tokens,
                "context_window": window,
                "triggered_by_job": int(getattr(job, "job_id", 0) or 0),
                "at": time.time() if now is None else now,
            },
            ensure_ascii=False,
        )
    except OSError:
        pass
    runtime.log(
        f"session context rollover job=#{job.job_id} topic={topic_id[:12]} "
        f"tokens={tokens} window={window or '-'} threshold={threshold}"
    )
    return sessions.capture_session(ctx)


def record_rewind(
    history_path: Path,
    *,
    seq: int,
    dropped: int,
    prev_session_id: str = "",
    cutoff_time: float | None = None,
) -> None:
    """Record a Web ``edit_resend`` truncation marker so the next fresh session filters stale checkpoints."""
    try:
        write_json(
            Path(history_path).parent / "handoff" / REWOUND_FILE,
            {
                "version": 1,
                "seq": seq,
                "dropped": dropped,
                "prev_session_id": prev_session_id,
                "cutoff_time": cutoff_time,
                "at": time.time(),
            },
            ensure_ascii=False,
        )
    except OSError:
        pass


def _marker_settled(ctx, marker_at: float) -> bool:
    """Whether any turn of the topic finished with a resumable native session after ``marker_at``."""
    try:
        for rec in topic_job_records(ctx.state_dir, ctx.topic_id):
            # A stopped or rate-limited turn that kept its session (app/sessions.py keeps) counts too.
            if not rec.get("session_id") or (rec.get("native_resume_allowed") is not True
                                             and rec.get("session_kept") is not True):
                continue
            ended = (rec.get("timings") or {}).get("execution_finished") or epoch_seconds(str(rec.get("updated_at") or ""))
            if isinstance(ended, (int, float)) and ended >= marker_at:
                return True
    except (OSError, ValueError, TypeError):
        return False
    return False


def _count_dialog_rows(history_path: Path) -> int:
    count = 0
    try:
        for raw in history_lines(history_path):
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("role") in ("user", "assistant") and str(row.get("content") or "").strip():
                count += 1
    except OSError:
        return 0
    return count


def build_local_digest(
    ctx,
    topic_id: str,
    *,
    exclude_job_id: int = 0,
    cutoff_time: float | None = None,
) -> str:
    """Zero-latency structured digest from ``topic_gist`` and recent completed checkpoints."""
    bullets: list[str] = []
    try:
        gist = topic_gist.read(ctx.state_dir, topic_id)
        gist_at = float(gist.get("updated_at") or 0) if isinstance(gist, dict) else 0.0
        if cutoff_time is None or (gist_at > 0 and gist_at <= cutoff_time + 1.0):
            gist_text = topic_gist.lines(gist)
            if gist_text:
                gist_lines = [str(x).lstrip("- ").strip() for x in gist_text.splitlines()[:4] if str(x).strip()]
                if gist_lines:
                    bullets.append("话题要点：" + "；".join(gist_lines))
    except (OSError, ValueError, TypeError):
        pass
    try:
        records = [
            r for r in topic_job_records(ctx.state_dir, topic_id)
            if int(r.get("job_id") or 0) != int(exclude_job_id or 0)
            and r.get("status") in {"done", "continued"}
        ]
    except (OSError, ValueError, TypeError):
        records = []
    if cutoff_time is not None:
        filtered = []
        for rec in records:
            created = epoch_seconds(str(rec.get("created_at") or ""))
            if created is None or created <= cutoff_time + 1.0:
                filtered.append(rec)
        records = filtered
    records.sort(key=lambda r: int(r.get("job_id") or 0))
    completed_seen: list[str] = []
    files_seen: list[str] = []
    last_next = ""
    for rec in records[-MAX_DIGEST_CHECKPOINTS:]:
        cp_path = rec.get("checkpoint_path")
        cp = read_checkpoint(Path(cp_path)) if cp_path else {}
        for item in cp.get("completed") or ():
            text = cut(" ".join(str(item or "").split()), 120)
            if text and text not in completed_seen:
                completed_seen.append(text)
        delivery = checkpoint_delivery(cp) or rec.get("delivery") or {}
        if isinstance(delivery, dict):
            for f in delivery.get("files") or ():
                ft = str(f or "").strip()
                if ft and ft not in files_seen:
                    files_seen.append(ft)
        for art in cp.get("artifacts") or ():
            at = str(art or "").strip()
            if at and at not in files_seen:
                files_seen.append(at)
        nxt = cut(" ".join(str(cp.get("next_step") or "").split()), 120)
        if nxt and "收到本轮需求后更新" not in nxt:
            last_next = nxt
    if completed_seen:
        bullets.append("此前已完成关键步骤：" + "；".join(completed_seen[-6:]))
    if files_seen:
        bullets.append("涉及产物/文件：" + "、".join(files_seen[-8:]))
    if last_next:
        bullets.append("上一轮记录的下一步：" + last_next)
    return "\n".join(f"  - {b}" for b in bullets)


def _summarize_rollover(ctx, info: dict, *, harness, topics, cancel, ready, note, log) -> tuple[str, Path | None]:
    sid = str(info.get("session_id") or "")
    if not sid:
        return "", None
    summary_path = ctx.history_path.parent / "handoff" / f"rollover-summary-{sid[:12]}.md"
    try:
        cached = summary_path.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        cached = ""
    if cached:
        return cached, summary_path
    h_name = str(info.get("harness_id") or harness.spec.name)
    app = topics.apps.get(h_name) if topics is not None else None
    backend = app.backend if app is not None else harness.backend
    summarize = getattr(backend, "handoff_summary", None)
    workdir = Path(str(info.get("workdir") or ctx.workdir))
    if not callable(summarize):
        return "", None
    if ready is not None and not ready():
        return "", None
    if refused_session(ctx, h_name, sid):
        return "", None
    if getattr(ctx, "device", "") or devices.is_device_value(str(info.get("workdir") or "")):
        return "", None
    if not workdir.is_dir():
        return "", None
    try:
        redact = bool(info.get("redaction")) or bool(topic_redaction(ctx.state_dir, ctx.topic_id))
    except ValueError:
        return "", None
    base = app.harness.context if app is not None and app.harness.context is not None else ctx
    target = dataclasses.replace(
        base,
        topic_id=ctx.topic_id,
        workspace_name=str(info.get("workspace") or ctx.workspace_name),
        workdir=workdir,
        history_path=ctx.history_path,
        session_path=ctx.session_path,
        model=str(info.get("model") or base.model),
        effort=str(info.get("effort") or base.effort),
        options={**base.options, "harness_id": h_name},
    )
    if note is not None:
        try:
            note(f"上下文已达 {info.get('context_tokens')} token，正在提炼交接摘要开启轻装新会话…")
        except Exception as exc:  # A missing progress note does not invalidate the session summary.
            logging.getLogger(__name__).warning("rollover progress callback failed: %s", type(exc).__name__)
    started = time.monotonic()
    try:
        text, outcome = summarize(target, sid, SUMMARY_PROMPT, redact=redact, cancel=cancel, run_id=f"rollover-{sid[:8]}")
    except Exception as exc:  # noqa: BLE001
        text, outcome = "", f"出错（{type(exc).__name__}）"
    text = str(text or "").strip()
    if text:
        try:
            write_private_text(summary_path, text + "\n")
        except OSError:
            summary_path = None
        if note is not None:
            try:
                note(f"已提炼上下文摘要（{len(text)} 字），切换至轻装新会话继续。")
            except Exception as exc:  # A missing progress note does not invalidate the session summary.
                logging.getLogger(__name__).warning("rollover completion callback failed: %s", type(exc).__name__)
    if log is not None:
        log(
            f"rollover summary topic={ctx.topic_id[:12]} sid={sid[:12]} "
            f"{outcome} chars={len(text)} {time.monotonic() - started:.1f}s"
        )
    return text, summary_path if text else None


def recover_turn(
    ctx,
    job,
    history_snapshot: list[dict[str, Any]],
    *,
    harness,
    topics=None,
    cancel=None,
    ready=None,
    note=None,
    log=None,
    rollover_only: bool = False,
) -> tuple[list[dict[str, Any]], str]:
    """Augment a fresh native session (when no ``switch_handoff`` ran) with full transcript file + digest/summary
    whenever rollover occurred, trajectory was rewound, or earlier history exceeded ``recent_history``'s 6-round window."""
    topic_id = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
    if not topic_id or proxy_topic(ctx):
        return history_snapshot, ""
    handoff_dir = ctx.history_path.parent / "handoff"
    rollover_path = handoff_dir / ROLLOVER_FILE
    rewound_path = handoff_dir / REWOUND_FILE

    rollover = read_object(rollover_path)
    if rollover and _marker_settled(ctx, float(rollover.get("at") or 0)):
        rollover_path.unlink(missing_ok=True)
        rollover = {}

    if rollover_only and not rollover:
        return history_snapshot, ""

    rewound = read_object(rewound_path)
    if rewound and _marker_settled(ctx, float(rewound.get("at") or 0)):
        rewound_path.unlink(missing_ok=True)
        rewound = {}

    # Explicit synthetic history_snapshot in unit tests without rollover/rewind stays untouched.
    if getattr(job, "history_snapshot", None) is not None and not rollover and not rewound:
        return history_snapshot, ""

    total_rows = _count_dialog_rows(ctx.history_path)
    truncated_history = total_rows > len(history_snapshot)
    if not rollover and not rewound and not truncated_history:
        return history_snapshot, ""

    try:
        topic = read_topic(ctx) or {"topic_id": topic_id, "workspace_name": ctx.workspace_name, "workdir": str(ctx.workdir)}
    except (OSError, ValueError):
        topic = {"topic_id": topic_id, "workspace_name": ctx.workspace_name, "workdir": str(ctx.workdir)}

    try:
        transcript_path, rounds = write_transcript(ctx, topic)
    except OSError as exc:
        if log is not None:
            log(f"session recovery transcript unavailable: {type(exc).__name__}")
        return history_snapshot, ""

    cutoff = rewound.get("cutoff_time") if isinstance(rewound.get("cutoff_time"), (int, float)) else None
    digest = build_local_digest(ctx, topic_id, exclude_job_id=int(getattr(job, "job_id", 0) or 0), cutoff_time=cutoff)

    if rollover and rewound and float(rewound.get("at") or 0) >= float(rollover.get("at") or 0):
        # A trajectory rewind taken after a rollover supersedes that rollover so truncated future context never returns.
        rollover = {}

    if rollover:
        summary, summary_path = _summarize_rollover(
            ctx, rollover, harness=harness, topics=topics, cancel=cancel, ready=ready, note=note, log=log
        )
        kept = SUMMARY_ROUNDS if summary else HANDOFF_ROUNDS
        rows = recent_rounds(ctx.history_path, kept) or history_snapshot
        shown_summary = summary[:SUMMARY_CHARS] + ("…（完整摘要见摘要文件）" if len(summary) > SUMMARY_CHARS else "")
        where = f"（原文在 {summary_path}）" if summary_path else ""
        parts = [
            f"\n\n[上下文滚动精简] 上一轮上下文已达 {rollover.get('context_tokens')} token，本轮开启轻装新会话接着处理：",
        ]
        if shown_summary:
            parts.append(f"- 前序会话交接摘要{where}：\n\n{shown_summary}")
        if digest:
            parts.append(f"- 结构化进度提炼：\n{digest}")
        parts.append(
            f"- 完整会话记录：{transcript_path}（共 {rounds} 轮完整问答；上方“最近的对话”仅保留最近 {min(rounds, kept)} 轮，"
            f"每条最多 {MESSAGE_CHARS} 字）。涉及更早细节、决定或路径时请分段读取该文件。"
        )
        old_sid = str(rollover.get("session_id") or "")
        native_tx = harness.store.transcript(ctx.workdir, old_sid) if old_sid and getattr(harness, "store", None) else None
        if native_tx is not None:
            parts.append(f"- 前序原生会话记录（含工具调用细节）：{native_tx}")
        return rows, "\n".join(parts)

    if rewound:
        parts = [
            f"\n\n[历史消息编辑重跑] 用户在网页端修改了第 {rewound.get('seq')} 条历史消息并舍去了其后的旧轨迹，本轮从该节点开启新会话：",
        ]
        if digest:
            parts.append(f"- 该节点之前的结构化进度提炼：\n{digest}")
        parts.append(
            f"- 截断后的完整会话记录：{transcript_path}（共 {rounds} 轮有效历史；上方“最近的对话”展示最近几轮，"
            f"每条最多 {MESSAGE_CHARS} 字）。需要更早轮次的背景时请读取该文件；已被舍去的后续旧轨迹不再适用。"
        )
        return history_snapshot, "\n".join(parts)

    # Mid-topic session reset (after stop / error) where earlier rounds exceeded recent_history(limit=12).
    parts = [
        "\n\n[会话续接提炼与完整历史索引] 原生会话已重建，为避免丢失早期上下文，已为你整理本话题历史索引：",
    ]
    if digest:
        parts.append(f"- 历史进度提炼：\n{digest}")
    parts.append(
        f"- 完整会话记录：{transcript_path}（共 {rounds} 轮完整问答；上方“最近的对话”仅展示最近 6 轮，"
        f"每条最多 {MESSAGE_CHARS} 字）。需要更早的需求背景、约定或改动细节时请先分段读取该文件，不要凭猜测重做。"
    )
    return history_snapshot, "\n".join(parts)
