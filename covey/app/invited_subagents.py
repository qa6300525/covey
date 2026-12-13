"""话题内 @模型 可写受邀子 Agent 批次执行、停止、分批交接与待发队列门禁。"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait as wait_futures
import dataclasses
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any
import uuid

from covey.app import council_shared, project_loop
from covey.app.runtime import supplement_target_of
from covey.backends.claude.sessions import ClaudeSessionStore
from covey.core import model_council as store_mc, model_health, queued_inputs, subagents as core_subagents
from covey.core.attachments import message_words
from covey.core.harness import JobCancelled, RunCallbacks, RunInputs, RunRequest, TOOL_LIMIT, normalize_run_result
from covey.core.history_storage import append_history
from covey.core.jobs import job_key
from covey.core.menu_choice import harness_of
from covey.core.process import process_identity, stop_group
from covey.core.protocol import STEP_TITLES
from covey.core.state import ensure_private_dir
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.topics import remember_topic_message

SUBAGENT_TIMEOUT = 900
# Seconds before SUBAGENT_TIMEOUT to ask a running subagent to wrap up so it does not end in the middle of an edit.
WRAP_UP_LEAD = 120
# Seconds a fast subagent waits for others of its batch before its result is handed over on its own.
HANDOFF_GRACE = 90
KEPT_TOOL_CALLS = 60  # The newest tool calls a subagent's page keeps.
TOUCHED_FILES_MAX = 25  # The files a handover names; the record keeps them all.
EDIT_TITLES = frozenset({STEP_TITLES["edit"], STEP_TITLES["write"]})
WRAP_UP_WORDS = (
    "时间提醒：距离本次子 Agent 时间上限还剩约 {minutes} 分钟。请停止开新的调查或大范围改动，抓紧收尾，"
    "把已完成的部分、改过的文件和没做完的部分写成清晰结论返回；到时会被强制结束，没有机会再补充。"
)
MAX_INVITED_MODELS = 6
# Seconds stop_group waits after each signal when the owner stops a subagent (as backends/claude/process.py close).
STOP_GRACE = 3
# A failed subagent's ``end_reason`` (data contract v37): the error codes the page has words for, others are "error".
END_REASONS = frozenset({"timeout", "rate_limited", "quota_exhausted", "server_fault", "authentication_error", "region_blocked"})

_LOCK = threading.Lock()
_SUBAGENT_STOPS: dict[str, threading.Event] = {}
_SUBAGENT_CONTROLS: dict[str, Any] = {}
_SUBAGENT_PROCS: dict[str, Any] = {}
_TOPIC_SUBAGENTS: dict[str, set[str]] = {}
# A topic's batches whose thread has not ended: from the start until its last handover went to the main model (or there
# was none to make). _TOPIC_SUBAGENTS is emptied as each subagent ends, up to HANDOFF_GRACE before its handover.
_TOPIC_BATCHES: dict[str, int] = {}


def recover_orphan_invites(state: Path, log) -> None:
    """Interrupt persisted invited subagents that have no live runner in this Bridge process."""
    with _LOCK:
        live = set(_SUBAGENT_STOPS)
    core_subagents.interrupt_orphan_invites(state, live, log)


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
    *,
    ask_model=None,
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
        council_shared.notify_sync(on_update)

    if stop_event.is_set():
        now_ts = int(time.time())
        record.update({"status": "interrupted", "ended_at": now_ts, "last_activity_at": now_ts, "conclusion": "已停止"})
        agent_turn.update({"status": "stopped", "body": "已停止", "ended_at": now_ts})
        flush(force=True)
        return dict(record)
    try:
        council_shared.check_redaction(state, topic_id, "@模型子 Agent")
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
        if callable(ask_model):
            ok, out_text, err_code = ask_model(
                env, state, harness, model_id, "你是受邀协助当前话题的子 Agent。", full_prompt,
                workdir=workdir, timeout=SUBAGENT_TIMEOUT,
            )
        else:
            ok, out_text, err_code = False, "", "root_failed"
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
                msg = council_shared.human_error(err_code)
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
        pid = getattr(proc, "pid", None)
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return
        try:
            pgid = os.getpgid(pid)
        except OSError:
            pgid = pid
        ident = process_identity(pid)
        proc_started = int(time.time())
        proc_meta: dict[str, Any] = {"pid": pid, "pgid": pgid, "started_at": proc_started}
        if ident is not None:
            proc_meta["identity"] = ident
        with state_lock:
            record["process"] = proc_meta
            record["pid"] = pid
            record["pgid"] = pgid
            record["proc_started_at"] = proc_started
        flush(force=True)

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
                detail = str(res.failure_detail or final_text or council_shared.human_error(fail_code)).strip() or "子 Agent 执行失败"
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
    *,
    ask_model=None,
) -> None:
    try:
        local_facts = council_shared.local_topic_facts(state, topic_id)
        history_excerpt = council_shared.topic_history_excerpt(state, topic_id, exclude_last_user=True)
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
                    ask_model=ask_model,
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
        council_shared.notify_sync(on_update)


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
            council_shared.notify_sync(on_update)
            return True
        except SteerUncertain:
            _mark_reported(state, topic_id, finished)
            council_shared.notify_sync(on_update)
            return True
        except SteerRefused:
            pass
    if any(steering.steer_stage(j) != "ended" for j in topic_jobs):
        # At the head: what the owner queued while the subagents ran goes after their handover (app/web_ops.py say).
        ts = time.time()
        queued_inputs.put_back(state, topic_id, {"id": f"q-{handoff_msg_id}", "text": handoff_prompt, "created_at": ts,
                                                 "updated_at": ts}, 0)
        _mark_reported(state, topic_id, finished)
        council_shared.notify_sync(on_update)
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
    council_shared.notify_sync(on_update)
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
    ask_model=None,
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
    council_shared.check_redaction(state, topic_id, "@模型子 Agent")

    model_keys = list(dict.fromkeys(str(m or "").strip() for m in (raw_models or ()) if isinstance(m, str) and str(m).strip()))
    if not model_keys or len(model_keys) > MAX_INVITED_MODELS:
        raise ValueError(f"单次最多同时 @ {MAX_INVITED_MODELS} 个模型")

    with council_shared.claim_topic_start(topic_id):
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

        council_shared.notify_sync(on_update)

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
            kwargs={"ask_model": ask_model},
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
    council_shared.notify_sync(on_update)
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
        council_shared.notify_sync(on_update)
    return count
