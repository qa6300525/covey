"""话题内多模型讨论执行引擎（app/model_council.py）：在已有话题中并行邀请 1–3 个只读模型进行 1 轮独立评审或 2 轮交叉互评，并将原始讨论汇总回当前话题主模型继续定稿。

Each invited model runs ephemeral and read-only (gateway direct HTTP, Codex JudgeHome, Agy ScratchHome + READ_ONLY_SETTINGS,
or Claude plan mode). Progress is persisted per model to <state>/topics/<topic>/councils/<id>.json so WebSync pushes live updates.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any
import urllib.error
import urllib.request

from covey.app import model_probe
from covey.backends.agy import bridge as agy_bridge, judge as agy_judge
from covey.backends.codex import judge as codex_judge
from covey.backends.gateway import connection as gateway_conn
from covey.core import agy_home, gateways, model_council as store_mc, model_health, project_memory, projects
from covey.core.attachments import message_words
from covey.core.checkpoint import checkpoint_delivery, checkpoint_steps, read_checkpoint
from covey.core.harness import AskFailed
from covey.core.history_storage import append_history, history_lines
from covey.core.jobs import job_key, topic_job_records
from covey.core.menu_choice import harness_of
from covey.core.one_shot import run_lines
from covey.core.process_env import child_process_env
from covey.core.state import ensure_private_dir, read_object
from covey.core.statuses import ENDED, RUNNING
from covey.core.topics import load_topic, remember_topic_message

MODEL_TIMEOUT = 180
GATEWAY_TIMEOUT = 120
STAGE0_TIMEOUT = 75
HISTORY_TURNS = 12
HISTORY_CHARS = 22000
BRIEF_CHARS = 5500
ENTRY_PROMPT_CHARS = 5000

_LOCK = threading.Lock()
_STOP_EVENTS: dict[str, threading.Event] = {}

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


def _topic_history_excerpt(state: Path, topic_id: str) -> str:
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
            mems = [m for m in project_memory.entries(state, place.id) if not m.get("voided")]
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
        if changed_files:
            bits.append("改动文件：" + ", ".join(f"`{p}`" for p in changed_files))
        elif steps:
            done_steps = [str(s.get("title") or "") for s in steps if isinstance(s, dict) and s.get("status") == "done"]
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


def _synthesis_prompt(record: dict[str, Any]) -> str:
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
        except Exception:  # noqa: BLE001 - never break council execution on sync wakeup
            pass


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
        futs = [pool.submit(_one, part, sys_p, usr_p) for part, sys_p, usr_p in tasks]
        for fut in as_completed(futs):
            try:
                key, ok, text, code, secs = fut.result()
            except Exception as exc:  # noqa: BLE001
                continue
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
    council_id = str(record["id"])
    rec_lock = threading.Lock()
    try:
        history_excerpt = _topic_history_excerpt(state, topic_id)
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
            record["status"] = "synthesizing"
            record["stage"] = "synthesizing"
            record["updated_at"] = time.time()
            synth_prompt = _synthesis_prompt(record)
            store_mc.save_council(state, topic_id, record)
        _notify_sync(on_update)

        synth_msg_id = f"council-synth-{council_id}"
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
            if queued is not None:
                record["synth_job_id"] = str(queued.job_id)
                record["updated_at"] = time.time()
            else:
                record["status"] = "done"
                record["stage"] = "done"
                record["ended_at"] = time.time()
                record["updated_at"] = record["ended_at"]
                record["error"] = "主模型汇总排队失败，可直接在上方查看各模型原始意见"
            store_mc.save_council(state, topic_id, record)
        _notify_sync(on_update)
    except Exception as exc:  # noqa: BLE001 - isolate background failures
        env.runtime.log(f"model council {council_id} failed: {type(exc).__name__}: {exc}")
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

    raw_models = payload.get("models")
    if not isinstance(raw_models, list) or not raw_models:
        raise ValueError("请至少选 1 个受邀模型")
    model_keys = list(dict.fromkeys(str(m or "").strip() for m in raw_models if isinstance(m, str) and str(m).strip()))
    if not model_keys or len(model_keys) > store_mc.MAX_PARTICIPANTS:
        raise ValueError(f"受邀模型需在 1–{store_mc.MAX_PARTICIPANTS} 个之间")

    # Reject if this topic already has an active main job or active council
    topic_jobs = env.runtime.jobs.topic_jobs(topic_id, chat)
    if any(getattr(j, "status", "") in RUNNING for j in topic_jobs):
        raise ValueError("当前话题正在执行中，等这一轮结束后再发起多模型讨论")
    if topic_id in store_mc.active_topic_ids(state):
        raise ValueError("当前话题已有一场正在进行的多模型讨论")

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

    message_id = f"web-{op_id}"
    council_id = f"mc-{op_id}"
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
    )
    store_mc.save_council(state, topic_id, record)

    stop_event = threading.Event()
    with _LOCK:
        _STOP_EVENTS[council_id] = stop_event

    _notify_sync(on_update)

    worker = threading.Thread(
        target=_run_council_bg,
        args=(env, app, state, chat, topic_id, topic_title, workdir, owner, record, stop_event, on_update),
        name=f"council-{council_id[:16]}",
        daemon=True,
    )
    worker.start()

    names_str = "、".join(p["label"] for p in participants)
    return f"已邀请 {names_str} 开始 {rounds} 轮讨论"


def stop_council(state: Path, topic_id: str, council_id: str, *, on_update=None) -> str:
    """Stop a running multi-model council."""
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
    record["status"] = "stopped"
    record["stage"] = "stopped"
    record["ended_at"] = now
    record["updated_at"] = now
    store_mc.save_council(state, topic_id, record)
    _notify_sync(on_update)
    return "已停止多模型讨论"
