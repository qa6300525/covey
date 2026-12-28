"""统一子执行会话（SubSession）的共用派发、上下文构建、健康观测、停止清理与话题事实提取。"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any

from covey.core import model_health, project_memory, projects, subsession
from covey.core.checkpoint import checkpoint_delivery, checkpoint_steps, read_checkpoint
from covey.core.harness import RunCallbacks, RunInputs, RunRequest
from covey.core.history_storage import append_history, history_lines
from covey.core.jobs import job_key, topic_job_records
from covey.core.process import stop_group
from covey.core.redaction import topic_redaction
from covey.core.state import ensure_private_dir, read_object
from covey.core.statuses import ENDED
from covey.core.topics import remember_topic_message

HISTORY_TURNS = 12
HISTORY_CHARS = 22000

_START_LOCK = threading.Lock()
# Topics currently inside start_council / start_model_subagents validation-and-write critical section (guards TOCTOU).
_STARTING_TOPICS: set[str] = set()

_ERROR_ZH = subsession.ERROR_ZH


@dataclasses.dataclass(frozen=True)
class ContinuationTarget:
    """Immutable specification for enqueuing a sub-session ask or parent-topic continuation turn."""

    chat_id: str
    topic_id: str
    message_id: str
    text: str
    owner: str = ""
    ownership: subsession.DeliveryOwnership | None = None
    write_history: bool = False
    dedup_history: bool = False
    check_precheck: bool = False
    require_topic_match: bool = True


@contextlib.contextmanager
def claim_topic_start(topic_id: str):
    """Guard the validation-and-write critical section of start_council and start_model_subagents against TOCTOU."""
    with _START_LOCK:
        if topic_id in _STARTING_TOPICS:
            raise ValueError("当前话题正在发起讨论或子 Agent，请稍候再试")
        _STARTING_TOPICS.add(topic_id)
    try:
        yield
    finally:
        with _START_LOCK:
            _STARTING_TOPICS.discard(topic_id)


def check_redaction(state: Path, topic_id: str, action: str) -> None:
    """Fail-closed guard: model council and @-model subagents bypass the redaction relay, so a topic with
    sensitive-term redaction on (or whose setting cannot be read) must never send prompts out here."""
    try:
        redacting = bool(topic_redaction(state, topic_id))
    except ValueError:
        raise ValueError(f"本话题的敏感词脱敏配置无法读取，已禁止发起{action}，避免敏感词明文外泄") from None
    if redacting:
        raise ValueError(f"本话题开着敏感词脱敏，暂不支持发起{action}（多模型与子 Agent 不走脱敏中继，避免敏感词明文外泄）")


def human_error(code: str, detail: str = "") -> str:
    return subsession.human_error(code, detail)


def observe_subsession_health(
    state: Path,
    harness: str,
    model: str,
    *,
    ok: bool,
    error_code: str = "",
) -> None:
    """Record sub-session outcome into ``core/model_health`` under the unified failover rule."""
    should_observe, cooldown = subsession.health_observation(ok, error_code)
    if not should_observe:
        return
    model_health.observe(
        state,
        harness,
        model,
        status="responded" if ok else "failed",
        error="" if ok else error_code,
        cooldown=cooldown,
    )


def prepare_subsession_context(
    base_ctx: Any,
    backend: Any,
    state: Path,
    spec: subsession.SubSessionSpec,
    *,
    extra_options: dict[str, Any] | None = None,
) -> tuple[Any, str, str]:
    """Build an isolated ``BridgeContext`` enforcing ``spec.permission`` and normalized model/effort."""
    model_id, effort = spec.model, spec.effort
    norm = getattr(backend, "normalize_model_settings", None)
    if callable(norm):
        try:
            model_id, effort = norm(base_ctx, model_id, effort)
        except ValueError:
            effort = ""
    opts = subsession.build_options(
        getattr(base_ctx, "options", None),
        spec.permission,
        spec.harness,
        extra=extra_options,
    )
    cwd = (
        spec.workdir
        if (spec.workdir is not None and spec.workdir.is_dir())
        else getattr(base_ctx, "default_workdir", Path.cwd())
    )
    run_dir = spec.run_dir or (state / "subagents" / "runs" / spec.session_key)
    ensure_private_dir(run_dir)
    timeout = spec.budget.timeout_seconds if spec.budget.timeout_seconds > 0 else getattr(base_ctx, "timeout", 0)
    sub_ctx = dataclasses.replace(
        base_ctx,
        workdir=cwd,
        state_dir=state,
        history_path=run_dir / "history.jsonl",
        session_path=run_dir / "session_id",
        model=model_id,
        effort=effort,
        timeout=timeout,
        options=opts,
        topic_id=spec.topic_id,
        reply_to_message_id="",
        device="",
        remote_workdir="",
    )
    return sub_ctx, model_id, effort


def build_subsession_request(
    sub_ctx: Any,
    prompt: str,
    *,
    session_id: str | None = None,
    callbacks: RunCallbacks | None = None,
    stop_event: threading.Event | None = None,
    run_id: str = "",
    instructions: str = "",
) -> RunRequest:
    """Build a canonical :class:`RunRequest` for a sub-session turn."""
    return RunRequest(
        context=sub_ctx,
        prompt=prompt,
        session_id=session_id,
        on_progress=None,
        callbacks=callbacks,
        inputs=RunInputs(cancel_event=stop_event, run_id=run_id),
        instructions=instructions,
    )


def reject_subsession_question(
    data: dict[str, Any],
    control: Any,
    fallback_control: Any,
    policy: subsession.PermissionPolicy,
) -> bool:
    """Refuse interactive question prompts inside non-interactive sub-sessions."""
    if policy.allow_questions:
        return False
    req_id = data.get("request_id")
    ctrl = control or fallback_control
    if ctrl is None or req_id is None:
        return False
    try:
        ctrl.reject_question(req_id, policy.question_refusal_note)
        return True
    except Exception as exc:  # A backend may already have retired this question; keep the turn running.
        logging.getLogger(__name__).warning("subsession question rejection failed: %s", type(exc).__name__)
        return False


def close_subsession_control(ctrl: Any, label: str = "subsession") -> None:
    """Best-effort close of a backend control handle during stop/cancel."""
    if ctrl is None:
        return
    try:
        ctrl.close()
    except Exception as exc:  # The stop signal already owns cancellation; backend controls may reject close.
        logging.getLogger(__name__).warning("%s control close failed: %s", label, type(exc).__name__)


def stop_subsession_process(proc: Any, grace: float = 3.0) -> None:
    """Terminate a sub-session process group with ``stop_group``, ignoring already-exited groups."""
    try:
        stop_group(proc, grace)
    except OSError:
        pass


def history_has_message(path: Path, message_id: str) -> bool:
    """Whether ``path`` already holds a row of ``message_id`` so a continuation writes history at most once."""
    if not message_id:
        return False
    try:
        with contextlib.closing(history_lines(path, newest_first=True)) as lines:
            for line in lines:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict) and item.get("message_id") == message_id:
                    return True
    except OSError:
        return False
    return False


def enqueue_topic_continuation(
    app: Any,
    state: Path,
    target: ContinuationTarget,
    *,
    where: Any = None,
    refused_out: list[str] | None = None,
) -> Any:
    """Unified delivery-ownership enqueue pipeline for sub-session asks and parent continuations."""
    if where is None:
        remember_topic_message(Path(state), target.topic_id, target.chat_id, target.message_id)
        where = app.submission.event_context(
            app.harness.context,
            {"chat_id": target.chat_id, "message_id": target.message_id},
        )
        if target.require_topic_match and getattr(where, "topic_id", None) != target.topic_id:
            return None
    source = None
    if target.ownership is not None and target.ownership.turn_source_kind:
        source = subsession.make_turn_source(target.ownership)
    if target.check_precheck:
        precheck = getattr(app.submission, "precheck", None)
        refused = precheck(where, target.chat_id, target.message_id) if callable(precheck) else None
        if refused:
            if refused_out is not None:
                refused_out.append(str(refused))
            return None
    if target.write_history:
        if not target.dedup_history or not history_has_message(where.history_path, target.message_id):
            append_history(
                where.history_path,
                "user",
                target.text,
                {"message_id": target.message_id, "chat_id": target.chat_id},
            )
    kwargs: dict[str, Any] = {"prompt_content": target.text, "sender_id": target.owner}
    if source is not None:
        kwargs["source"] = source
    return app.submission.enqueue_chat_job(
        where,
        target.text,
        target.chat_id,
        target.message_id,
        **kwargs,
    )


def notify_sync(on_update) -> None:
    if callable(on_update):
        try:
            on_update()
        except Exception as exc:  # best-effort live sync callback
            logging.getLogger(__name__).warning("council on_update callback failed: %s", type(exc).__name__)


def topic_history_excerpt(state: Path, topic_id: str, *, exclude_last_user: bool = False) -> str:
    path = state / "topics" / str(topic_id) / "history.jsonl"
    rows: list[tuple[str, str]] = []
    for line in history_lines(path):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        role = row.get("role")
        if role not in ("user", "assistant"):
            continue
        content = str(row.get("content") or "").strip()
        if not content:
            continue
        rows.append((role, content))
    if exclude_last_user and rows and rows[-1][0] == "user":
        rows = rows[:-1]
    if not rows:
        return ""
    # Exclude the brand-new user prompt we just appended at the tail (it is passed separately).
    excerpt_rows = rows[-HISTORY_TURNS:]
    parts: list[str] = []
    total = 0
    for role, content in reversed(excerpt_rows):
        who = "用户" if role == "user" else "当前话题主模型"
        chunk = f"### {who}\n{content[:3600]}"
        if total + len(chunk) > HISTORY_CHARS and parts:
            break
        parts.append(chunk)
        total += len(chunk)
    parts.reverse()
    return "\n\n".join(parts)


def local_topic_facts(state: Path, topic_id: str) -> str:
    """Extract deterministic topic metadata, project memory, and recent job deliverables/diffs missing from history.jsonl."""
    tdata = read_object(state / "topics" / str(topic_id) / "topic.json")
    lines: list[str] = []
    ws_name = str(tdata.get("workspace_name") or "").strip()
    wdir = str(tdata.get("workdir") or "").strip()
    if ws_name or wdir:
        lines.append(f"- 工作区：{ws_name or '默认'}" + (f"（`{wdir}`）" if wdir else ""))
    place = projects.topic_project(state, topic_id)
    if place is not None:
        prec = projects.read_record(state, place.id)
        if prec:
            pname = str(prec.get("name") or "").strip()
            pgoal = str(prec.get("goal") or "").strip()
            if pname:
                lines.append(f"- 所属专项：{pname}" + (f" — 目标：{pgoal[:300]}" if pgoal else ""))
            # Same reader as an ordinary member turn, except council/@-model prompts never traverse the redaction
            # relay: lines marked ``redacted`` and settled history rows (done/superseded) are always excluded.
            mems = []
            try:
                from covey.app import project_context

                tctx = SimpleNamespace(state_dir=state, topic_id=topic_id,
                                       history_path=state / "topics" / str(topic_id) / "history.jsonl")
                found = project_context.member_record(tctx, SimpleNamespace(topic_id=topic_id))
                if found is not None:
                    mems = [m for m in project_memory.live(state, found[1], style=False)
                            if not m.get("redacted") and m.get("valid") not in project_memory.SETTLED]
            except (OSError, ValueError):  # the facts go on without the memory
                mems = []
            if mems:
                mem_lines = [f"  - {str(m.get('text') or '').strip()[:200]}" for m in mems[-6:] if str(m.get("text") or '').strip()]
                if mem_lines:
                    lines.append("- 专项共享记忆：\n" + "\n".join(mem_lines))
    ended_jobs = [r for r in topic_job_records(state, topic_id) if r.get("status") in ENDED]
    ended_jobs.sort(key=lambda r: int(r.get("job_id") or 0))
    recent_facts: list[str] = []
    for rec in ended_jobs[-4:]:
        jid = rec.get("job_id")
        mid = str(rec.get("message_id") or "")
        cp_path = state / "checkpoints" / (job_key(mid, jid) + ".json")
        cp = read_checkpoint(cp_path) if cp_path.is_file() else {}
        deliv = checkpoint_delivery(cp) if cp else {}
        steps = checkpoint_steps(cp) if cp else []
        diff_json = str(rec.get("diff_json_path") or "")
        changed_files: list[str] = []
        if diff_json and Path(diff_json).is_file():
            dobj = read_object(Path(diff_json))
            for fitem in (dobj.get("files") or ())[:8]:
                if isinstance(fitem, dict) and fitem.get("path"):
                    changed_files.append(str(fitem["path"]))
        bits: list[str] = []
        if deliv.get("summary"):
            bits.append(f"交付摘要：{str(deliv['summary'])[:220]}")
        if deliv.get("commit"):
            bits.append(f"提交：{str(deliv['commit'])[:40]}")
        if deliv.get("deployed"):
            bits.append(f"已部署：{str(deliv['deployed'])[:80]}")
        if deliv.get("verified"):
            bits.append(f"验证：{str(deliv['verified'])[:140]}")
        if changed_files:
            bits.append("改动文件：" + ", ".join(f"`{p}`" for p in changed_files))
        elif steps:
            done_steps = [
                str(s.get("title") or "")
                for s in steps
                if isinstance(s, dict) and (s.get("state") == "done" or s.get("status") == "done")
            ]
            if done_steps:
                bits.append("完成步骤：" + "；".join(done_steps[:4]))
        if bits:
            recent_facts.append(f"  - 任务 #{jid}：" + " ｜ ".join(bits))
    if recent_facts:
        lines.append("- 近期轮次产物与代码变更记录：\n" + "\n".join(recent_facts))
    return "\n".join(lines).strip()
