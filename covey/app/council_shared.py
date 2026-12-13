"""多模型讨论与受邀子 Agent 共用的只读话题事实提取、脱敏门禁与同话题发起互斥锁。"""
from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path
import threading
from types import SimpleNamespace

from covey.core import project_memory, projects
from covey.core.checkpoint import checkpoint_delivery, checkpoint_steps, read_checkpoint
from covey.core.history_storage import history_lines
from covey.core.jobs import job_key, topic_job_records
from covey.core.redaction import topic_redaction
from covey.core.state import read_object
from covey.core.statuses import ENDED

HISTORY_TURNS = 12
HISTORY_CHARS = 22000

_START_LOCK = threading.Lock()
# Topics currently inside start_council / start_model_subagents validation-and-write critical section (guards TOCTOU).
_STARTING_TOPICS: set[str] = set()

_ERROR_ZH = {
    "rate_limited": "上游限流已跳过",
    "quota_exhausted": "额度耗尽已跳过",
    "region_blocked": "地区受限已跳过",
    "authentication_error": "鉴权失败已跳过",
    "server_fault": "服务超时或故障已跳过",
    "timeout": "响应超时已跳过",
    "stopped": "已停止",
}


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
    if code in _ERROR_ZH:
        return _ERROR_ZH[code]
    if detail:
        return detail[:120]
    if code and code not in ("error", "root_failed", "unknown"):
        return code[:120]
    return "未能返回结果"


def notify_sync(on_update) -> None:
    if callable(on_update):
        try:
            on_update()
        except Exception as exc:  # best-effort live sync callback
            logging.getLogger(__name__).warning("council on_update callback failed: %s", type(exc).__name__)


def topic_history_excerpt(state: Path, topic_id: str, *, exclude_last_user: bool = False) -> str:
    path = state / "topics" / str(topic_id) / "history.jsonl"
    if not path.is_file():
        return ""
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
