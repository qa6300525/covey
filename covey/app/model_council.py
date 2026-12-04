"""话题内多模型讨论执行引擎（app/model_council.py）：在已有话题中并行邀请 1–3 个只读模型进行 1 轮独立评审或 2 轮交叉互评，并将原始讨论汇总回当前话题主模型继续定稿。

Each invited model runs ephemeral and read-only (gateway direct HTTP, Codex JudgeHome, Agy ScratchHome + READ_ONLY_SETTINGS,
or Claude plan mode). Progress is persisted per model to <state>/topics/<topic>/councils/<id>.json so WebSync pushes live updates.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed, wait as wait_futures, FIRST_COMPLETED
import dataclasses
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

from covey.app import model_probe, project_loop
from covey.app.runtime import supplement_target_of
from covey.backends.agy import bridge as agy_bridge, judge as agy_judge
from covey.backends.claude.sessions import ClaudeSessionStore
from covey.backends.codex import judge as codex_judge
from covey.backends.gateway import connection as gateway_conn
from covey.core import agy_home, gateways, model_council as store_mc, model_health, project_memory, projects, queued_inputs, subagents as core_subagents
from covey.core.attachments import message_words
from covey.core.checkpoint import checkpoint_delivery, checkpoint_steps, read_checkpoint
from covey.core.harness import AskFailed, JobCancelled, READ, RunCallbacks, RunInputs, RunRequest, TOOL_LIMIT, normalize_run_result
from covey.core.history_storage import append_history, history_lines
from covey.core.jobs import job_key, topic_job_records
from covey.core.menu_choice import harness_of
from covey.core.one_shot import run_lines
from covey.core.process import stop_group
from covey.core.process_env import child_process_env
from covey.core.protocol import STEP_TITLES
from covey.core.redaction import topic_redaction
from covey.core.state import ensure_private_dir, read_object
from covey.core.statuses import ENDED, RUNNING
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.topics import load_topic, remember_topic_message

MODEL_TIMEOUT = 180
SUBAGENT_TIMEOUT = 900
# Seconds before its time limit a running subagent is told, once, to stop and write its conclusion.
WRAP_UP_LEAD = 120
# After one subagent of a batch has ended, how long the batch waits for the others before it hands over what it has.
HANDOFF_GRACE = 90
KEPT_TOOL_CALLS = 60  # The newest tool calls a subagent's page keeps.
TOUCHED_FILES_MAX = 25  # The files a handover names; the record keeps them all.
EDIT_TITLES = frozenset({STEP_TITLES["edit"], STEP_TITLES["write"]})
WRAP_UP_WORDS = (
    "时间提醒：本次任务还剩约 {minutes} 分钟就会被强制结束。请现在停止新的改动，把手上这一处改完整，然后直接输出结论："
    "改了哪些文件、验证到哪一步、还有什么没做完。"
)
MAX_INVITED_MODELS = 6
GATEWAY_TIMEOUT = 120
STAGE0_TIMEOUT = 75
HISTORY_TURNS = 12
HISTORY_CHARS = 22000
BRIEF_CHARS = 5500
ENTRY_PROMPT_CHARS = 5000

_LOCK = threading.Lock()
_STOP_EVENTS: dict[str, threading.Event] = {}
_SUBAGENT_STOPS: dict[str, threading.Event] = {}
_SUBAGENT_CONTROLS: dict[str, Any] = {}
_SUBAGENT_PROCS: dict[str, Any] = {}
_TOPIC_SUBAGENTS: dict[str, set[str]] = {}
# A topic's batches whose thread has not ended: from the start until its last handover went to the main model (or there
# was none to make). _TOPIC_SUBAGENTS is emptied as each subagent ends, up to HANDOFF_GRACE before its handover.
_TOPIC_BATCHES: dict[str, int] = {}
# Topics currently inside start_council / start_model_subagents validation-and-write critical section (guards TOCTOU).
_STARTING_TOPICS: set[str] = set()
# Only synthesizing councils are polled. The Bridge rebuilds this set once on cold start.
_SYNTHESIS: set[tuple[Path, str, str]] = set()
# Seconds stop_group waits after each signal when the owner stops a subagent (as backends/claude/process.py close).
STOP_GRACE = 3
# A failed subagent's ``end_reason`` (data contract v37): the error codes the page has words for, others are "error".
END_REASONS = frozenset({"timeout", "rate_limited", "quota_exhausted", "server_fault", "authentication_error", "region_blocked"})


def _check_redaction(state: Path, topic_id: str, action: str) -> None:
    """Fail-closed guard: model council and @-model subagents bypass the redaction relay, so a topic with
    sensitive-term redaction on (or whose setting cannot be read) must never send prompts out here."""
    try:
        redacting = bool(topic_redaction(state, topic_id))
    except ValueError:
        raise ValueError(f"本话题的敏感词脱敏配置无法读取，已禁止发起{action}，避免敏感词明文外泄") from None
    if redacting:
        raise ValueError(f"本话题开着敏感词脱敏，暂不支持发起{action}（多模型与子 Agent 不走脱敏中继，避免敏感词明文外泄）")


def watch_synthesis(state: Path, topic: str, council: str) -> None:
    with _LOCK:
        _SYNTHESIS.add((state, topic, council))


def settle_pending(gateway, ctx) -> None:
    """Poll just the handed-off syntheses, including jobs that exited before their first runner started."""
    if getattr(gateway.runtime, 'in_runner', False):
        return
    with _LOCK:
        pending = [entry for entry in _SYNTHESIS if entry[0] == ctx.state_dir]
    for entry in pending:
        try:
            active = store_mc.settle_synthesis(*entry)
        except (OSError, ValueError) as exc:
            gateway.runtime.log(f'council synthesis poll failed id={entry[2]}: {type(exc).__name__}')
            continue
        if not active:
            with _LOCK:
                _SYNTHESIS.discard(entry)
            cards = getattr(gateway, 'council_cards', None)
            if cards is not None:
                try:
                    cards.refresh(ctx, entry[1], entry[2], create=False)
                except Exception as exc:  # noqa: BLE001
                    gateway.runtime.log(f'council card settle refresh failed id={entry[2]}: {type(exc).__name__}')


def recover_on_start(gateway, ctx) -> None:
    """After job adoption, reconcile disk-only invites and rebuild the live Bridge's synthesis watches."""
    if getattr(gateway.runtime, 'in_runner', False):
        return
    state = Path(ctx.state_dir)
    with _LOCK:
        live = set(_SUBAGENT_STOPS)
    core_subagents.interrupt_orphan_invites(state, live, gateway.runtime.log)
    for path in (state / 'topics').glob('*/councils/*.json'):
        data = read_object(path)
        if data.get('id') != path.stem:
            continue
        status = data.get('status')
        topic, council = path.parent.parent.name, path.stem
        with _LOCK:
            cold = council not in _STOP_EVENTS
        if status == 'running':
            if not cold:
                continue
            now = time.time()
            for entry in data.get('entries') or ():
                if isinstance(entry, dict) and entry.get('status') in ('pending', 'running'):
                    entry['status'] = 'skipped'
                    entry['error'] = '服务重启，讨论已中断'
                    entry['ended_at'] = now
            for msg in data.get('messages') or ():
                if isinstance(msg, dict) and msg.get('status') in ('pending', 'running'):
                    msg['status'] = 'skipped'
                    msg['error'] = '服务重启，本条发言中断'
                    msg['ended_at'] = now
            has_done_guest = (
                data.get('mode') == 'chatroom'
                and any(isinstance(m, dict) and m.get('role') == 'guest' and m.get('status') == 'done' for m in (data.get('messages') or ()))
            )
            if has_done_guest:
                data['status'] = 'awaiting_owner'
                data['stage'] = 'awaiting_owner'
                data['error'] = '服务刚重启，已完成发言均已保留，可继续插话或请主模型决断'
                data['updated_at'] = now
            else:
                data['status'] = 'stopped'
                data['stage'] = 'stopped'
                data['error'] = '服务重启，讨论已中断'
                data['ended_at'] = now
                data['updated_at'] = now
            try:
                store_mc.save_council(state, topic, data)
            except (OSError, ValueError) as exc:
                gateway.runtime.log(f'council running recovery failed id={council}: {type(exc).__name__}')
            continue
        if status == 'awaiting_owner':
            continue
        if status != 'synthesizing':
            continue
        try:
            active = store_mc.settle_synthesis(state, topic, council, cold=cold)
        except (OSError, ValueError) as exc:
            gateway.runtime.log(f'council recovery failed id={council}: {type(exc).__name__}')
            active = True  # A transient read failure can be retried by the outbox.
        if active:
            watch_synthesis(state, topic, council)


def live_subagents(topic_id: str) -> int:
    """How many @-model subagents of ``topic_id`` run in this Bridge now (its records may say more after a restart)."""
    with _LOCK:
        return len(_TOPIC_SUBAGENTS.get(topic_id) or ())


def holds_queue(topic_id: str) -> bool:
    """Whether what the owner says in ``topic_id`` waits for its @-model subagents: one runs, or a batch has not handed
    over yet (its subagents ended, its handover still to come). A Bridge restart ends both."""
    with _LOCK:
        return bool(_TOPIC_SUBAGENTS.get(topic_id)) or _TOPIC_BATCHES.get(topic_id, 0) > 0


def _batch_ended(topic_id: str) -> None:
    with _LOCK:
        left = _TOPIC_BATCHES.get(topic_id, 0) - 1
        if left > 0:
            _TOPIC_BATCHES[topic_id] = left
        else:
            _TOPIC_BATCHES.pop(topic_id, None)


def end_reason(code: str, status: str = "") -> str:
    """Why a subagent failed, as the page words it: a time limit, whatever the Harness calls it (Claude Code's
    ``background_timeout``/``settle_timeout``, a ``timed_out`` outcome), is ``timeout``; a code the page has no
    words for is ``error``."""
    if code in END_REASONS:
        return code
    if status == "timed_out" or code.endswith("_timeout"):
        return "timeout"
    return "error"

_ERROR_ZH = {
    "rate_limited": "上游限流已跳过",
    "quota_exhausted": "额度耗尽已跳过",
    "region_blocked": "地区受限已跳过",
    "authentication_error": "鉴权失败已跳过",
    "server_fault": "服务超时或故障已跳过",
    "timeout": "响应超时已跳过",
    "stopped": "已停止",
}

_ANGLE_INSTRUCTIONS = {
    "balanced": (
        "请从方案完整性、关键风险、边界条件与落地可行性四个维度做客观评审："
        "先简明肯定合理之处，再指出具体漏洞或更优替代方案，最后给出可执行的改进建议。"
    ),
    "critique": (
        "请你扮演严格的「挑刺与风险审阅者」：重点寻找方案里的隐含假设、边界漏洞、数据一致性/并发/回滚风险，"
        "直接指出最容易踩坑的地方并给出防呆或降级手段，少说客套话。"
    ),
    "architecture": (
        "请你扮演「架构与落地审阅者」：重点评估模块边界、复杂度、可维护性、演进成本与分阶段落地路径，"
        "如果能用更简单稳妥的设计达到同等目标，请给出具体方案。"
    ),
}


def _human_error(code: str, detail: str = "") -> str:
    if code in _ERROR_ZH:
        return _ERROR_ZH[code]
    if detail:
        return detail[:120]
    return "未能返回结果"


def _topic_history_excerpt(state: Path, topic_id: str, *, exclude_last_user: bool = False) -> str:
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


def _extract_gateway_text(body: str) -> str:
    try:
        data = json.loads(body)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    direct = data.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    out_chunks: list[str] = []
    for item in data.get("output") or ():
        if not isinstance(item, dict):
            continue
        if item.get("type") == "message":
            for part in item.get("content") or ():
                if isinstance(part, dict):
                    txt = part.get("text")
                    if isinstance(txt, str) and txt.strip():
                        out_chunks.append(txt.strip())
    if out_chunks:
        return "\n\n".join(out_chunks)
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            return msg["content"].strip()
    return ""


def _call_gateway(gateway, model: str, system: str, prompt: str, *, timeout: int = GATEWAY_TIMEOUT) -> tuple[bool, str, str]:
    try:
        key = gateway_conn.api_key(gateway)
    except ValueError:
        return False, "", "authentication_error"
    if not key:
        return False, "", "authentication_error"
    bare = model[len(gateway.prefix):] if gateway.prefix and model.startswith(gateway.prefix) else model
    payload = json.dumps({
        "model": bare,
        "instructions": system,
        "input": prompt,
        "max_output_tokens": 2048,
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        gateway.url() + "/v1/responses",
        data=payload,
        method="POST",
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            **gateway.header_dict(),
        },
    )
    try:
        with gateway_conn.NO_REDIRECT.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            body = resp.read(512 * 1024).decode("utf-8", "replace")
            if 200 <= status < 300:
                text = _extract_gateway_text(body)
                if text:
                    return True, text, ""
                return False, "", "bad_output"
            return False, "", model_probe._classify_text("codex", body, status_code=status, gateway=gateway)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(128 * 1024).decode("utf-8", "replace")
        except OSError:
            body = ""
        code = model_probe._classify_text("codex", body, status_code=exc.code, gateway=gateway)
        return False, "", code if code != "root_failed" else "server_fault"
    except TimeoutError:
        return False, "", "timeout"
    except (OSError, urllib.error.URLError):
        return False, "", "server_fault"


def ask_council_model(
    env,
    state: Path,
    harness: str,
    model: str,
    system: str,
    prompt: str,
    *,
    workdir: Path | None = None,
    timeout: int = MODEL_TIMEOUT,
) -> tuple[bool, str, str]:
    """Run one read-only ephemeral turn on ``(harness, model)`` and return ``(ok, text, error_code)``."""
    harness = str(harness or "").strip().lower()
    model = str(model or "").strip()
    ok, text, code = False, "", "root_failed"

    gateway = gateways.for_model(harness, model) if harness in ("codex", "pi") else None
    if gateway is not None:
        ok, text, code = _call_gateway(gateway, model, system, prompt, timeout=min(timeout, GATEWAY_TIMEOUT))
    else:
        base_env = child_process_env(Path.cwd())
        exe, default_dir = model_probe._executable(env.topics, harness, base_env)
        cwd = workdir if (workdir is not None and workdir.is_dir()) else default_dir
        proc_env = child_process_env(cwd)
        if not exe:
            ok, text, code = False, "", "root_failed"
        elif harness == "agy":
            if not agy_home.signed_in(proc_env):
                ok, text, code = False, "", "authentication_error"
            else:
                try:
                    line = json.dumps({"event": "user", "message": {"content": f"{system}\n\n{prompt}"}}, ensure_ascii=False) + "\n"
                    settings = agy_bridge.READ_ONLY_SETTINGS
                    cmd = [exe, "--output-format", "stream-json", "--input-format", "stream-json",
                           "--disable-slash-commands", "--model", model,
                           "--settings", json.dumps(settings, separators=(",", ":"))]
                    with agy_home.ScratchHome(state / "tmp", proc_env) as home:
                        rows = run_lines(cmd, line, env={**proc_env, "HOME": str(home)}, cwd=str(cwd),
                                         limit=timeout, done=lambda row: row.get("event") == "result", skip=("oauth2",))
                    text = agy_judge.answer_of(rows)
                    ok, code = True, ""
                except AskFailed as exc:
                    reason = str(exc.reason or "")
                    detail = str(exc.detail or "")
                    code = "timeout" if reason == "timeout" else model_probe._classify_text("agy", detail or reason)
                    ok, text = False, ""
        elif harness == "codex":
            try:
                flags = [part for flag in codex_judge.FLAGS for part in ("-c", flag)]
                cmd = [exe, "exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "--color", "never",
                       "--json", "-m", model, *flags, "-c", "developer_instructions=" + json.dumps(system), "-"]
                with codex_judge.JudgeHome(state, proc_env) as home_env:
                    rows = run_lines(cmd, prompt, env=home_env, cwd=str(cwd), limit=timeout,
                                     done=lambda row: row.get("type") in ("turn.completed", "turn.failed", "error"))
                text = codex_judge.answer_of(rows)
                ok, code = True, ""
            except AskFailed as exc:
                reason = str(exc.reason or "")
                detail = str(exc.detail or "")
                code = "timeout" if reason == "timeout" else model_probe._classify_text("codex", detail or reason)
                ok, text = False, ""
        elif harness == "claude":
            try:
                proc = subprocess.run(
                    [exe, "-p", "--output-format", "text", "--no-session-persistence",
                     "--permission-mode", "plan", "--model", model, "--append-system-prompt", system],
                    input=prompt,
                    cwd=str(cwd),
                    env=proc_env,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
                out = str(proc.stdout or "").strip()
                if proc.returncode == 0 and out:
                    ok, text, code = True, out, ""
                else:
                    err = ((proc.stderr or "") + "\n" + out).strip()
                    ok, text, code = False, "", model_probe._classify_text("claude", err)
            except subprocess.TimeoutExpired:
                ok, text, code = False, "", "timeout"
            except OSError:
                ok, text, code = False, "", "root_failed"

    if code in model_health.FAILOVER_CODES or ok:
        model_health.observe(
            state,
            harness,
            model,
            status="responded" if ok else "failed",
            error="" if ok else code,
            cooldown=not ok and code in model_health.FAILOVER_CODES,
        )
    return ok, text, code


def _local_topic_facts(state: Path, topic_id: str) -> str:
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
                from types import SimpleNamespace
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
                mem_lines = [f"  - {str(m.get('text') or '').strip()[:200]}" for m in mems[-6:] if str(m.get("text") or "").strip()]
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


def _run_stage0_explorer(
    env,
    app,
    state: Path,
    topic_id: str,
    topic_title: str,
    local_facts: str,
    history_excerpt: str,
    user_prompt: str,
    workdir: Path | None,
    stop_event: threading.Event,
) -> str:
    """Stage 0: ask the topic's bound local CLI model (read-only) to gather workspace/codebase facts before council Round 1."""
    if stop_event.is_set() or workdir is None or not workdir.is_dir():
        return local_facts
    tdata = read_object(state / "topics" / str(topic_id) / "topic.json")
    harness = str(tdata.get("harness_id") or getattr(getattr(app, "spec", None), "name", "") or "").strip().lower()
    ctx = getattr(getattr(app, "harness", None), "context", None)
    model = str(tdata.get("model") or getattr(ctx, "model", "") or "").strip()
    if harness not in ("codex", "agy", "claude") or not model:
        return local_facts
    if harness in ("codex", "pi") and gateways.for_model(harness, model) is not None:
        # Pure HTTP gateway has no local file tools; deterministic local facts already cover topic state.
        return local_facts
    sys_prompt = (
        "你是本话题的主模型背景收集助手（Stage 0：评审前事实备料，严格只读）。"
        "主人即将邀请多个外部模型评审下面的问题，但受邀模型看不到你此前调用工具读过的本地源码与配置。"
        "请你快速只读检索或查看与问题直接相关的关键源码/配置文件（最多做 2–4 次精准只读查看，不要发散），"
        "输出一份客观紧凑的《评审背景事实包》（控制在 600–1500 字）：\n"
        "1. 相关核心模块路径、函数/数据结构与当前实现机制；\n"
        "2. 关键配置项、运行状态或约束边界；\n"
        "3. 最核心的简短代码摘录（如有必要）。\n"
        "注意：只陈述客观代码与系统事实，不要替受邀模型下评审结论。"
    )
    usr_parts = [f"# 当前话题：{topic_title or '未命名话题'}"]
    if local_facts:
        usr_parts.append(f"## 已知话题与产物元数据\n{local_facts}")
    if history_excerpt:
        usr_parts.append(f"## 近期对话摘录\n{history_excerpt[:6000]}")
    usr_parts.append(f"## 即将发起多模型讨论的问题\n{user_prompt}")
    ok, explored, _ = ask_council_model(
        env, state, harness, model, sys_prompt, "\n\n".join(usr_parts), workdir=workdir, timeout=STAGE0_TIMEOUT
    )
    if ok and explored.strip():
        if local_facts:
            return f"{local_facts}\n\n{explored.strip()}"[:BRIEF_CHARS]
        return explored.strip()[:BRIEF_CHARS]
    return local_facts


def _round1_prompts(
    topic_title: str,
    history_excerpt: str,
    user_prompt: str,
    angle: str,
    context_brief: str = "",
) -> tuple[str, str]:
    angle_guide = _ANGLE_INSTRUCTIONS.get(angle, _ANGLE_INSTRUCTIONS["balanced"])
    system = (
        "你正受邀参与一个多模型方案评审讨论（第 1 轮：独立评审）。"
        "你是只读评审者，请直接基于给出的背景事实包、对话上下文与问题给出高质量、结构化、务实的中文评审意见。"
        f"\n{angle_guide}\n"
        "输出要求：使用清晰的 Markdown 小标题或要点（建议 300–900 字），直击重点，避免空话。"
    )
    parts = [f"# 当前话题：{topic_title or '未命名话题'}"]
    if context_brief:
        parts.append(f"## 主模型整理的工作区与背景事实包\n{context_brief[:BRIEF_CHARS]}")
    if history_excerpt:
        parts.append(f"## 话题已有上下文\n{history_excerpt}")
    parts.append(f"## 本次请你评审/讨论的问题\n{user_prompt}")
    return system, "\n\n".join(parts)


def _round2_prompts(
    topic_title: str,
    history_excerpt: str,
    user_prompt: str,
    my_label: str,
    my_r1: str,
    others_r1: list[tuple[str, str]],
    context_brief: str = "",
) -> tuple[str, str]:
    system = (
        "你正参与多模型方案评审讨论的第 2 轮（交叉互评与收敛）。"
        "你已经看过自己的第 1 轮观点以及其他模型的第 1 轮观点。"
        "请聚焦：\n"
        "1. **认同与吸收**：其他模型指出了哪些你有价值但漏掉的点；\n"
        "2. **分歧与反驳**：如果你不同意其他模型的某项判断，结合背景事实说明理由；如果你修正了自己第 1 轮的看法，也请明确说明；\n"
        "3. **收敛建议**：给出你最终推荐的方案要点（控制在 250–700 字，避免重复第 1 轮已经说过的背景）。"
    )
    parts = [f"# 当前话题：{topic_title or '未命名话题'}"]
    if context_brief:
        parts.append(f"## 主模型整理的工作区与背景事实包\n{context_brief[:3500]}")
    if history_excerpt:
        parts.append(f"## 话题已有上下文（摘要）\n{history_excerpt[:8000]}")
    parts.append(f"## 用户原问题\n{user_prompt}")
    parts.append(f"## 你（{my_label}）的第 1 轮观点\n{my_r1[:ENTRY_PROMPT_CHARS]}")
    other_blocks = [f"### {label} 的第 1 轮观点\n{body[:ENTRY_PROMPT_CHARS]}" for label, body in others_r1]
    parts.append("## 其他受邀模型的第 1 轮观点\n" + "\n\n".join(other_blocks))
    return system, "\n\n".join(parts)


def _chatroom_transcript(record: dict[str, Any], *, max_chars: int = 12000) -> str:
    """Format completed chatroom bubbles so stateless fallback models or resumed turns have exact shared context."""
    chunks: list[str] = []
    agenda = record.get("agenda") if isinstance(record.get("agenda"), dict) else None
    if agenda:
        pts = "\n".join(f"  {i}. {p}" for i, p in enumerate(agenda.get("focus_points") or (), 1))
        chunks.append(f"### 议题拆解：{agenda.get('title') or ''}\n{agenda.get('summary') or ''}" + (f"\n讨论焦点：\n{pts}" if pts else ""))
    for m in record.get("messages") or ():
        if not isinstance(m, dict) or m.get("status") != "done" or not str(m.get("body") or "").strip():
            continue
        role = m.get("role")
        who = "主持人" if role == "moderator" else ("用户（插话）" if role == "owner" else str(m.get("speaker_label") or m.get("speaker_key") or "受邀模型"))
        rep = f"（回应 {m['reply_to']}）" if m.get("reply_to") else ""
        chunks.append(f"### {who}{rep}\n{str(m.get('body') or '')[:2400]}")
    text = "\n\n".join(chunks)
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


_REPLY_TAG_RE = re.compile(r"^\s*(?:\[回应[:：]\s*([^\]\n]{1,40})\]|【回应[:：]\s*([^】\n]{1,40})】|↪\s*回应\s*([^\s:：]{1,40})[:：]?)\s*", re.MULTILINE)


def _parse_reply_to(body: str, peer_labels: list[str], default_reply_to: str = "") -> tuple[str, str]:
    raw = str(body or "").strip()
    m = _REPLY_TAG_RE.match(raw)
    if m:
        named = next((g.strip() for g in m.groups() if g and g.strip()), "")
        cleaned = raw[m.end():].strip() or raw
        for pl in peer_labels:
            if named.lower() in pl.lower() or pl.lower() in named.lower():
                return pl, cleaned
        return named[:40], cleaned
    return default_reply_to, raw


def _parse_framing_output(raw: str, fallback_prompt: str) -> dict[str, Any]:
    """Extract structured ``{title, summary, focus_points}`` from moderator framing text (JSON or Markdown fallback)."""
    text = str(raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidate = fence.group(1) if fence else (text if text.startswith("{") and text.endswith("}") else "")
    if candidate:
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                pts = [str(x).strip()[:200] for x in (obj.get("focus_points") or ()) if str(x).strip()][:4]
                title = str(obj.get("title") or "").strip()[:48]
                summary = str(obj.get("summary") or "").strip()[:1200]
                if title or summary or pts:
                    return {
                        "title": title or fallback_prompt.splitlines()[0][:28],
                        "summary": summary,
                        "focus_points": pts,
                    }
        except ValueError:
            pass
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    bullets: list[str] = []
    para: list[str] = []
    for ln in lines:
        b = re.match(r"^(?:[-*•]|\d+[.、)])\s*(.+)$", ln)
        if b and len(bullets) < 4:
            bullets.append(b.group(1).strip()[:200])
        elif not ln.startswith("#") and len(para) < 3:
            para.append(ln)
    return {
        "title": fallback_prompt.splitlines()[0][:28] or "多模型讨论",
        "summary": " ".join(para)[:800],
        "focus_points": bullets[:4],
    }


def _run_moderator_framing(
    env,
    app,
    state: Path,
    topic_id: str,
    topic_title: str,
    local_facts: str,
    history_excerpt: str,
    user_prompt: str,
    workdir: Path | None,
    stop_event: threading.Event,
    *,
    council_id: str = "",
    moderator: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    """Step 1 of chatroom: host/moderator model frames the agenda (title, summary, focus_points) and codebase facts in one read-only pass."""
    default_agenda = {
        "title": " ".join(user_prompt.splitlines()[0].split())[:28] or "多模型方案讨论",
        "summary": "请围绕主人提出的核心问题，结合当前话题上下文分别给出独立方案与风险权衡。",
        "focus_points": [],
    }
    if stop_event.is_set():
        return default_agenda, local_facts
    mod = moderator if isinstance(moderator, dict) else {}
    tdata = read_object(state / "topics" / str(topic_id) / "topic.json")
    harness = str(mod.get("harness") or tdata.get("harness_id") or getattr(getattr(app, "spec", None), "name", "") or "").strip().lower()
    ctx = getattr(getattr(app, "harness", None), "context", None)
    model = str(mod.get("model") or tdata.get("model") or getattr(ctx, "model", "") or "").strip()
    if harness not in ("codex", "agy", "claude", "maso") or not model:
        return default_agenda, local_facts
    if harness in ("codex", "pi") and gateways.for_model(harness, model) is not None:
        return default_agenda, local_facts

    sys_prompt = (
        "你是本场多模型讨论聊天室的「主持人」（严格只读）。"
        "请根据主人的问题与工作区上下文（必要时最多做 2–3 次精准只读文件查看），把讨论议题梳理清楚，避免受邀模型跑偏或缺少代码事实。\n"
        "请严格输出一个 JSON 代码块（```json ... ```），格式如下：\n"
        "{\n"
        '  "title": "20字以内的讨论主题短标题",\n'
        '  "summary": "客观简明的背景事实与代码约束（200–600字，只陈述事实，不替大家下结论）",\n'
        '  "focus_points": ["具体争议/权衡焦点 1", "具体争议/权衡焦点 2", "具体争议/权衡焦点 3"]\n'
        "}"
    )
    usr_parts = [f"# 当前话题：{topic_title or '未命名话题'}"]
    if local_facts:
        usr_parts.append(f"## 已知话题与产物元数据\n{local_facts}")
    if history_excerpt:
        usr_parts.append(f"## 近期对话摘录\n{history_excerpt[:6000]}")
    usr_parts.append(f"## 主人发起讨论的问题\n{user_prompt}")
    usr_text = "\n\n".join(usr_parts)
    if harness == "maso":
        ok, out, _, _ = run_council_guest_turn(
            env,
            state,
            council_id or "mod",
            0,
            {"key": str(mod.get("key") or f"{harness}:{model}"), "harness": harness, "model": model, "label": str(mod.get("label") or model)},
            sys_prompt,
            usr_text,
            workdir=workdir,
            stop_event=stop_event,
        )
    else:
        ok, out, _ = ask_council_model(
            env, state, harness, model, sys_prompt, usr_text, workdir=workdir, timeout=STAGE0_TIMEOUT
        )
    if not ok or not out.strip():
        return default_agenda, local_facts
    agenda = _parse_framing_output(out, user_prompt)
    brief = local_facts
    if agenda.get("summary"):
        brief = (f"{local_facts}\n\n### 主持人梳理的背景与约束\n{agenda['summary']}" if local_facts else agenda["summary"])[:BRIEF_CHARS]
    return agenda, brief


def run_council_guest_turn(
    env,
    state: Path,
    council_id: str,
    slot_idx: int,
    part: dict[str, str],
    system: str,
    prompt: str,
    *,
    prev_sid: str = "",
    transcript_fallback: str = "",
    workdir: Path | None = None,
    stop_event: threading.Event | None = None,
    timeout: int = MODEL_TIMEOUT,
) -> tuple[bool, str, str, str]:
    """Run one read-only chatroom turn for ``part``, continuing its native session ``prev_sid`` when supported.
    Returns ``(ok, text, error_code, new_session_id)``."""
    harness = str(part.get("harness") or "").strip().lower()
    model_id = str(part.get("model") or "").strip()
    stop_ev = stop_event or threading.Event()
    if stop_ev.is_set():
        return False, "", "stopped", prev_sid

    target_app = (getattr(getattr(env, "topics", None), "apps", None) or {}).get(harness)
    backend = getattr(getattr(target_app, "harness", None), "backend", None)
    base_tctx = getattr(getattr(target_app, "harness", None), "context", None)
    is_http_gateway = harness in ("codex", "pi") and gateways.for_model(harness, model_id) is not None

    # Use native read-only backend session continuation when a full HarnessBackend is wired and ask_council_model isn't mocked
    use_backend = (
        backend is not None
        and base_tctx is not None
        and callable(getattr(backend, "run", None))
        and hasattr(base_tctx, "options")
        and not is_http_gateway
        and getattr(ask_council_model, "__module__", "") == __name__
    )
    if not use_backend:
        full_prompt = f"{transcript_fallback}\n\n{prompt}".strip() if (prev_sid or transcript_fallback) else prompt
        ok, txt, code = ask_council_model(env, state, harness, model_id, system, full_prompt, workdir=workdir, timeout=timeout)
        return ok, txt, code, ""

    effort = str(getattr(base_tctx, "effort", "") or "")
    norm = getattr(backend, "normalize_model_settings", None)
    if callable(norm):
        try:
            model_id, effort = norm(base_tctx, model_id, effort)
        except ValueError:
            effort = ""

    clean_opts = {
        k: v for k, v in dict(base_tctx.options or {}).items()
        if k not in (TOOL_LIMIT, "mcp_config", "fork_session", "fork_at", "resume_at")
    }
    if harness == "maso":
        opts = {**{k: v for k, v in clean_opts.items() if k == "maso_port"}, TOOL_LIMIT: READ}
        guest_topic_id = ""
    elif harness == "codex":
        opts = {**clean_opts, TOOL_LIMIT: READ, "sandbox": "read-only"}
        guest_topic_id = ""
    elif harness == "agy":
        opts = {**clean_opts, TOOL_LIMIT: READ}
        guest_topic_id = f"council-{council_id}-{slot_idx}"
    else:
        opts = {**clean_opts, TOOL_LIMIT: READ}
        guest_topic_id = ""

    cwd = workdir if (workdir is not None and workdir.is_dir()) else getattr(base_tctx, "default_workdir", Path.cwd())
    guest_dir = state / "subagents" / "runs" / f"council-{council_id}-{slot_idx}"
    ensure_private_dir(guest_dir)
    sub_ctx = dataclasses.replace(
        base_tctx,
        workdir=cwd,
        state_dir=state,
        history_path=guest_dir / "history.jsonl",
        session_path=guest_dir / "session_id",
        model=model_id,
        effort=effort,
        timeout=timeout,
        options=opts,
        topic_id=guest_topic_id,
        reply_to_message_id="",
        device="",
        remote_workdir="",
    )

    def _invoke_once(sid_in: str | None, usr_prompt: str) -> tuple[bool, str, str, str]:
        seen_sid = [sid_in or ""]
        streamed = [""]
        ctrl_ref: list[Any] = [None]

        def _on_session(sid: str) -> None:
            if sid and str(sid).strip():
                seen_sid[0] = str(sid).strip()

        def _on_control(ctrl: Any) -> None:
            ctrl_ref[0] = ctrl
            if stop_ev.is_set() and ctrl is not None:
                try:
                    ctrl.close()
                except Exception:  # noqa: BLE001
                    pass

        def _on_event(kind: str, data: dict[str, Any], control: Any = None) -> None:
            if kind in ("question", "user_question"):
                req_id = data.get("request_id")
                c = control or ctrl_ref[0]
                if c is not None and req_id is not None:
                    try:
                        c.reject_question(req_id, "当前在多模型讨论聊天室只读模式发言，无需弹窗提问，请直接给出你的观点。")
                    except Exception:  # noqa: BLE001
                        pass
                return
            if kind == "answer_snapshot":
                atext = str(data.get("text") or "").replace("\x00", "").strip()
                if atext:
                    streamed[0] = atext[:12000]

        ro_system = (
            system
            + "\n\n【严格只读约束】你正处于多模型讨论聊天室发言，只能只读查看代码或文件，严禁修改任何文件、严禁执行写操作命令或调用提问弹窗。"
        )
        res = normalize_run_result(
            backend.run(
                RunRequest(
                    context=sub_ctx,
                    prompt=usr_prompt,
                    session_id=sid_in or None,
                    on_progress=None,
                    callbacks=RunCallbacks(event=_on_event, session=_on_session, control=_on_control, process=None),
                    inputs=RunInputs(cancel_event=stop_ev, run_id=str(uuid.uuid4())),
                    instructions=ro_system,
                )
            )
        )
        if res.session_id:
            seen_sid[0] = str(res.session_id).strip()
        outcome = res.outcome
        fail_code = str(getattr(outcome, "error_code", "") or "")
        final_text = str(res.text or streamed[0] or "").replace("\x00", "").strip()
        if not res.is_error and final_text:
            model_health.observe(state, harness, model_id, status="responded", error="", cooldown=False)
            return True, final_text, "", seen_sid[0]
        if fail_code in model_health.FAILOVER_CODES:
            model_health.observe(state, harness, model_id, status="failed", error=fail_code, cooldown=True)
        return False, "", fail_code or "error", seen_sid[0]

    ok, text, code, new_sid = _invoke_once(prev_sid or None, prompt)
    if not ok and prev_sid and not stop_ev.is_set() and transcript_fallback:
        # Session expired or resume rejected: transparently replay with chatroom transcript on a fresh session
        ok, text, code, new_sid = _invoke_once(None, f"{transcript_fallback}\n\n{prompt}")
    return ok, text, code, new_sid


def _chatroom_synthesis_prompt(record: dict[str, Any]) -> str:
    user_prompt = str(record.get("prompt") or "")
    transcript = _chatroom_transcript(record, max_chars=18000)
    return (
        f"主人在本话题发起了「多模型讨论聊天室」，原问题如下：\n\n"
        f"> {user_prompt}\n\n"
        f"以下是主持人议题拆解、各受邀模型的立论与交锋、以及主人中途插话追问的完整聊天室记录：\n\n{transcript}\n\n"
        "请你作为本话题的主模型（讨论主持人），综合上述所有交锋观点与主人的插话意图，输出最终拍板决断结论，结构清晰：\n"
        "1. **最终决断方案**（直接给出明确可执行的推荐方案）\n"
        "2. **各方核心共识**\n"
        "3. **关键分歧与取舍理由**（点名说明哪位模型提出了什么观点、为何采纳或舍弃）\n"
        "4. **落地步骤 / 待确认项**（如有）"
    )


def _synthesis_prompt(record: dict[str, Any]) -> str:
    if record.get("mode") == "chatroom" and record.get("messages"):
        return _chatroom_synthesis_prompt(record)
    user_prompt = str(record.get("prompt") or "")
    rounds = int(record.get("rounds") or 1)
    entries = record.get("entries") or []
    sections: list[str] = []
    for rnd in range(1, rounds + 1):
        rnd_entries = [e for e in entries if int(e.get("round") or 1) == rnd]
        if not rnd_entries:
            continue
        title = "第 1 轮 · 独立评审" if rnd == 1 else "第 2 轮 · 交叉互评与修正"
        lines = [f"### {title}"]
        for e in rnd_entries:
            label = str(e.get("label") or e.get("key") or "")
            if e.get("status") == "done" and str(e.get("body") or "").strip():
                lines.append(f"#### {label}\n{str(e.get('body') or '')[:ENTRY_PROMPT_CHARS]}")
            else:
                reason = str(e.get("error") or e.get("status") or "未完成")
                lines.append(f"#### {label}\n（未参与本轮：{reason}）")
        sections.append("\n\n".join(lines))
    joined = "\n\n".join(sections)
    return (
        f"主人在本话题发起了多模型讨论（共 {rounds} 轮），原问题如下：\n\n"
        f"> {user_prompt}\n\n"
        f"以下是受邀模型的完整讨论记录：\n\n{joined}\n\n"
        "请你作为本话题的主模型，结合我们已有的上下文与上述各模型的评审意见，为主人输出最终定稿结论，结构清晰：\n"
        "1. **推荐定稿方案**（清晰可执行）\n"
        "2. **各方共识**\n"
        "3. **关键分歧与取舍**（明确说明哪个模型提出了什么、为什么采纳或不采纳）\n"
        "4. **待拍板项 / 下一步**（如有）"
    )


def _update_entry(record: dict[str, Any], rnd: int, key: str, **fields: Any) -> None:
    for entry in record.get("entries") or ():
        if int(entry.get("round") or 1) == rnd and str(entry.get("key") or "") == key:
            entry.update(fields)
            break
    record["updated_at"] = time.time()


def _notify_sync(on_update) -> None:
    if on_update is not None:
        try:
            on_update()
        except Exception as exc:  # never break council execution on sync wakeup
            logging.getLogger(__name__).warning("council sync wakeup failed: %s", type(exc).__name__)


def _run_round(
    env,
    state: Path,
    topic_id: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    stop_event: threading.Event,
    rnd: int,
    tasks: list[tuple[dict[str, str], str, str]],
    workdir: Path | None,
    on_update,
) -> dict[str, str]:
    """Run one round of model calls in parallel, persisting each model's result as soon as it finishes."""
    if not tasks:
        return {}
    succeeded: dict[str, str] = {}

    def _one(part: dict[str, str], sys_p: str, usr_p: str) -> tuple[str, bool, str, str, float]:
        t0 = time.monotonic()
        if stop_event.is_set():
            return str(part["key"]), False, "", "stopped", 0.0
        ok, text, code = ask_council_model(
            env, state, str(part["harness"]), str(part["model"]), sys_p, usr_p, workdir=workdir
        )
        return str(part["key"]), ok, text, code, round(time.monotonic() - t0, 1)

    with ThreadPoolExecutor(max_workers=min(3, len(tasks))) as pool:
        futs = {pool.submit(_one, part, sys_p, usr_p): part["key"] for part, sys_p, usr_p in tasks}
        for fut in as_completed(futs):
            try:
                key, ok, text, code, secs = fut.result()
            except Exception as exc:  # Isolate one failed participant and settle its entry with its siblings.
                key, ok, text, code, secs = futs[fut], False, "", "error", 0.0
                env.runtime.log(f"council round {rnd} participant failed: {type(exc).__name__}")
            now = time.time()
            with rec_lock:
                if stop_event.is_set() and not ok:
                    _update_entry(record, rnd, key, status="skipped", ended_at=now, seconds=secs, error="已停止")
                elif ok:
                    succeeded[key] = text
                    _update_entry(record, rnd, key, status="done", ended_at=now, seconds=secs, body=text, error="")
                else:
                    _update_entry(record, rnd, key, status="failed", ended_at=now, seconds=secs, error=_human_error(code))
                store_mc.save_council(state, topic_id, record)
            _notify_sync(on_update)
    return succeeded


def _enqueue_council_synthesis(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    owner: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    stop_event: threading.Event,
    on_update,
) -> bool:
    """Transition ``record`` to ``synthesizing`` and enqueue the synthesis job on the host topic."""
    council_id = str(record["id"])
    with rec_lock:
        if stop_event.is_set():
            record["status"] = "stopped"
            record["stage"] = "stopped"
            record["ended_at"] = time.time()
            record["updated_at"] = record["ended_at"]
            store_mc.save_council(state, topic_id, record)
            _notify_sync(on_update)
            return False
        record["status"] = "synthesizing"
        record["stage"] = "synthesizing"
        record["updated_at"] = time.time()
        synth_prompt = _synthesis_prompt(record)
        store_mc.save_council(state, topic_id, record)
    _notify_sync(on_update)

    latest_disk = store_mc.load_council(state, topic_id, council_id)
    if stop_event.is_set() or (latest_disk is not None and latest_disk.get("status") != "synthesizing"):
        return False

    mod = record.get("moderator") if isinstance(record.get("moderator"), dict) else {}
    if mod.get("custom") and mod.get("harness") and mod.get("model"):
        mod_part = {
            "key": str(mod.get("key") or f"{mod['harness']}:{mod['model']}"),
            "harness": str(mod["harness"]),
            "model": str(mod["model"]),
            "label": str(mod.get("label") or mod["model"]),
        }
        tdata = read_object(state / "topics" / str(topic_id) / "topic.json")
        raw_dir = str(tdata.get("workdir") or getattr(getattr(app, "harness", None), "context", None) and getattr(app.harness.context, "workdir", "") or "").strip()
        mod_workdir = Path(raw_dir) if raw_dir else None

        def _custom_mod_worker() -> None:
            sys_synth = (
                "你是本场多模型讨论聊天室的指定「主持人」（严格只读）。"
                "请综合各位嘉宾的立论、交锋以及主人的插话偏好，输出结构清晰、可直接执行的最终拍板方案（注明共识结论、采纳取舍与少数派风险提醒）。"
            )
            ok_m, out_m, code_m, _ = run_council_guest_turn(
                env, state, council_id, 0, mod_part, sys_synth, synth_prompt, workdir=mod_workdir, stop_event=stop_event
            )
            now_done = time.time()
            with _LOCK:
                cur = store_mc.load_council(state, topic_id, council_id)
                if cur is None or cur.get("status") == "stopped":
                    return
                if ok_m and out_m.strip():
                    verdict = out_m.strip()
                    store_mc.append_message(
                        cur,
                        role="moderator",
                        speaker_key="moderator",
                        speaker_label=f"{mod_part['label']}（主持决断）",
                        harness=mod_part["harness"],
                        stage="done",
                        rnd=int(cur.get("current_round") or 2),
                        status="done",
                        body=verdict,
                        now=now_done,
                    )
                    cur["status"] = "done"
                    cur["stage"] = "done"
                    cur["ended_at"] = now_done
                    cur["updated_at"] = now_done
                    store_mc.save_council(state, topic_id, cur)
                    synth_msg_id = f"web-council-synth-{council_id}"
                    remember_topic_message(state, topic_id, chat, synth_msg_id)
                    where_m = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": synth_msg_id})
                    append_history(
                        where_m.history_path,
                        "assistant",
                        f"**[讨论室主持决断 · {mod_part['label']}]**\n\n{verdict}",
                        {"message_id": synth_msg_id, "chat_id": chat},
                    )
                else:
                    cur["status"] = "failed"
                    cur["stage"] = "failed"
                    cur["ended_at"] = now_done
                    cur["updated_at"] = now_done
                    cur["error"] = f"指定主持模型（{mod_part['label']}）决断失败：{_human_error(code_m)}"
                    store_mc.save_council(state, topic_id, cur)
            _notify_sync(on_update)

        threading.Thread(target=_custom_mod_worker, name=f"council-mod-{council_id[:12]}", daemon=True).start()
        return True

    synth_msg_id = f"web-council-synth-{council_id}"
    remember_topic_message(state, topic_id, chat, synth_msg_id)
    where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": synth_msg_id})
    queued = app.submission.enqueue_chat_job(
        where,
        synth_prompt,
        chat,
        synth_msg_id,
        prompt_content=synth_prompt,
        sender_id=owner,
    )
    with rec_lock:
        latest_after = store_mc.load_council(state, topic_id, council_id)
        if stop_event.is_set() or (latest_after is not None and latest_after.get("status") == "stopped"):
            return False
        if queued is not None:
            record["synth_job_id"] = str(queued.job_id)
            record["updated_at"] = time.time()
        else:
            record["status"] = "failed"
            record["stage"] = "failed"
            record["ended_at"] = time.time()
            record["updated_at"] = record["ended_at"]
            record["error"] = "主模型汇总排队失败，可直接在上方查看各模型原始意见"
        store_mc.save_council(state, topic_id, record)
    if queued is not None:
        watch_synthesis(state, topic_id, council_id)
    _notify_sync(on_update)
    return queued is not None


def _run_guest_interjection_pass(
    env,
    state: Path,
    topic_id: str,
    topic_title: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    stop_event: threading.Event,
    owner_items: list[dict[str, Any]],
    workdir: Path | None,
    on_update,
) -> None:
    """Have targeted (or all active) guest models reply concisely in chatroom style to ``owner_items``."""
    if not owner_items or stop_event.is_set():
        return
    council_id = str(record["id"])
    participants = list(record.get("participants") or ())
    peer_labels = [str(p.get("label") or p["key"]) for p in participants]
    combined_text = "\n\n".join(str(it.get("text") or "").strip() for it in owner_items if str(it.get("text") or "").strip())
    if not combined_text:
        return
    wanted_keys: set[str] = set()
    for it in owner_items:
        for tk in it.get("target_keys") or ():
            if tk:
                wanted_keys.add(str(tk))
    chosen = [p for p in participants if (not wanted_keys or str(p["key"]) in wanted_keys)]
    if not chosen:
        chosen = participants

    now_start = time.time()
    msg_ids: dict[str, str] = {}
    with rec_lock:
        record["stage"] = "interject_reply"
        record["current_round"] = int(record.get("current_round") or 2) + 1
        cur_rnd = record["current_round"]
        transcript_snap = _chatroom_transcript(record)
        sessions_snap = dict(record.get("guest_sessions") or {})
        for p in chosen:
            k = str(p["key"])
            m = store_mc.append_message(
                record,
                role="guest",
                speaker_key=k,
                speaker_label=str(p.get("label") or k),
                harness=str(p.get("harness") or ""),
                stage="interject_reply",
                rnd=cur_rnd,
                reply_to="你",
                status="running",
                now=now_start,
            )
            msg_ids[k] = m["id"]
        store_mc.save_council(state, topic_id, record)
    _notify_sync(on_update)

    sys_p = (
        "你正在参与「多模型讨论聊天室」的自由追问与交锋环节。"
        "主人刚刚在讨论室里插话提出了追问或新约束。"
        "请用紧凑自然的聊天室发言风格直接回应主人的追问（建议 120–380 字，直奔重点，不要重复开场寒暄；"
        "若同时回应某位同行模型，可在首行写 `[回应: 模型名]`）。"
    )
    usr_p = (
        f"# 所属话题：{topic_title or '当前话题'}\n\n"
        f"## 聊天室最新进展摘录\n{transcript_snap[-6000:]}\n\n"
        f"## 主人刚刚的插话追问\n{combined_text}"
    )

    slot_map = {str(p["key"]): idx for idx, p in enumerate(participants, 1)}

    def _one_reply(part: dict[str, str]) -> tuple[str, bool, str, str, str, float]:
        k = str(part["key"])
        t0 = time.monotonic()
        prev = str((sessions_snap.get(k) or {}).get("session_id") or "")
        ok, txt, code, new_sid = run_council_guest_turn(
            env,
            state,
            council_id,
            slot_map.get(k, 1),
            part,
            sys_p,
            usr_p,
            prev_sid=prev,
            transcript_fallback=transcript_snap,
            workdir=workdir,
            stop_event=stop_event,
        )
        return k, ok, txt, code, new_sid, round(time.monotonic() - t0, 1)

    with ThreadPoolExecutor(max_workers=min(4, len(chosen))) as pool:
        futs = {pool.submit(_one_reply, p): str(p["key"]) for p in chosen}
        for fut in as_completed(futs):
            try:
                k, ok, txt, code, new_sid, secs = fut.result()
            except Exception as exc:  # noqa: BLE001
                k, ok, txt, code, new_sid, secs = futs[fut], False, "", "error", "", 0.0
                env.runtime.log(f"council interject reply failed: {type(exc).__name__}")
            now_end = time.time()
            with rec_lock:
                mid = msg_ids.get(k, "")
                if new_sid:
                    part_meta = next((p for p in participants if str(p["key"]) == k), {})
                    record.setdefault("guest_sessions", {})[k] = {
                        "harness": str(part_meta.get("harness") or ""),
                        "model": str(part_meta.get("model") or ""),
                        "session_id": new_sid,
                    }
                if stop_event.is_set() and not ok:
                    store_mc.update_message(record, mid, status="skipped", ended_at=now_end, seconds=secs, error="已停止")
                elif ok:
                    rep_to, cleaned = _parse_reply_to(txt, peer_labels, default_reply_to="你")
                    store_mc.update_message(record, mid, status="done", ended_at=now_end, seconds=secs, body=cleaned, reply_to=rep_to, error="")
                else:
                    store_mc.update_message(record, mid, status="failed", ended_at=now_end, seconds=secs, error=_human_error(code))
                store_mc.save_council(state, topic_id, record)
            _notify_sync(on_update)


def _drain_owner_queue(record: dict[str, Any], rec_lock: threading.Lock) -> list[dict[str, Any]]:
    with rec_lock:
        disk = record.get("owner_queue")
        if not isinstance(disk, list) or not disk:
            return []
        items = list(disk)
        disk.clear()
        return items


def _sync_disk_owner_queue(state: Path, topic_id: str, council_id: str, record: dict[str, Any], rec_lock: threading.Lock) -> list[dict[str, Any]]:
    """Pull any new ``messages`` (owner bubbles) and ``owner_queue`` written to disk by ``interject_council`` while a worker ran."""
    with rec_lock:
        disk = store_mc.load_council(state, topic_id, council_id)
        if isinstance(disk, dict):
            if disk.get("status") == "stopped":
                record["status"] = "stopped"
                return []
            known_ids = {str(m.get("id") or "") for m in (record.get("messages") or ()) if isinstance(m, dict)}
            for dm in disk.get("messages") or ():
                if isinstance(dm, dict) and str(dm.get("id") or "") not in known_ids:
                    record.setdefault("messages", []).append(dm)
                    known_ids.add(str(dm.get("id") or ""))
            q = [x for x in (disk.get("owner_queue") or ()) if isinstance(x, dict)]
            record["owner_queue"] = []
            if q:
                store_mc.save_council(state, topic_id, record)
            return q
        return []


def _run_chatroom_council_bg(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    topic_title: str,
    workdir: Path | None,
    owner: str,
    record: dict[str, Any],
    stop_event: threading.Event,
    on_update,
) -> None:
    """Moderated 5-step chatroom orchestration: framing -> blind opening -> short-bubble debate -> awaiting_owner -> decide."""
    council_id = str(record["id"])
    rec_lock = threading.Lock()
    try:
        _check_redaction(state, topic_id, "多模型讨论聊天室")
        last_said: dict[str, Any] = {}
        hpath = state / "topics" / str(topic_id) / "history.jsonl"
        if hpath.is_file():
            for hline in history_lines(hpath):
                try:
                    hrow = json.loads(hline)
                except ValueError:
                    continue
                if isinstance(hrow, dict) and hrow.get("role") in ("user", "assistant") and str(hrow.get("content") or "").strip():
                    last_said = hrow
        own_last = (last_said.get("role") == "user" and bool(record.get("message_id"))
                    and last_said.get("message_id") == record.get("message_id"))
        history_excerpt = _topic_history_excerpt(state, topic_id, exclude_last_user=own_last)
        user_prompt = str(record.get("prompt") or "")
        angle = str(record.get("angle") or "balanced")
        participants = list(record.get("participants") or ())
        peer_labels = [str(p.get("label") or p["key"]) for p in participants]
        mod_label = str((record.get("moderator") or {}).get("label") or "主模型")
        mod_harness = str((record.get("moderator") or {}).get("harness") or "")

        # Step 1: Moderator frames the agenda & codebase facts
        local_facts = _local_topic_facts(state, topic_id)
        with rec_lock:
            record["stage"] = "framing"
            if local_facts:
                record["brief"] = local_facts
            store_mc.save_council(state, topic_id, record)
        _notify_sync(on_update)

        agenda, context_brief = _run_moderator_framing(
            env,
            app,
            state,
            topic_id,
            topic_title,
            local_facts,
            history_excerpt,
            user_prompt,
            workdir,
            stop_event,
            council_id=council_id,
            moderator=record.get("moderator") if isinstance(record.get("moderator"), dict) else None,
        )
        if stop_event.is_set():
            _mark_council_stopped(state, topic_id, record, rec_lock, on_update)
            return

        focus_pts = agenda.get("focus_points") or []
        framing_lines = [f"**议题：{agenda.get('title') or '多模型讨论'}**"]
        if agenda.get("summary"):
            framing_lines.append(str(agenda["summary"]))
        if focus_pts:
            framing_lines.append("**本场核心讨论点：**\n" + "\n".join(f"{i}. {pt}" for i, pt in enumerate(focus_pts, 1)))

        now_open = time.time()
        open_msg_ids: dict[str, str] = {}
        with rec_lock:
            record["agenda"] = agenda
            record["brief"] = context_brief
            store_mc.append_message(
                record,
                role="moderator",
                speaker_key="moderator",
                speaker_label=mod_label,
                harness=mod_harness,
                stage="framing",
                rnd=0,
                status="done",
                body="\n\n".join(framing_lines),
                now=now_open,
            )
            record["stage"] = "opening"
            record["current_round"] = 1
            for p in participants:
                k = str(p["key"])
                _update_entry(record, 1, k, status="running", started_at=now_open)
                m = store_mc.append_message(
                    record,
                    role="guest",
                    speaker_key=k,
                    speaker_label=str(p.get("label") or k),
                    harness=str(p.get("harness") or ""),
                    stage="opening",
                    rnd=1,
                    status="running",
                    now=now_open,
                )
                open_msg_ids[k] = m["id"]
            store_mc.save_council(state, topic_id, record)
        _notify_sync(on_update)

        # Step 2: Blind parallel opening statements (each guest starts its own read-only native session)
        focus_block = ("\n### 主持人拆解的核心讨论焦点\n" + "\n".join(f"{i}. {pt}" for i, pt in enumerate(focus_pts, 1))) if focus_pts else ""
        angle_guide = _ANGLE_INSTRUCTIONS.get(angle, _ANGLE_INSTRUCTIONS["balanced"])
        sys_open = (
            "你正受邀参加一场主持人控场的「多模型讨论聊天室」（第 1 步：盲态独立立论）。"
            "在此环节你看得到主持人的议题拆解，但看不到其他受邀模型的观点，请独立给出你最真实、犀利、有依据的判断。\n"
            f"{angle_guide}\n"
            "发言风格要求：像在技术讨论室里发言一样清晰紧凑（建议 220–550 字），按主持人列出的焦点逐点亮明立场与具体方案，拒绝空泛套话。"
        )
        usr_open_parts = [f"# 当前话题：{topic_title or '未命名话题'}"]
        if context_brief:
            usr_open_parts.append(f"## 主持人提供的背景事实包\n{context_brief[:BRIEF_CHARS]}")
        if history_excerpt:
            usr_open_parts.append(f"## 话题已有对话上下文\n{history_excerpt[:8000]}")
        usr_open_parts.append(f"## 主人提出的问题\n{user_prompt}{focus_block}")
        usr_open = "\n\n".join(usr_open_parts)

        r1_ok: dict[str, str] = {}
        slot_map = {str(p["key"]): idx for idx, p in enumerate(participants, 1)}

        def _one_open(part: dict[str, str]) -> tuple[str, bool, str, str, str, float]:
            k = str(part["key"])
            t0 = time.monotonic()
            ok, txt, code, new_sid = run_council_guest_turn(
                env, state, council_id, slot_map.get(k, 1), part, sys_open, usr_open, workdir=workdir, stop_event=stop_event
            )
            return k, ok, txt, code, new_sid, round(time.monotonic() - t0, 1)

        with ThreadPoolExecutor(max_workers=min(4, len(participants))) as pool:
            futs = {pool.submit(_one_open, p): str(p["key"]) for p in participants}
            for fut in as_completed(futs):
                try:
                    k, ok, txt, code, new_sid, secs = fut.result()
                except Exception as exc:  # noqa: BLE001
                    k, ok, txt, code, new_sid, secs = futs[fut], False, "", "error", "", 0.0
                    env.runtime.log(f"chatroom opening participant failed: {type(exc).__name__}")
                now_done = time.time()
                with rec_lock:
                    mid = open_msg_ids.get(k, "")
                    if new_sid:
                        part_meta = next((p for p in participants if str(p["key"]) == k), {})
                        record.setdefault("guest_sessions", {})[k] = {
                            "harness": str(part_meta.get("harness") or ""),
                            "model": str(part_meta.get("model") or ""),
                            "session_id": new_sid,
                        }
                    if stop_event.is_set() and not ok:
                        _update_entry(record, 1, k, status="skipped", ended_at=now_done, seconds=secs, error="已停止")
                        store_mc.update_message(record, mid, status="skipped", ended_at=now_done, seconds=secs, error="已停止")
                    elif ok:
                        r1_ok[k] = txt
                        _update_entry(record, 1, k, status="done", ended_at=now_done, seconds=secs, body=txt, error="")
                        store_mc.update_message(record, mid, status="done", ended_at=now_done, seconds=secs, body=txt, error="")
                    else:
                        err_h = _human_error(code)
                        _update_entry(record, 1, k, status="failed", ended_at=now_done, seconds=secs, error=err_h)
                        store_mc.update_message(record, mid, status="failed", ended_at=now_done, seconds=secs, error=err_h)
                    store_mc.save_council(state, topic_id, record)
                _notify_sync(on_update)

        if stop_event.is_set():
            _mark_council_stopped(state, topic_id, record, rec_lock, on_update)
            return

        if not r1_ok:
            with rec_lock:
                record["status"] = "failed"
                record["stage"] = "failed"
                record["error"] = "受邀模型均未能返回结果，请检查模型健康状态后重试"
                record["ended_at"] = time.time()
                record["updated_at"] = record["ended_at"]
                store_mc.save_council(state, topic_id, record)
            _notify_sync(on_update)
            return

        # Step 3: Short-bubble cross-debate (resuming each guest's native session)
        queued_early = _sync_disk_owner_queue(state, topic_id, council_id, record, rec_lock)
        if record.get("status") == "stopped" or stop_event.is_set():
            _mark_council_stopped(state, topic_id, record, rec_lock, on_update)
            return

        if int(record.get("rounds") or 1) >= 2 and len(r1_ok) >= 2:
            now_deb = time.time()
            deb_msg_ids: dict[str, str] = {}
            early_owner_note = ""
            if queued_early:
                early_owner_note = "\n\n## 主人刚刚补充的插话（请一并回应）\n" + "\n".join(
                    str(it.get("text") or "") for it in queued_early if str(it.get("text") or "").strip()
                )
                queued_early = []
            with rec_lock:
                record["stage"] = "debate"
                record["current_round"] = 2
                store_mc.append_message(
                    record,
                    role="moderator",
                    speaker_key="moderator",
                    speaker_label=mod_label,
                    harness=mod_harness,
                    stage="debate",
                    rnd=2,
                    status="done",
                    body="各方首轮独立立论已完成。下面进入短气泡交锋：请直击彼此方案的分歧、盲点或可吸收之处（首行可用 `[回应: 模型名]` 点名回应）。",
                    now=now_deb,
                )
                sessions_snap = dict(record.get("guest_sessions") or {})
                transcript_snap = _chatroom_transcript(record)
                for p in participants:
                    k = str(p["key"])
                    if k in r1_ok:
                        _update_entry(record, 2, k, status="running", started_at=now_deb)
                        m = store_mc.append_message(
                            record,
                            role="guest",
                            speaker_key=k,
                            speaker_label=str(p.get("label") or k),
                            harness=str(p.get("harness") or ""),
                            stage="debate",
                            rnd=2,
                            status="running",
                            now=now_deb,
                        )
                        deb_msg_ids[k] = m["id"]
                    else:
                        _update_entry(record, 2, k, status="skipped", ended_at=now_deb, error="首轮未返回，跳过交锋")
                store_mc.save_council(state, topic_id, record)
            _notify_sync(on_update)

            sys_deb = (
                "你正处于「多模型讨论聊天室」的第 2 步：短气泡交叉交锋。"
                "你刚才已经给出了自己的首轮立论，现在看到了其他同行模型的首轮立论。"
                "请用群聊短气泡风格（控制在 150–400 字，严禁重复已知背景）：\n"
                "1. 在首行用 `[回应: 模型名]` 标出你最主要回应或反驳的对象；\n"
                "2. 直接指出对方哪个假设/设计有坑，或者对方哪一点值得吸收修正你自己的方案；\n"
                "3. 给出收敛后的关键取舍建议。"
            )

            def _one_debate(part: dict[str, str]) -> tuple[str, bool, str, str, str, float]:
                k = str(part["key"])
                t0 = time.monotonic()
                others = [
                    f"### {o['label']} 的首轮立论\n{r1_ok[str(o['key'])][:ENTRY_PROMPT_CHARS]}"
                    for o in participants
                    if str(o["key"]) != k and str(o["key"]) in r1_ok
                ]
                usr_deb = "## 其他受邀模型的首轮立论\n" + "\n\n".join(others) + early_owner_note
                prev = str((sessions_snap.get(k) or {}).get("session_id") or "")
                ok, txt, code, new_sid = run_council_guest_turn(
                    env,
                    state,
                    council_id,
                    slot_map.get(k, 1),
                    part,
                    sys_deb,
                    usr_deb,
                    prev_sid=prev,
                    transcript_fallback=transcript_snap,
                    workdir=workdir,
                    stop_event=stop_event,
                )
                return k, ok, txt, code, new_sid, round(time.monotonic() - t0, 1)

            deb_parts = [p for p in participants if str(p["key"]) in r1_ok]
            with ThreadPoolExecutor(max_workers=min(4, len(deb_parts))) as pool:
                futs = {pool.submit(_one_debate, p): str(p["key"]) for p in deb_parts}
                for fut in as_completed(futs):
                    try:
                        k, ok, txt, code, new_sid, secs = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        k, ok, txt, code, new_sid, secs = futs[fut], False, "", "error", "", 0.0
                        env.runtime.log(f"chatroom debate participant failed: {type(exc).__name__}")
                    now_done = time.time()
                    with rec_lock:
                        mid = deb_msg_ids.get(k, "")
                        if new_sid:
                            part_meta = next((p for p in participants if str(p["key"]) == k), {})
                            record.setdefault("guest_sessions", {})[k] = {
                                "harness": str(part_meta.get("harness") or ""),
                                "model": str(part_meta.get("model") or ""),
                                "session_id": new_sid,
                            }
                        if stop_event.is_set() and not ok:
                            _update_entry(record, 2, k, status="skipped", ended_at=now_done, seconds=secs, error="已停止")
                            store_mc.update_message(record, mid, status="skipped", ended_at=now_done, seconds=secs, error="已停止")
                        elif ok:
                            my_lbl = next((str(p["label"]) for p in participants if str(p["key"]) == k), "")
                            other_lbls = [lbl for lbl in peer_labels if lbl != my_lbl]
                            rep_to, cleaned = _parse_reply_to(txt, other_lbls)
                            _update_entry(record, 2, k, status="done", ended_at=now_done, seconds=secs, body=cleaned, error="")
                            store_mc.update_message(
                                record, mid, status="done", ended_at=now_done, seconds=secs, body=cleaned, reply_to=rep_to, error=""
                            )
                        else:
                            err_h = _human_error(code)
                            _update_entry(record, 2, k, status="failed", ended_at=now_done, seconds=secs, error=err_h)
                            store_mc.update_message(record, mid, status="failed", ended_at=now_done, seconds=secs, error=err_h)
                        store_mc.save_council(state, topic_id, record)
                    _notify_sync(on_update)

        # Drain any owner interjections that arrived during opening or debate
        pending_owner = queued_early + _sync_disk_owner_queue(state, topic_id, council_id, record, rec_lock)
        while pending_owner and not stop_event.is_set() and record.get("status") != "stopped":
            _run_guest_interjection_pass(
                env, state, topic_id, topic_title, record, rec_lock, stop_event, pending_owner, workdir, on_update
            )
            pending_owner = _sync_disk_owner_queue(state, topic_id, council_id, record, rec_lock)

        if stop_event.is_set() or record.get("status") == "stopped":
            _mark_council_stopped(state, topic_id, record, rec_lock, on_update)
            return

        # Step 4 / Step 5: Either auto-decide or pause in awaiting_owner so the owner can interject or click Decide
        if record.get("auto_decide"):
            _enqueue_council_synthesis(env, app, state, chat, topic_id, owner, record, rec_lock, stop_event, on_update)
            return

        with rec_lock:
            disk_check = store_mc.load_council(state, topic_id, council_id)
            if disk_check and disk_check.get("status") in ("stopped", "synthesizing", "done"):
                return
            record["status"] = "awaiting_owner"
            record["stage"] = "awaiting_owner"
            store_mc.append_message(
                record,
                role="moderator",
                speaker_key="moderator",
                speaker_label=mod_label,
                harness=mod_harness,
                stage="awaiting_owner",
                rnd=record.get("current_round") or 2,
                status="done",
                body="首轮立论与交叉交锋已完成。你可以在下方直接插话追问（可指定某位模型回应），或点击「请主模型决断」由我输出最终定稿方案。",
            )
            store_mc.save_council(state, topic_id, record)
        _notify_sync(on_update)
    except Exception as exc:  # noqa: BLE001
        env.runtime.log(f"chatroom council {council_id} failed: {type(exc).__name__}")
        with rec_lock:
            record["status"] = "failed"
            record["stage"] = "failed"
            record["error"] = f"讨论室执行出错：{type(exc).__name__}"
            record["ended_at"] = time.time()
            record["updated_at"] = record["ended_at"]
            store_mc.save_council(state, topic_id, record)
        _notify_sync(on_update)
    finally:
        with _LOCK:
            _STOP_EVENTS.pop(council_id, None)


def _mark_council_stopped(
    state: Path,
    topic_id: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    on_update,
) -> None:
    now = time.time()
    with rec_lock:
        for e in record.get("entries") or ():
            if e.get("status") in ("pending", "running"):
                e["status"] = "skipped"
                e["error"] = "已停止"
                e["ended_at"] = now
        for m in record.get("messages") or ():
            if isinstance(m, dict) and m.get("status") in ("pending", "running"):
                m["status"] = "skipped"
                m["error"] = "已停止"
                m["ended_at"] = now
        record["status"] = "stopped"
        record["stage"] = "stopped"
        record["ended_at"] = now
        record["updated_at"] = now
        store_mc.save_council(state, topic_id, record)
    _notify_sync(on_update)


def _run_council_bg(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    topic_title: str,
    workdir: Path | None,
    owner: str,
    record: dict[str, Any],
    stop_event: threading.Event,
    on_update,
) -> None:
    if record.get("mode") == "chatroom":
        _run_chatroom_council_bg(env, app, state, chat, topic_id, topic_title, workdir, owner, record, stop_event, on_update)
        return
    council_id = str(record["id"])
    rec_lock = threading.Lock()
    try:
        _check_redaction(state, topic_id, "多模型讨论")
        # start_council appended this question to the history just before starting this thread, and the prompt carries it
        # on its own: leave it out of the excerpt, but only when the last said line is that very message (a line that came
        # in after it is never dropped).
        last_said: dict[str, Any] = {}
        hpath = state / "topics" / str(topic_id) / "history.jsonl"
        if hpath.is_file():
            for hline in history_lines(hpath):
                try:
                    hrow = json.loads(hline)
                except ValueError:
                    continue
                if isinstance(hrow, dict) and hrow.get("role") in ("user", "assistant") and str(hrow.get("content") or "").strip():
                    last_said = hrow
        own_last = (last_said.get("role") == "user" and bool(record.get("message_id"))
                    and last_said.get("message_id") == record.get("message_id"))
        history_excerpt = _topic_history_excerpt(state, topic_id, exclude_last_user=own_last)
        user_prompt = str(record.get("prompt") or "")
        angle = str(record.get("angle") or "balanced")
        participants = list(record.get("participants") or ())

        # Stage 0: gather deterministic topic/project facts + optional read-only main-model codebase brief
        local_facts = _local_topic_facts(state, topic_id)
        context_brief = local_facts
        if workdir is not None and workdir.is_dir() and not stop_event.is_set():
            with rec_lock:
                record["stage"] = "briefing"
                if local_facts:
                    record["brief"] = local_facts
                for p in participants:
                    _update_entry(record, 1, str(p["key"]), status="pending", started_at=None)
                store_mc.save_council(state, topic_id, record)
            _notify_sync(on_update)
            context_brief = _run_stage0_explorer(
                env, app, state, topic_id, topic_title, local_facts, history_excerpt, user_prompt, workdir, stop_event
            )
            now_r1 = time.time()
            with rec_lock:
                record["brief"] = context_brief
                if not stop_event.is_set():
                    record["stage"] = "round_1"
                    for p in participants:
                        _update_entry(record, 1, str(p["key"]), status="running", started_at=now_r1)
                store_mc.save_council(state, topic_id, record)
            _notify_sync(on_update)
        elif local_facts:
            with rec_lock:
                record["brief"] = local_facts
                store_mc.save_council(state, topic_id, record)
            _notify_sync(on_update)

        # Round 1: independent review in parallel
        sys1, usr1 = _round1_prompts(topic_title, history_excerpt, user_prompt, angle, context_brief)
        r1_tasks = [(p, sys1, usr1) for p in participants]
        r1_ok = _run_round(env, state, topic_id, record, rec_lock, stop_event, 1, r1_tasks, workdir, on_update)

        if stop_event.is_set():
            with rec_lock:
                for e in record.get("entries") or ():
                    if e.get("status") in ("pending", "running"):
                        e["status"] = "skipped"
                        e["error"] = "已停止"
                record["status"] = "stopped"
                record["stage"] = "stopped"
                record["ended_at"] = time.time()
                record["updated_at"] = record["ended_at"]
                store_mc.save_council(state, topic_id, record)
            _notify_sync(on_update)
            return

        # Round 2: cross-critique if requested and >= 2 models succeeded in Round 1
        if int(record.get("rounds") or 1) >= 2:
            if len(r1_ok) >= 2:
                now = time.time()
                with rec_lock:
                    record["stage"] = "round_2"
                    record["current_round"] = 2
                    for p in participants:
                        k = str(p["key"])
                        if k in r1_ok:
                            _update_entry(record, 2, k, status="running", started_at=now)
                        else:
                            _update_entry(record, 2, k, status="skipped", ended_at=now, error="第 1 轮未返回，已跳过")
                    store_mc.save_council(state, topic_id, record)
                _notify_sync(on_update)

                r2_tasks: list[tuple[dict[str, str], str, str]] = []
                for p in participants:
                    k = str(p["key"])
                    if k not in r1_ok:
                        continue
                    others = [(str(o["label"]), r1_ok[str(o["key"])]) for o in participants if str(o["key"]) != k and str(o["key"]) in r1_ok]
                    sys2, usr2 = _round2_prompts(topic_title, history_excerpt, user_prompt, str(p["label"]), r1_ok[k], others, context_brief)
                    r2_tasks.append((p, sys2, usr2))
                _run_round(env, state, topic_id, record, rec_lock, stop_event, 2, r2_tasks, workdir, on_update)
            else:
                now = time.time()
                with rec_lock:
                    for p in participants:
                        _update_entry(record, 2, str(p["key"]), status="skipped", ended_at=now, error="有效模型不足 2 位，跳过互评")
                    store_mc.save_council(state, topic_id, record)
                _notify_sync(on_update)

        if stop_event.is_set():
            with rec_lock:
                record["status"] = "stopped"
                record["stage"] = "stopped"
                record["ended_at"] = time.time()
                record["updated_at"] = record["ended_at"]
                store_mc.save_council(state, topic_id, record)
            _notify_sync(on_update)
            return

        if not r1_ok:
            with rec_lock:
                record["status"] = "failed"
                record["stage"] = "failed"
                record["error"] = "受邀模型均未能返回结果，请检查模型健康状态后重试"
                record["ended_at"] = time.time()
                record["updated_at"] = record["ended_at"]
                store_mc.save_council(state, topic_id, record)
            _notify_sync(on_update)
            return

        # Stage 3: hand synthesis to the current topic's native main model
        with rec_lock:
            if stop_event.is_set():
                record["status"] = "stopped"
                record["stage"] = "stopped"
                record["ended_at"] = time.time()
                record["updated_at"] = record["ended_at"]
                store_mc.save_council(state, topic_id, record)
                _notify_sync(on_update)
                return
            record["status"] = "synthesizing"
            record["stage"] = "synthesizing"
            record["updated_at"] = time.time()
            synth_prompt = _synthesis_prompt(record)
            store_mc.save_council(state, topic_id, record)
        _notify_sync(on_update)

        latest_disk = store_mc.load_council(state, topic_id, council_id)
        if stop_event.is_set() or (latest_disk is not None and latest_disk.get("status") != "synthesizing"):
            return

        synth_msg_id = f"web-council-synth-{council_id}"
        remember_topic_message(state, topic_id, chat, synth_msg_id)
        where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": synth_msg_id})
        queued = app.submission.enqueue_chat_job(
            where,
            synth_prompt,
            chat,
            synth_msg_id,
            prompt_content=synth_prompt,
            sender_id=owner,
        )
        with rec_lock:
            latest_after = store_mc.load_council(state, topic_id, council_id)
            if stop_event.is_set() or (latest_after is not None and latest_after.get("status") == "stopped"):
                return
            if queued is not None:
                record["synth_job_id"] = str(queued.job_id)
                record["updated_at"] = time.time()
            else:
                record["status"] = "failed"
                record["stage"] = "failed"
                record["ended_at"] = time.time()
                record["updated_at"] = record["ended_at"]
                record["error"] = "主模型汇总排队失败，可直接在上方查看各模型原始意见"
            store_mc.save_council(state, topic_id, record)
        if queued is not None:
            watch_synthesis(state, topic_id, council_id)
        _notify_sync(on_update)
    except Exception as exc:  # noqa: BLE001 - isolate background failures
        env.runtime.log(f"model council {council_id} failed: {type(exc).__name__}")
        with rec_lock:
            record["status"] = "failed"
            record["stage"] = "failed"
            record["error"] = f"讨论执行出错：{type(exc).__name__}"
            record["ended_at"] = time.time()
            record["updated_at"] = record["ended_at"]
            store_mc.save_council(state, topic_id, record)
        _notify_sync(on_update)
    finally:
        with _LOCK:
            _STOP_EVENTS.pop(council_id, None)


def start_council(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    op_id: str,
    payload: dict[str, Any],
    *,
    topic_title: str = "",
    workdir: Path | None = None,
    message_id_override: str = "",
    council_id_override: str = "",
    on_update=None,
) -> str:
    """Validate and start a multi-model council inside ``topic_id``; returns user-facing receipt message."""
    from covey.app.launch_models import available_models
    from covey.app.web_launch import base_app
    from covey.core.menu_choice import tiers

    text = str(payload.get("text") or "").strip()
    if not text:
        raise ValueError("请先写清楚要大家讨论的问题")
    if len(text) > 20000:
        raise ValueError("话太长（超过 20000 字）")
    _check_redaction(state, topic_id, "多模型讨论")

    raw_models = payload.get("models")
    if not isinstance(raw_models, list) or not raw_models:
        raise ValueError("请至少选 1 个受邀模型")
    model_keys = list(dict.fromkeys(str(m or "").strip() for m in raw_models if isinstance(m, str) and str(m).strip()))
    if not model_keys or len(model_keys) > store_mc.MAX_PARTICIPANTS:
        raise ValueError(f"受邀模型需在 1–{store_mc.MAX_PARTICIPANTS} 个之间")

    raw_mode = str(payload.get("mode") or "chatroom").strip()
    mode = raw_mode if raw_mode in store_mc.MODES else "chatroom"
    auto_decide = payload.get("auto_decide") if isinstance(payload.get("auto_decide"), bool) else (mode != "chatroom")

    with _LOCK:
        if topic_id in _STARTING_TOPICS:
            raise ValueError("当前话题正在发起讨论或子 Agent，请稍候再试")
        _STARTING_TOPICS.add(topic_id)
    try:
        # Reject if this topic already has an active main job, active council, or active @model batch
        topic_jobs = env.runtime.jobs.topic_jobs(topic_id, chat)
        if any(getattr(j, "status", "") in RUNNING for j in topic_jobs):
            raise ValueError("当前话题正在执行中，等这一轮结束后再发起多模型讨论")
        if topic_id in store_mc.active_topic_ids(state):
            raise ValueError("当前话题已有一场正在进行的多模型讨论")
        if holds_queue(topic_id):
            raise ValueError("当前话题还有 @模型 子 Agent 正在执行，等结束后再发起多模型讨论")

        _, base_ctx = base_app(env)
        catalog = available_models(env.topics, base_ctx)
        participants: list[dict[str, str]] = []
        for key in model_keys:
            entry = catalog.get(key)
            if entry is None:
                raise ValueError(f"模型 {key} 已不在可选目录中")
            harness = harness_of(key, entry)
            names, _, _ = tiers(catalog, harness)
            model_id = str(entry.get("model") or key.partition(":")[2])
            label = str(entry.get("display_name") or entry.get("label") or model_id)
            participants.append({
                "key": key,
                "harness": harness,
                "harness_title": names.get(harness, harness),
                "model": model_id,
                "label": label,
            })

        raw_rounds = payload.get("rounds")
        rounds = 2 if (raw_rounds == 2 or raw_rounds is None) and len(participants) >= 2 else 1
        angle = str(payload.get("angle") or "balanced").strip()
        if angle not in store_mc.ANGLES:
            angle = "balanced"

        tdata = read_object(state / "topics" / str(topic_id) / "topic.json")
        topic_harness = str(tdata.get("harness_id") or getattr(getattr(app, "spec", None), "name", "") or "")
        topic_model = str(tdata.get("model") or getattr(getattr(getattr(app, "harness", None), "context", None), "model", "") or "")
        topic_mod_key = f"{topic_harness}:{topic_model}" if (topic_harness and topic_model) else ""
        raw_mod_key = str(payload.get("moderator_model") or "").strip()
        if raw_mod_key and raw_mod_key != "topic":
            mod_entry = catalog.get(raw_mod_key)
            if mod_entry is None:
                raise ValueError(f"主持模型 {raw_mod_key} 已不在可选目录中")
            mod_harness = harness_of(raw_mod_key, mod_entry)
            mod_model = str(mod_entry.get("model") or raw_mod_key.partition(":")[2])
            mod_label = str(mod_entry.get("display_name") or mod_entry.get("label") or mod_model or "主持人")
            mod_key = raw_mod_key
            mod_custom = raw_mod_key != topic_mod_key
        else:
            mod_harness = topic_harness
            mod_model = topic_model
            mod_entry = catalog.get(topic_mod_key) if topic_mod_key else None
            mod_label = str((mod_entry or {}).get("display_name") or (mod_entry or {}).get("label") or mod_model or "主模型")
            mod_key = topic_mod_key
            mod_custom = False

        message_id = str(message_id_override or f"web-{op_id}")
        council_id = str(council_id_override or f"mc-{op_id}")
        owner = env.runtime.owner_open_id or ""
        remember_topic_message(state, topic_id, chat, message_id)
        where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message_id})
        if where.topic_id != topic_id:
            raise ValueError("这个话题现在不能发起讨论")

        # Write the user's question into topic history immediately so the bubble appears right away
        append_history(
            where.history_path,
            "user",
            text,
            {"message_id": message_id, "chat_id": chat, **({"sender_id": owner} if owner else {})},
        )

        record = store_mc.make_council(
            council_id=council_id,
            topic_id=topic_id,
            message_id=message_id,
            prompt=text,
            participants=participants,
            rounds=rounds,
            angle=angle,
            mode=mode,
            auto_decide=auto_decide,
            moderator_label=mod_label,
            moderator_harness=mod_harness,
            moderator_key=mod_key,
            moderator_model=mod_model,
            moderator_custom=mod_custom,
        )
        store_mc.save_council(state, topic_id, record)

        stop_event = threading.Event()
        with _LOCK:
            _STOP_EVENTS[council_id] = stop_event
    finally:
        with _LOCK:
            _STARTING_TOPICS.discard(topic_id)

    cards = getattr(env, "council_cards", None)

    def _combined_update() -> None:
        _notify_sync(on_update)
        if mode == "chatroom" and cards is not None:
            cards.refresh(app.harness.context, topic_id, council_id)

    _combined_update()

    worker = threading.Thread(
        target=_run_council_bg,
        args=(env, app, state, chat, topic_id, topic_title, workdir, owner, record, stop_event, _combined_update),
        name=f"council-{council_id[:16]}",
        daemon=True,
    )
    worker.start()

    names_str = "、".join(p["label"] for p in participants)
    if mode == "chatroom":
        return f"已开启讨论聊天室（受邀：{names_str}）"
    return f"已邀请 {names_str} 开始 {rounds} 轮讨论"


def _resolve_target_keys(text: str, explicit_targets: list[str] | None, participants: list[dict[str, Any]]) -> list[str]:
    valid_keys = {str(p.get("key") or "") for p in participants if isinstance(p, dict)}
    if explicit_targets:
        picked = [str(k).strip() for k in explicit_targets if str(k).strip() in valid_keys]
        if picked:
            return list(dict.fromkeys(picked))
    lowered = text.lower()
    matched: list[str] = []
    for p in participants:
        if not isinstance(p, dict):
            continue
        k = str(p.get("key") or "")
        lbl = str(p.get("label") or "").strip()
        mdl = str(p.get("model") or "").strip()
        if (lbl and f"@{lbl.lower()}" in lowered) or (mdl and f"@{mdl.lower()}" in lowered):
            matched.append(k)
    return list(dict.fromkeys(matched))


def interject_council(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    council_id: str,
    text: str,
    *,
    target_keys: list[str] | None = None,
    message_id: str = "",
    topic_title: str = "",
    workdir: Path | None = None,
    on_update=None,
) -> str:
    """Append an owner interjection bubble into an active chatroom council and trigger guest follow-up replies."""
    council_id = str(council_id or "").strip()
    clean = str(text or "").strip()
    if not council_id:
        raise ValueError("缺少 council_id")
    if not clean:
        raise ValueError("请写清楚要追问或补充的话")
    if len(clean) > 10000:
        raise ValueError("插话内容太长（超过 10000 字）")
    _check_redaction(state, topic_id, "讨论室插话")

    spawn_record: dict[str, Any] | None = None
    stop_event: threading.Event | None = None
    with _LOCK:
        record = store_mc.load_council(state, topic_id, council_id)
        if record is None:
            raise ValueError("找不到这场多模型讨论")
        if record.get("mode") != "chatroom":
            raise ValueError("只有讨论聊天室模式支持中途插话")
        status = record.get("status")
        if status not in ("running", "awaiting_owner"):
            raise ValueError("这场讨论已经进入汇总或结束，不能再插话")

        participants = list(record.get("participants") or ())
        resolved_targets = _resolve_target_keys(clean, target_keys, participants)
        target_labels = [str(p.get("label") or p["key"]) for p in participants if str(p.get("key")) in resolved_targets]
        store_mc.append_message(
            record,
            role="owner",
            speaker_key="owner",
            speaker_label="你",
            stage=str(record.get("stage") or "awaiting_owner"),
            rnd=int(record.get("current_round") or 2),
            reply_to="、".join(target_labels) if target_labels else "",
            target_keys=resolved_targets,
            status="done",
            body=clean,
            msg_id=f"own-{uuid.uuid4().hex[:8]}",
        )
        item = {"text": clean, "target_keys": resolved_targets, "message_id": message_id}

        if status == "running" and council_id in _STOP_EVENTS:
            record.setdefault("owner_queue", []).append(item)
            store_mc.save_council(state, topic_id, record)
        else:
            record["status"] = "running"
            record["stage"] = "interject_reply"
            record["owner_queue"] = []
            store_mc.save_council(state, topic_id, record)
            stop_event = threading.Event()
            _STOP_EVENTS[council_id] = stop_event
            spawn_record = record

    cards = getattr(env, "council_cards", None)

    def _combined_update() -> None:
        _notify_sync(on_update)
        if cards is not None:
            cards.refresh(app.harness.context, topic_id, council_id)

    _combined_update()

    if spawn_record is None:
        return "已收到插话，当前发言完成后受邀模型将立即回应"

    def _interject_worker() -> None:
        rec_lock = threading.Lock()
        mod_label = str((spawn_record.get("moderator") or {}).get("label") or "主模型")
        mod_harness = str((spawn_record.get("moderator") or {}).get("harness") or "")
        try:
            batch = [item]
            while batch and not stop_event.is_set():
                _run_guest_interjection_pass(
                    env, state, topic_id, topic_title, spawn_record, rec_lock, stop_event, batch, workdir, _combined_update
                )
                batch = _sync_disk_owner_queue(state, topic_id, council_id, spawn_record, rec_lock)
            if stop_event.is_set() or spawn_record.get("status") == "stopped":
                _mark_council_stopped(state, topic_id, spawn_record, rec_lock, _combined_update)
                return
            with rec_lock:
                disk_check = store_mc.load_council(state, topic_id, council_id)
                if disk_check and disk_check.get("status") in ("stopped", "synthesizing", "done"):
                    return
                spawn_record["status"] = "awaiting_owner"
                spawn_record["stage"] = "awaiting_owner"
                store_mc.append_message(
                    spawn_record,
                    role="moderator",
                    speaker_key="moderator",
                    speaker_label=mod_label,
                    harness=mod_harness,
                    stage="awaiting_owner",
                    rnd=int(spawn_record.get("current_round") or 2),
                    status="done",
                    body="受邀模型已回应你的追问。可继续插话，或点击「请主模型决断」收敛最终方案。",
                )
                store_mc.save_council(state, topic_id, spawn_record)
            _combined_update()
        except Exception as exc:  # noqa: BLE001
            env.runtime.log(f"council interject worker {council_id} failed: {type(exc).__name__}")
            with rec_lock:
                spawn_record["status"] = "awaiting_owner"
                spawn_record["stage"] = "awaiting_owner"
                spawn_record["error"] = f"追问回应异常：{type(exc).__name__}"
                store_mc.save_council(state, topic_id, spawn_record)
            _combined_update()
        finally:
            with _LOCK:
                _STOP_EVENTS.pop(council_id, None)

    threading.Thread(target=_interject_worker, name=f"council-ij-{council_id[:12]}", daemon=True).start()
    return "已发送插话，受邀模型正在回应"


def decide_council(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    council_id: str,
    *,
    owner_note: str = "",
    message_id: str = "",
    on_update=None,
) -> str:
    """Trigger Step 5 (host synthesis & final decision) on an active chatroom council."""
    council_id = str(council_id or "").strip()
    if not council_id:
        raise ValueError("缺少 council_id")
    _check_redaction(state, topic_id, "多模型讨论决断")

    with _LOCK:
        record = store_mc.load_council(state, topic_id, council_id)
        if record is None:
            raise ValueError("找不到这场多模型讨论")
        status = record.get("status")
        if status == "synthesizing":
            return "主模型已经在汇总决断了"
        if status not in ("awaiting_owner", "running"):
            raise ValueError("这场讨论已经结束了")
        ev = _STOP_EVENTS.pop(council_id, None)
        if ev is not None:
            ev.set()

        note_clean = str(owner_note or "").strip()
        if note_clean:
            store_mc.append_message(
                record,
                role="owner",
                speaker_key="owner",
                speaker_label="你（决断指示）",
                stage="synthesizing",
                rnd=int(record.get("current_round") or 2),
                status="done",
                body=note_clean,
            )
        now = time.time()
        for e in record.get("entries") or ():
            if e.get("status") in ("pending", "running"):
                e["status"] = "skipped"
                e["error"] = "主人提前发起决断"
                e["ended_at"] = now
        for m in record.get("messages") or ():
            if isinstance(m, dict) and m.get("status") in ("pending", "running"):
                m["status"] = "skipped"
                m["error"] = "主人提前发起决断"
                m["ended_at"] = now

    owner = env.runtime.owner_open_id or ""
    cards = getattr(env, "council_cards", None)

    def _combined_update() -> None:
        _notify_sync(on_update)
        if cards is not None:
            cards.refresh(app.harness.context, topic_id, council_id, create=False)

    ok = _enqueue_council_synthesis(
        env, app, state, chat, topic_id, owner, record, threading.Lock(), threading.Event(), _combined_update
    )
    if not ok:
        raise ValueError("主模型汇总排队失败，请稍后重试")
    return "已请当前主模型综合各方发言输出最终决断"


def stop_council(state: Path, topic_id: str, council_id: str, *, on_update=None) -> str:
    """Stop a running or awaiting_owner multi-model council."""
    council_id = str(council_id or "").strip()
    if not council_id:
        raise ValueError("缺少 council_id")
    with _LOCK:
        ev = _STOP_EVENTS.get(council_id)
    if ev is not None:
        ev.set()
    record = store_mc.load_council(state, topic_id, council_id)
    if record is None:
        raise ValueError("找不到这场多模型讨论")
    if record.get("status") not in store_mc.ACTIVE_STATUSES:
        return "这场讨论已经结束了"
    now = time.time()
    for e in record.get("entries") or ():
        if e.get("status") in ("pending", "running"):
            e["status"] = "skipped"
            e["error"] = "已停止"
            e["ended_at"] = now
    for m in record.get("messages") or ():
        if isinstance(m, dict) and m.get("status") in ("pending", "running"):
            m["status"] = "skipped"
            m["error"] = "已停止"
            m["ended_at"] = now
    record["status"] = "stopped"
    record["stage"] = "stopped"
    record["ended_at"] = now
    record["updated_at"] = now
    store_mc.save_council(state, topic_id, record)
    _notify_sync(on_update)
    return "已停止多模型讨论"


# -- @模型 完整子 Agent 邀请执行 (Full Read-Write Subagents) -------------------------------------------------------------------


def _subagent_prompt(
    label: str,
    harness_title: str,
    topic_title: str,
    workdir: Path | None,
    local_facts: str,
    history_excerpt: str,
    user_prompt: str,
    peer_labels: list[str],
    time_limit: int = SUBAGENT_TIMEOUT,
) -> str:
    peer_note = ""
    if len(peer_labels) > 1:
        others = [x for x in peer_labels if x != label]
        if others:
            peer_note = (
                f"\n- 注意：主人本次同时 @ 了多个子 Agent（另含：{'、'.join(others)}）。"
                "如需改动文件请保持最小精确改动，避免无关大面积格式化或破坏性操作。"
            )
    limit_note = ""
    if time_limit > 0:
        limit_note = (
            f"\n- 本次任务限时约 {max(1, time_limit // 60)} 分钟，到时会被强制结束，之后没有机会补充说明。"
            "先做最要紧的部分，留出时间写结论；改到一半也要先写清已改的文件和没做完的部分。"
        )
    wdir_str = str(workdir) if workdir is not None else "当前默认工作区"
    header = (
        f"你现在受邀作为本话题的**完整子 Agent**（`@{label}` · {harness_title}）在工作区 `{wdir_str}` 中直接干活。\n"
        "执行准则：\n"
        "- 你可以读取文件、搜索代码、修改文件和执行终端命令（以本机 Harness 的权限设置为准），请直接针对主人的任务展开调查、编码或测试验证。\n"
        "- 当前处于后台非交互子 Agent 模式，**严禁调用提问工具向用户弹窗提问**；遇到细节分支请结合代码做最稳妥的工程判断并在结论中说明。\n"
        "- 未经主人明确要求，不要执行 `git push`、`git reset --hard` 或删除未跟踪的重要数据。\n"
        "- 操作被本机的 hook 或权限规则拦截时：不要换写法绕过，也不要自己写授权；在结论里单列“被拦的操作”，"
        "原样写出操作内容、拦截原因和它要求的授权码，由主模型找主人授权后代为执行。"
        f"{peer_note}{limit_note}\n"
        "- 完成后请输出清晰结构化的中文结论：做了哪些排查/修改、涉及的文件路径与关键命令验证结果、剩余注意事项（供本话题主模型与主人直接衔接）。"
    )
    parts = [header, f"# 所属话题：{topic_title or '当前话题'}"]
    if local_facts:
        parts.append(f"## 话题与工作区已知状态\n{local_facts}")
    if history_excerpt:
        parts.append(f"## 话题近期对话上下文\n{history_excerpt}")
    parts.append(f"## 主人本次交给你的任务\n{user_prompt}")
    return "\n\n".join(parts)


def _edit_paths(detail: str) -> list[str]:
    """The files an edit step's detail names (one path, or Codex's "a, b" of one patch)."""
    found: list[str] = []
    for part in str(detail or "").replace("\x00", "").replace("\n", ", ").split(", "):
        path = part.strip()
        if path and len(path) <= 400 and ("/" in path or "." in path) and path not in found:
            found.append(path)
    return found


def _work_note(touched: list[str], recent_steps: list[dict[str, Any]], last_note: str) -> str:
    """What the Bridge itself saw a subagent do, for one that ended without saying: the files its edit steps named, its
    last steps and its last progress note. '' when it saw none of these."""
    lines: list[str] = []
    if touched:
        shown = "、".join(f"`{p}`" for p in touched[:TOUCHED_FILES_MAX])
        more = f" 等 {len(touched)} 个" if len(touched) > TOUCHED_FILES_MAX else ""
        lines.append(f"结束前它的工具记录里改过这些文件（经终端命令改的不在内，可能停在一半）：{shown}{more}")
    steps = [
        f"{str(s.get('name') or '')} {str(s.get('detail') or '')[:80]}".strip() + ("（没成功）" if s.get("status") == "failed" else "")
        for s in recent_steps or ()
    ]
    steps = [s for s in steps if s.replace("（没成功）", "")]
    if steps:
        lines.append("最后几步：" + "；".join(steps))
    if last_note.strip():
        lines.append("最后一条进度：" + last_note.strip()[:300])
    return "\n".join(lines)


def _said_with_note(said: str, note: str, limit: int = 3000) -> str:
    """What a stopped subagent had written, cut so that what the Bridge saw it do (``note``) still fits under it."""
    if not note:
        return said[:limit]
    return said[:max(200, limit - len(note) - 2)] + "\n\n" + note


def _session_record(harness: str, workdir: Path | None, session_id: str) -> str:
    """Where the Harness keeps this session's own record, or '' when it has none (yet)."""
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    try:
        if harness == "codex":
            path = core_subagents.find_codex_rollout(sid)
        elif harness == "claude" and workdir is not None:
            path = ClaudeSessionStore().locate(workdir, sid)
        else:
            path = None
    except OSError:  # a record that cannot be found is no record
        path = None
    return str(path) if path is not None else ""


def _subagent_handoff_prompt(
    user_prompt: str,
    results: list[dict[str, Any]],
    *,
    still_running: list[str] | tuple[str, ...] = (),
    later: bool = False,
) -> str:
    """The words that hand ``results`` to the topic's main model. ``still_running`` names the subagents of the same batch
    that have not ended; ``later`` says an earlier part of the batch was handed over already."""
    blocks: list[str] = []
    for item in results:
        label = str(item.get("label") or "")
        htitle = str(item.get("harness_title") or "")
        st = str(item.get("status") or "")
        conc = str(item.get("conclusion") or "").strip()
        arts = item.get("artifacts") or []
        touched = [str(p) for p in (item.get("touched_files") or ()) if p]
        rpath = str(item.get("rollout_path") or "")
        st_word = {"completed": "已完成", "failed": "执行出错", "interrupted": "已中断"}.get(st, st)
        head = f"### 子 Agent `@{label}`（{htitle} · {st_word}）"
        body = conc[:6000] if conc else f"（未返回正文结论，状态：{st_word}）"
        meta_lines: list[str] = []
        if touched and st == "completed":  # One that did not complete has them in its conclusion already.
            more = f" 等 {len(touched)} 个" if len(touched) > TOUCHED_FILES_MAX else ""
            meta_lines.append("工具记录里它改过的文件（经终端命令改的不在内）："
                              + "、".join(f"`{p}`" for p in touched[:TOUCHED_FILES_MAX]) + more)
        if arts:
            meta_lines.append("涉及产物/文件：" + "、".join(f"`{a}`" for a in arts[:8]))
        if rpath:
            meta_lines.append(f"会话记录：`{rpath}`")
        tail = ("\n\n" + "\n".join(meta_lines)) if meta_lines else ""
        blocks.append(f"{head}\n{body}{tail}")
    joined = "\n\n".join(blocks)
    if still_running:
        opening = "其中一部分受邀子 Agent 已结束，汇报如下："
        running_note = (
            f"仍在运行的子 Agent：{'、'.join(f'`@{name}`' for name in still_running)}。它们可能还在改同一个工作区："
            "现在只核对上面已交回的部分，不要提交、还原或覆盖它们可能正在改的文件；"
            "它们结束后（完成或出错）会再交接一次，被主人手动停止的不会。\n\n"
        )
    else:
        opening = "其余受邀子 Agent 也已结束，汇报如下：" if later else "受邀子 Agent 已结束，汇报如下："
        running_note = ""
    return (
        "主人在本话题通过 `@模型` 派发了完整子 Agent 任务，原话如下：\n\n"
        f"> {user_prompt}\n\n"
        f"{opening}\n\n{joined}\n\n{running_note}"
        "请你作为本话题的主模型，结合工作区当前实际状态（若子 Agent 修改了代码，可先用 `git status` / `git diff` 快速核对）"
        "向主人给出清晰简明的跟进回复或完成后续收尾，不必大段重复粘贴子 Agent 原文。"
        "出错或超时的子 Agent 可能把改动停在一半：先核对它动过的文件，再决定保留还是撤回。"
        "结论里如有“被拦的操作”，向主人说明并在拿到授权后由你执行，不要绕过拦截。"
    )


def _run_one_invited_subagent(
    env,
    state: Path,
    topic_id: str,
    topic_title: str,
    workdir: Path | None,
    local_facts: str,
    history_excerpt: str,
    user_prompt: str,
    part: dict[str, str],
    peer_labels: list[str],
    record: dict[str, Any],
    stop_event: threading.Event,
    on_update,
) -> dict[str, Any]:
    sub_id = str(record["thread_id"])
    harness = str(part["harness"])
    model_id = str(part["model"])
    label = str(part["label"])
    htitle = str(part["harness_title"])
    effort = str(part.get("effort") or "")
    started_ts = int(record.get("started_at") or time.time())

    owner_turn: dict[str, Any] = {
        "role": "owner",
        "status": "done",
        "body": user_prompt[:16000],
        "thinking": [],
        "tool_calls": [],
        "started_at": started_ts,
        "ended_at": started_ts,
    }
    agent_turn: dict[str, Any] = {
        "role": "agent",
        "status": "running",
        "body": "",
        "thinking": [],
        "tool_calls": [],
        "started_at": started_ts,
        "ended_at": started_ts,
    }
    steps_by_id: dict[str, dict[str, Any]] = {}
    steps_order: list[str] = []
    tc_by_id: dict[str, dict[str, Any]] = {}
    edits: dict[str, list[str]] = {}  # An edit step's id -> the files its detail names.
    seen_session = [""]
    cwd_of: list[Path | None] = [workdir]
    state_lock = threading.Lock()
    last_flush = [0.0]

    def touched_now() -> list[str]:
        """The files this subagent's edit steps named, first touched first, without the steps that failed (a refused
        edit changed nothing). Called with ``state_lock`` held."""
        found: list[str] = []
        for step_id in steps_order:
            if (steps_by_id.get(step_id) or {}).get("status") == "failed":
                continue
            for path in edits.get(step_id) or ():
                if path not in found:
                    found.append(path)
        return found

    def note_session() -> None:
        """Keep where the Harness has this session's own record, once it can be found (not with ``state_lock`` held)."""
        if record.get("rollout_path"):
            return
        found = _session_record(harness, cwd_of[0], seen_session[0])
        if found:
            record["rollout_path"] = found

    def finish_steps(failed: bool) -> str:
        """Fill gaps in streamed progress from this Codex run before recording any terminal outcome."""
        parsed = None
        try:
            note_session()
            if harness == 'codex' and record.get('rollout_path'):
                parsed = core_subagents.parse_rollout(record['rollout_path'])
        except (OSError, ValueError) as exc:
            env.runtime.log(f'invited subagent {sub_id} rollout unreadable: {type(exc).__name__}')
        except Exception as exc:  # Terminal recovery boundary. A faulty optional parser must let the card settle.
            env.runtime.log(f'invited subagent {sub_id} replay failed: {type(exc).__name__}')
        with state_lock:
            if parsed:
                last = next((turn for turn in reversed(parsed["turns"]) if turn.get("role") == "agent"), {})
                # parse_rollout caches its return value. Copy any steps whose status we finalize below.
                if not agent_turn["tool_calls"]:
                    agent_turn["tool_calls"] = [dict(tc) for tc in last.get("tool_calls", [])[-KEPT_TOOL_CALLS:]]
                if len(last.get("thinking", [])) > len(agent_turn["thinking"]):
                    agent_turn["thinking"] = last["thinking"][-20:]
                if not agent_turn["body"]:
                    agent_turn["body"] = str(last.get("body") or "").strip()[:16000]
                if parsed["recent_steps"] and not record.get("recent_steps"):
                    record["recent_steps"] = [dict(step) for step in parsed["recent_steps"][-3:]]
                    record["step_count"] = parsed["step_count"]
            for tc in agent_turn["tool_calls"]:
                if tc.get("status") == "running":
                    tc.update(status="failed" if failed else "done", error=failed)
            for step in record.get("recent_steps") or ():
                if step.get("status") == "running":
                    step["status"] = "failed" if failed else "done"
            return str(agent_turn.get("body") or "").strip()

    def seal() -> str:
        """As the run ends, keep the files it touched in the record and word what the Bridge saw it do (``_work_note``),
        for a run that ends without a conclusion of its own. Called with ``state_lock`` held."""
        touched = touched_now()
        record["touched_files"] = touched
        notes = agent_turn["thinking"]
        return _work_note(touched, record.get("recent_steps") or [], str(notes[-1]) if notes else "")

    def flush(force: bool = False) -> None:
        now_m = time.monotonic()
        if not force and now_m - last_flush[0] < 0.8:
            return
        last_flush[0] = now_m
        with state_lock:
            if stop_event.is_set():
                if record.get("status") in core_subagents.ACTIVE_STATUSES:
                    # Stopped: _halt_one_subagent wrote it interrupted; a late event of the run must not write it back as
                    # running. The run's last flush, once the backend returned, writes how it ended.
                    return
                if record.get("status") != "interrupted":
                    record["status"] = "interrupted"
                    agent_turn["status"] = "stopped"
            snap_rec = dict(record)
            snap_turns = [dict(owner_turn), {
                **agent_turn,
                "thinking": list(agent_turn["thinking"]),
                "tool_calls": [dict(tc) for tc in agent_turn["tool_calls"]],
            }]
        core_subagents.save_invited_subagent(state, snap_rec, snap_turns)
        _notify_sync(on_update)

    if stop_event.is_set():
        now_ts = int(time.time())
        record.update({"status": "interrupted", "ended_at": now_ts, "last_activity_at": now_ts, "conclusion": "已停止"})
        agent_turn.update({"status": "stopped", "body": "已停止", "ended_at": now_ts})
        flush(force=True)
        return dict(record)
    try:
        _check_redaction(state, topic_id, "@模型子 Agent")
    except ValueError as exc:
        now_ts = int(time.time())
        msg = str(exc)
        with state_lock:
            record.update({"status": "failed", "end_reason": "error", "ended_at": now_ts,
                           "last_activity_at": now_ts, "conclusion": msg[:3000]})
            agent_turn.update({"status": "failed", "body": msg[:16000], "ended_at": now_ts})
        flush(force=True)
        return dict(record)

    target_app = (getattr(env.topics, "apps", None) or {}).get(harness)
    base_timeout = int(target_app.harness.context.timeout or 0) if target_app is not None else 0
    eff_timeout = max(base_timeout, SUBAGENT_TIMEOUT) if base_timeout > 0 else SUBAGENT_TIMEOUT
    full_prompt = _subagent_prompt(
        label, htitle, topic_title, workdir, local_facts, history_excerpt, user_prompt, peer_labels, eff_timeout
    )

    with state_lock:
        record["status"] = "running"
        record["time_limit"] = eff_timeout  # Data contract v37: the card says 限时 N 分钟.
        record["last_activity_at"] = int(time.time())
    flush(force=True)

    if target_app is None:
        ok, out_text, err_code = ask_council_model(
            env, state, harness, model_id, "你是受邀协助当前话题的子 Agent。", full_prompt, workdir=workdir, timeout=SUBAGENT_TIMEOUT
        )
        now_ts = int(time.time())
        with state_lock:
            record["last_activity_at"] = now_ts
            record["ended_at"] = now_ts
            if stop_event.is_set():
                record["status"] = "interrupted"
                record["conclusion"] = out_text[:3000] if out_text else "已停止"
            elif ok and out_text.strip():
                record["status"] = "completed"
                record["conclusion"] = out_text.strip()[:3000]
                record["artifacts"] = core_subagents.extract_artifacts(out_text)
                agent_turn["status"] = "done"
                agent_turn["body"] = out_text.strip()[:16000]
            else:
                record["status"] = "failed"
                record["end_reason"] = end_reason(str(err_code or ""))
                msg = _human_error(err_code)
                record["conclusion"] = f"执行未能完成：{msg}"
                agent_turn["status"] = "failed"
                agent_turn["body"] = record["conclusion"]
            agent_turn["ended_at"] = now_ts
        flush(force=True)
        return dict(record)

    base_tctx = target_app.harness.context
    backend = target_app.harness.backend
    norm = getattr(backend, "normalize_model_settings", None)
    if callable(norm):
        try:
            model_id, effort = norm(base_tctx, model_id, effort)
        except ValueError:
            effort = ""

    # The Harness's own permission settings hold for its subagents too (its sandbox, whether it skips permission
    # prompts): a subagent is not given more than the Harness it runs on was set up with.
    clean_opts = {
        k: v for k, v in dict(base_tctx.options or {}).items()
        if k not in (TOOL_LIMIT, "mcp_config", "fork_session", "fork_at", "resume_at")
    }

    cwd = workdir if (workdir is not None and workdir.is_dir()) else base_tctx.default_workdir
    cwd_of[0] = cwd
    sub_run_dir = state / "subagents" / "runs" / sub_id
    ensure_private_dir(sub_run_dir)

    sub_ctx = dataclasses.replace(
        base_tctx,
        workdir=cwd,
        state_dir=state,
        history_path=sub_run_dir / "history.jsonl",
        session_path=sub_run_dir / "session_id",
        model=model_id,
        effort=effort,
        timeout=eff_timeout,
        options=clean_opts,
        topic_id="",
        reply_to_message_id="",
        device="",
        remote_workdir="",
    )

    def on_session(sid: str) -> None:
        sid_s = str(sid or "").strip()
        if not sid_s:
            return
        seen_session[0] = sid_s
        rpath = _session_record(harness, cwd, sid_s)
        with state_lock:
            if rpath:
                record["rollout_path"] = rpath
            record["last_activity_at"] = int(time.time())
        flush(force=False)

    def on_control(ctrl: Any) -> None:
        with _LOCK:
            _SUBAGENT_CONTROLS[sub_id] = ctrl
        if stop_event.is_set() and ctrl is not None:
            try:
                ctrl.close()
            except Exception as exc:  # The stop flag already owns cancellation; backend controls may reject close.
                logging.getLogger(__name__).warning("subagent late control close failed: %s", type(exc).__name__)

    def on_process(proc: Any) -> None:
        with _LOCK:
            _SUBAGENT_PROCS[sub_id] = proc

    def on_event(kind: str, data: dict[str, Any], control: Any = None) -> None:
        now_ts = int(time.time())
        if kind in ("question", "user_question"):
            req_id = data.get("request_id")
            ctrl = control or _SUBAGENT_CONTROLS.get(sub_id)
            if ctrl is not None and req_id is not None:
                try:
                    ctrl.reject_question(
                        req_id,
                        "当前在后台子 Agent 模式运行，无法向用户弹窗提问；请直接结合代码与日志做最合理的工程判断并继续完成任务。",
                    )
                except Exception as exc:  # A backend may already have retired this question; leave the read-only turn running.
                    logging.getLogger(__name__).warning("subagent question rejection failed: %s", type(exc).__name__)
            return
        try:
            force_now = False
            with state_lock:
                record["last_activity_at"] = now_ts
                agent_turn["ended_at"] = now_ts
                if record["status"] == "preparing":
                    record["status"] = "running"
                    force_now = True
                if kind in ("tool", "step"):
                    sid = str(data.get("id") or f"step-{len(steps_order) + 1}")
                    raw_name = str(data.get("title") or data.get("name") or "tool")[:80]
                    title = STEP_TITLES.get(raw_name, raw_name)
                    detail = str(data.get("detail") or "").replace("\x00", "")[:240]
                    raw_st = str(data.get("status") or "running")
                    st = "failed" if raw_st in ("failed", "stopped", "errored") else ("done" if raw_st in ("done", "completed") else "running")
                    at_val = int(data.get("started_at") or data.get("started") or now_ts)
                    step_obj = {"name": title, "detail": detail, "at": at_val, "status": st}
                    if title in EDIT_TITLES:
                        named = _edit_paths(str(data.get("detail") or ""))
                        if named:
                            edits[sid] = named
                    if sid not in steps_by_id:
                        steps_order.append(sid)
                        tc_obj = {
                            "id": sid,
                            "name": title,
                            "detail": detail,
                            "status": st,
                            "at": at_val,
                            "output": "",
                            "error": st == "failed",
                        }
                        tc_by_id[sid] = tc_obj
                        # The page keeps the newest: a long run's last steps are where its edits are.
                        kept = agent_turn["tool_calls"]
                        kept.append(tc_obj)
                        while len(kept) > KEPT_TOOL_CALLS:
                            tc_by_id.pop(str(kept.pop(0).get("id") or ""), None)
                        force_now = True
                    else:
                        tc_existing = tc_by_id.get(sid)
                        if tc_existing is not None:
                            if detail and not tc_existing["detail"]:
                                tc_existing["detail"] = detail
                            tc_existing["status"] = st
                            tc_existing["error"] = st == "failed"
                    steps_by_id[sid] = step_obj
                    record["step_count"] = len(steps_order)
                    record["recent_steps"] = [dict(steps_by_id[k]) for k in steps_order[-3:]]
                elif kind == "progress_note":
                    ntext = str(data.get("text") or "").replace("\x00", "").strip()
                    if ntext:
                        th = agent_turn["thinking"]
                        clipped = ntext[:1200]
                        if not th or th[-1] != clipped:
                            if len(th) >= 20:
                                th.pop(0)
                            th.append(clipped)
                elif kind == "answer_snapshot":
                    atext = str(data.get("text") or "").replace("\x00", "").strip()
                    if atext:
                        agent_turn["body"] = atext[:16000]
                elif kind == "token_usage":
                    inp = int(data.get("input_tokens") or 0)
                    out = int(data.get("output_tokens") or 0)
                    cread = int(data.get("cache_read_tokens") or data.get("cached_input_tokens") or 0)
                    tot = int(data.get("total_tokens") or (inp + out))
                    if tot > 0 or out > 0:
                        record["tokens"] = {"input": inp, "output": out, "cache_read": cread, "total": tot}
            flush(force=force_now)
        except Exception as exc:  # never let telemetry or non-progress events crash the backend turn
            logging.getLogger(__name__).warning("subagent event callback failed: %s", type(exc).__name__)

    callbacks = RunCallbacks(
        event=on_event,
        session=on_session,
        control=on_control,
        process=on_process,
    )
    run_uuid = str(uuid.uuid4())

    def wrap_up() -> None:
        """Tell the running subagent, once, that its time is nearly up. One try: a RunHandle's writes are never replayed,
        and one that is refused or fails leaves the run to go on to its limit as before."""
        if stop_event.is_set():
            return
        with _LOCK:
            ctrl = _SUBAGENT_CONTROLS.get(sub_id)
        steer = getattr(ctrl, "steer", None)
        if not callable(steer) or not getattr(ctrl, "supports_steer", True):
            return
        try:
            steer(WRAP_UP_WORDS.format(minutes=max(1, int(WRAP_UP_LEAD) // 60)), f"wrapup-{run_uuid}")
        except Exception as exc:  # An uncertain steer is never replayed; the original run deadline stands.
            logging.getLogger(__name__).warning("subagent wrap-up steer failed: %s", type(exc).__name__)

    wrap_timer = None
    if eff_timeout - WRAP_UP_LEAD > 0:
        wrap_timer = threading.Timer(eff_timeout - WRAP_UP_LEAD, wrap_up)
        wrap_timer.daemon = True
        wrap_timer.start()
    try:
        res = normalize_run_result(
            backend.run(
                RunRequest(
                    context=sub_ctx,
                    prompt=full_prompt,
                    session_id=None,
                    on_progress=None,
                    callbacks=callbacks,
                    inputs=RunInputs(cancel_event=stop_event, run_id=run_uuid),
                    instructions="",
                )
            )
        )
        now_ts = int(time.time())
        outcome = res.outcome
        fail_code = str(getattr(outcome, "error_code", "") or "")
        final_text = str(res.text or "").replace("\x00", "").strip()
        if not res.is_error:
            model_health.observe(state, harness, model_id, status="responded", error="", cooldown=False)
        elif fail_code in model_health.FAILOVER_CODES:
            model_health.observe(state, harness, model_id, status="failed", error=fail_code, cooldown=True)

        if res.session_id:
            seen_session[0] = str(res.session_id)
        streamed_body = finish_steps(failed=res.is_error or stop_event.is_set())

        with state_lock:
            record["last_activity_at"] = now_ts
            record["ended_at"] = now_ts
            agent_turn["ended_at"] = now_ts
            work_note = seal()
            if stop_event.is_set():
                record["status"] = "interrupted"
                said = streamed_body or "已停止"
                record["conclusion"] = _said_with_note(said, work_note)[:3000]
                agent_turn["status"] = "stopped"
                agent_turn["body"] = said[:16000]
            elif res.is_error:
                # It ended (a time limit, an upstream fault) without a conclusion of its own: its record says why, then
                # what the Bridge saw it do, so the main model is not left to guess from the worktree.
                record["status"] = "failed"
                record["end_reason"] = end_reason(fail_code, str(getattr(outcome, "status", "") or ""))
                detail = str(res.failure_detail or final_text or _human_error(fail_code)).strip() or "子 Agent 执行失败"
                wrote = "" if not streamed_body or streamed_body == detail else "结束前它写到这里：\n" + streamed_body[-1000:]
                record["conclusion"] = "\n\n".join(x for x in (detail[:1200], work_note, wrote) if x)[:3000]
                agent_turn["status"] = "failed"
                combined = (streamed_body + "\n\n" + detail).strip() if streamed_body and streamed_body != detail else detail
                agent_turn["body"] = "\n\n".join(x for x in (combined, work_note) if x)[:16000]
            else:
                record["status"] = "completed"
                body_done = final_text or streamed_body or "已完成任务"
                record["conclusion"] = body_done[:3000]
                record["artifacts"] = core_subagents.extract_artifacts(body_done)
                agent_turn["status"] = "done"
                agent_turn["body"] = body_done[:16000]
        flush(force=True)
    except JobCancelled:
        now_ts = int(time.time())
        finish_steps(failed=True)
        with state_lock:
            record["status"] = "interrupted"
            record["last_activity_at"] = now_ts
            record["ended_at"] = now_ts
            said = str(agent_turn.get("body") or "").strip() or "已停止"
            record["conclusion"] = _said_with_note(said, seal())[:3000]
            agent_turn["status"] = "stopped"
            if not agent_turn["body"]:
                agent_turn["body"] = "已停止"
            agent_turn["ended_at"] = now_ts
        flush(force=True)
    except Exception as exc:  # noqa: BLE001 - isolate background subagent errors
        env.runtime.log(f"invited subagent {sub_id} failed: {type(exc).__name__}")
        now_ts = int(time.time())
        finish_steps(failed=True)
        with state_lock:
            record["last_activity_at"] = now_ts
            record["ended_at"] = now_ts
            agent_turn["ended_at"] = now_ts
            if stop_event.is_set():
                record["status"] = "interrupted"
                said = str(agent_turn.get("body") or "").strip() or "已停止"
                record["conclusion"] = _said_with_note(said, seal())[:3000]
                agent_turn["status"] = "stopped"
                if not agent_turn["body"]:
                    agent_turn["body"] = "已停止"
            else:
                record["status"] = "failed"
                record["end_reason"] = "error"
                err_line = f"子 Agent 运行异常：{type(exc).__name__}: {str(exc)[:200]}"
                record["conclusion"] = "\n\n".join(x for x in (err_line, seal()) if x)[:3000]
                agent_turn["status"] = "failed"
                agent_turn["body"] = (str(agent_turn.get("body") or "").strip() + "\n\n" + err_line).strip()[:16000]
        flush(force=True)
    finally:
        if wrap_timer is not None:
            wrap_timer.cancel()
        with _LOCK:
            _SUBAGENT_STOPS.pop(sub_id, None)
            _SUBAGENT_CONTROLS.pop(sub_id, None)
            _SUBAGENT_PROCS.pop(sub_id, None)
            tset = _TOPIC_SUBAGENTS.get(topic_id)
            if tset is not None:
                tset.discard(sub_id)
                if not tset:
                    _TOPIC_SUBAGENTS.pop(topic_id, None)
    return dict(record)


def _run_subagents_batch_bg(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    topic_title: str,
    workdir: Path | None,
    owner: str,
    batch_id: str,
    user_prompt: str,
    participants: list[dict[str, str]],
    initial_records: list[dict[str, Any]],
    stop_events: list[threading.Event],
    on_update,
) -> None:
    try:
        local_facts = _local_topic_facts(state, topic_id)
        history_excerpt = _topic_history_excerpt(state, topic_id, exclude_last_user=True)
        peer_labels = [str(p["label"]) for p in participants]
        finished: list[dict[str, Any]] = []

        with ThreadPoolExecutor(max_workers=min(MAX_INVITED_MODELS, max(1, len(participants)))) as pool:
            fut_map = {
                pool.submit(
                    _run_one_invited_subagent,
                    env,
                    state,
                    topic_id,
                    topic_title,
                    workdir,
                    local_facts,
                    history_excerpt,
                    user_prompt,
                    part,
                    peer_labels,
                    rec,
                    sev,
                    on_update,
                ): idx
                for idx, (part, rec, sev) in enumerate(zip(participants, initial_records, stop_events))
            }
            def result_of(fut) -> dict[str, Any]:
                idx = fut_map[fut]
                part = participants[idx]
                try:
                    done_rec = fut.result()
                except Exception as exc:  # noqa: BLE001
                    done_rec = {"status": "failed", "conclusion": f"执行异常：{type(exc).__name__}", "artifacts": [], "rollout_path": ""}
                return {
                    "thread_id": initial_records[idx]["thread_id"],
                    "label": part["label"],
                    "harness_title": part["harness_title"],
                    "status": done_rec.get("status", "failed"),
                    "conclusion": done_rec.get("conclusion", ""),
                    "artifacts": done_rec.get("artifacts") or [],
                    "touched_files": done_rec.get("touched_files") or [],
                    "rollout_path": done_rec.get("rollout_path") or "",
                }

            # The ones that have ended are handed over without waiting for the slowest: after the first of a part ends,
            # the others get HANDOFF_GRACE to end with it, then what there is goes to the main model, which is told who
            # still runs. So a batch is handed over in as many parts as its subagents end apart.
            waiting = set(fut_map)
            part_no = 0
            handed = False
            # The handoff's message id is its own job key: a batch id cut off at a "-" (a uuid's first 24 characters)
            # made one the key drops the dash from, and its checkpoint question, saved under the message id, never
            # found its delivered job (checkpoint_questions.result_delivered), so the question card was never sent.
            handoff_id = job_key(f"web-subagent-handoff-{batch_id}", 0)
            while waiting:
                done, waiting = wait_futures(waiting, return_when=FIRST_COMPLETED)
                if waiting:
                    more, waiting = wait_futures(waiting, timeout=HANDOFF_GRACE)
                    done |= more
                part_no += 1
                finished = [result_of(fut) for fut in sorted(done, key=lambda f: fut_map[f])]
                still_running = [str(participants[fut_map[f]]["label"]) for f in sorted(waiting, key=lambda f: fut_map[f])]
                # One the owner stopped by hand needs no word to the main model; one that completed or failed does (a
                # failed one may have left changes halfway, and the owner is waiting to hear).
                if not any(r.get("status") in ("completed", "failed") for r in finished):
                    continue
                try:
                    handed = _hand_over(
                        env, app, state, chat, topic_id, owner, user_prompt, finished, still_running,
                        handoff_id + (f"-{part_no}" if handed else ""), handed, on_update,
                    ) or handed
                except Exception as exc:  # noqa: BLE001 - one part's failure does not keep the others from being handed over
                    env.runtime.log(f"model subagent batch {batch_id} handoff {part_no} failed: {type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001 - isolate background batch handoff errors
        env.runtime.log(f"model subagent batch {batch_id} handoff failed: {type(exc).__name__}")
    finally:
        # Its handovers are made (a turn of their own, or into one that runs): what the owner queued meanwhile may go
        # now, behind them (app/web_ops.py drain_queued_inputs). Also when all were stopped and there was none.
        _batch_ended(topic_id)
        _notify_sync(on_update)


def _mark_reported(state: Path, topic_id: str, finished: list[dict[str, Any]]) -> None:
    """Stamp ``reported_to_parent_at`` only once the handover has actually been accepted by steering,
    queued_inputs, or enqueue_chat_job so a failed handover is never falsely marked delivered."""
    now_ts = int(time.time())
    for r in finished:
        tid = str(r.get("thread_id") or "")
        if not tid:
            continue
        existing = next((x for x in core_subagents.list_persisted(state, topic_id) if x.get("thread_id") == tid), None)
        if existing is not None:
            existing["reported_to_parent_at"] = now_ts
            core_subagents.save_invited_subagent(state, existing, None)


def _hand_over(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    owner: str,
    user_prompt: str,
    finished: list[dict[str, Any]],
    still_running: list[str],
    handoff_msg_id: str,
    later: bool,
    on_update,
) -> bool:
    """Give the main model of ``topic_id`` what ``finished`` subagents handed in: into its running turn as a supplement,
    behind a turn that is not over as a queued input, or as a turn of its own. False when the topic no longer takes it."""
    handoff_prompt = _subagent_handoff_prompt(user_prompt, finished, still_running=still_running, later=later)
    remember_topic_message(state, topic_id, chat, handoff_msg_id)
    where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": handoff_msg_id})
    if where.topic_id != topic_id:
        return False

    steering = app.steering
    topic_jobs = env.runtime.jobs.topic_jobs(topic_id, chat)
    live = supplement_target_of(topic_jobs, steering.steer_stage)
    if live is not None and steering.steer_stage(live) != "paused":
        try:
            requeue = {"text": handoff_prompt, "prompt": handoff_prompt, **({"sender_id": owner} if owner else {})}
            steering.deliver_steer(where, live, handoff_prompt, handoff_msg_id, asked=message_words(handoff_prompt), requeue=requeue)
            _mark_reported(state, topic_id, finished)
            _notify_sync(on_update)
            return True
        except SteerUncertain:
            _mark_reported(state, topic_id, finished)
            _notify_sync(on_update)
            return True
        except SteerRefused:
            pass
    if any(steering.steer_stage(j) != "ended" for j in topic_jobs):
        # At the head: what the owner queued while the subagents ran goes after their handover (app/web_ops.py say).
        ts = time.time()
        queued_inputs.put_back(state, topic_id, {"id": f"q-{handoff_msg_id}", "text": handoff_prompt, "created_at": ts,
                                                 "updated_at": ts}, 0)
        _mark_reported(state, topic_id, finished)
        _notify_sync(on_update)
        return True

    queued = app.submission.enqueue_chat_job(
        where,
        handoff_prompt,
        chat,
        handoff_msg_id,
        prompt_content=handoff_prompt,
        sender_id=owner,
    )
    if queued is None:
        return False
    _mark_reported(state, topic_id, finished)
    _notify_sync(on_update)
    return True


def start_model_subagents(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    op_id: str,
    text: str,
    raw_models: list[Any],
    *,
    topic_title: str = "",
    workdir: Path | None = None,
    on_update=None,
) -> str:
    """Validate and launch 1–6 @-mentioned models as full read-write subagents in ``topic_id``."""
    from covey.app.launch_models import available_models
    from covey.app.web_launch import base_app
    from covey.core.menu_choice import tiers

    clean_text = str(text or "").strip()
    if not clean_text:
        raise ValueError("请先写清楚要交给子 Agent 处理的任务")
    if len(clean_text) > 20000:
        raise ValueError("话太长（超过 20000 字）")
    _check_redaction(state, topic_id, "@模型子 Agent")

    model_keys = list(dict.fromkeys(str(m or "").strip() for m in (raw_models or ()) if isinstance(m, str) and str(m).strip()))
    if not model_keys or len(model_keys) > MAX_INVITED_MODELS:
        raise ValueError(f"单次最多同时 @ {MAX_INVITED_MODELS} 个模型")

    with _LOCK:
        if topic_id in _STARTING_TOPICS:
            raise ValueError("当前话题正在发起讨论或子 Agent，请稍候再试")
        _STARTING_TOPICS.add(topic_id)
    try:
        if topic_id in store_mc.active_topic_ids(state):
            raise ValueError("当前话题正在进行多模型讨论，等讨论结束后再 @ 模型子 Agent")

        _, base_ctx = base_app(env)
        catalog = available_models(env.topics, base_ctx)
        participants: list[dict[str, str]] = []
        for key in model_keys:
            entry = catalog.get(key)
            if entry is None:
                raise ValueError(f"模型 {key} 已不在可选目录中")
            harness = harness_of(key, entry)
            names, _, _ = tiers(catalog, harness)
            model_id = str(entry.get("model") or key.partition(":")[2])
            label = str(entry.get("display_name") or entry.get("label") or model_id)
            levels = [lv.get("effort") for lv in (entry.get("supported_reasoning_levels") or ()) if isinstance(lv, dict) and lv.get("effort")]
            effort = str(entry.get("default_reasoning_level") or (levels[0] if levels else ""))
            participants.append({
                "key": key,
                "harness": harness,
                "harness_title": names.get(harness, harness),
                "model": model_id,
                "label": label,
                "effort": effort,
            })

        safe_op = "".join(ch for ch in str(op_id or "") if ch.isalnum() or ch in ("-", "_"))[:24] or str(int(time.time() * 1000))
        message_id = f"web-{op_id}"
        owner = env.runtime.owner_open_id or ""
        remember_topic_message(state, topic_id, chat, message_id)
        where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message_id})
        if where.topic_id != topic_id:
            raise ValueError("这个话题现在不能派发子 Agent")

        project_loop.heard(state, topic_id, clean_text)
        append_history(
            where.history_path,
            "user",
            clean_text,
            {"message_id": message_id, "chat_id": chat, **({"sender_id": owner} if owner else {})},
        )

        now_ts = int(time.time())
        initial_records: list[dict[str, Any]] = []
        stop_events: list[threading.Event] = []
        for idx, part in enumerate(participants, 1):
            sub_id = f"at-{safe_op}-{idx}"
            sev = threading.Event()
            rec: dict[str, Any] = {
                "thread_id": sub_id,
                "topic_id": topic_id,
                "parent_thread_id": "",
                "parent_agent_id": "",
                "name": f"@{part['label']}",
                "agent_path": part["key"],
                "role": "subagent",
                "depth": 1,
                "model": part["model"],
                "model_name": f"{part['harness_title']} · {part['label']}",
                "task": " ".join(clean_text.split())[:300],
                "rollout_path": "",
                "status": "preparing",
                "started_at": now_ts,
                "last_activity_at": now_ts,
                "ended_at": 0,
                "tokens": {"input": 0, "output": 0, "cache_read": 0, "total": 0},
                "recent_steps": [],
                "step_count": 0,
                "conclusion": "",
                "artifacts": [],
                "reported_to_parent_at": 0,
                "source": "invited",
            }
            owner_turn = {
                "role": "owner",
                "status": "done",
                "body": clean_text[:16000],
                "thinking": [],
                "tool_calls": [],
                "started_at": now_ts,
                "ended_at": now_ts,
            }
            core_subagents.save_invited_subagent(state, rec, [owner_turn])
            with _LOCK:
                _SUBAGENT_STOPS[sub_id] = sev
                _TOPIC_SUBAGENTS.setdefault(topic_id, set()).add(sub_id)
            initial_records.append(rec)
            stop_events.append(sev)

        _notify_sync(on_update)

        worker = threading.Thread(
            target=_run_subagents_batch_bg,
            args=(
                env,
                app,
                state,
                chat,
                topic_id,
                topic_title,
                workdir,
                owner,
                safe_op,
                clean_text,
                participants,
                initial_records,
                stop_events,
                on_update,
            ),
            name=f"at-subagent-{safe_op[:14]}",
            daemon=True,
        )
        with _LOCK:
            _TOPIC_BATCHES[topic_id] = _TOPIC_BATCHES.get(topic_id, 0) + 1
        try:
            worker.start()
        except BaseException:
            _batch_ended(topic_id)
            raise
    finally:
        with _LOCK:
            _STARTING_TOPICS.discard(topic_id)

    names_str = "、".join(f"@{p['label']}" for p in participants)
    return f"已派子 Agent {names_str} 开始工作"


def _stop_process(proc) -> None:
    """stop_group on a stop thread. Only an OSError (the group is gone, not ours) is let be: a mistake here raised a
    TypeError the old ``except Exception`` hid, and no stop ever signalled the process (T86 体检第 4 条)."""
    try:
        stop_group(proc, STOP_GRACE)
    except OSError:
        pass


def _halt_one_subagent(state: Path, topic_id: str, sub_id: str) -> bool:
    with _LOCK:
        sev = _SUBAGENT_STOPS.get(sub_id)
        ctrl = _SUBAGENT_CONTROLS.get(sub_id)
        proc = _SUBAGENT_PROCS.get(sub_id)
        # No longer 在做 (live_subagents) though its run may take a moment to end; its batch holds the queue till then.
        tset = _TOPIC_SUBAGENTS.get(topic_id)
        if tset is not None:
            tset.discard(sub_id)
            if not tset:
                _TOPIC_SUBAGENTS.pop(topic_id, None)
    if sev is not None:
        sev.set()
    if ctrl is not None:
        try:
            ctrl.close()
        except Exception as exc:  # Still signal the process group when closing its backend control fails.
            logging.getLogger(__name__).warning("subagent control close failed: %s", type(exc).__name__)
    if proc is not None:
        # Off the caller's thread (a web op stopping several): SIGTERM to the run's group, SIGKILL after STOP_GRACE.
        # The backend stops it too once it sees the stop event; this is for one that does not.
        threading.Thread(target=_stop_process, args=(proc,), name=f"at-subagent-stop-{sub_id[:12]}",
                         daemon=True).start()
    existing = next((x for x in core_subagents.list_persisted(state, topic_id) if x.get("thread_id") == sub_id), None)
    if existing is None or existing.get("status") not in core_subagents.ACTIVE_STATUSES:
        return sev is not None
    now_ts = int(time.time())
    existing["status"] = "interrupted"
    existing["last_activity_at"] = now_ts
    existing["ended_at"] = now_ts
    if not existing.get("conclusion"):
        existing["conclusion"] = "已停止"
    core_subagents.save_invited_subagent(state, existing, None)
    return True


def stop_subagent(state: Path, topic_id: str, sub_id: str, *, on_update=None) -> str:
    """Stop a single running @-model invited subagent."""
    sid = str(sub_id or "").strip()
    if not sid:
        raise ValueError("缺少子 Agent 编号")
    stopped = _halt_one_subagent(state, topic_id, sid)
    _notify_sync(on_update)
    return "已停止该子 Agent" if stopped else "该子 Agent 已经结束了"


def stop_topic_subagents(state: Path, topic_id: str, *, on_update=None) -> int:
    """Stop all active @-model invited subagents belonging to ``topic_id``; returns count stopped."""
    with _LOCK:
        live_ids = set(_TOPIC_SUBAGENTS.get(topic_id) or ())
    for rec in core_subagents.list_persisted(state, topic_id):
        if rec.get("source") == "invited" and rec.get("status") in core_subagents.ACTIVE_STATUSES:
            live_ids.add(str(rec["thread_id"]))
    count = 0
    for sid in sorted(live_ids):
        if _halt_one_subagent(state, topic_id, sid):
            count += 1
    if count:
        _notify_sync(on_update)
    return count
