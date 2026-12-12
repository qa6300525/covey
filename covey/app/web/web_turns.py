"""What a turn tells the web page beside its words (docs/web.md; data contract v3): the steps of its process,
the checkpoint's plan, the token figures, the time it took and the notes of the memory feature. Pure shaping of a job record and its trace
(core/trace_store.py) into the optional fields of a ``turn`` item; app/web/web_sync.py asks for them and keeps the result of an ended turn.

- ``steps``: the newest ``STEPS_KEPT`` steps of the main task as {id, kind, label, started_at, ended_at, status}; ``kind`` is by the step's
  title (``STEP_KINDS``), a running step's ``ended_at`` is None. A note (the progress note) is no step: it is the turn's body.
  When a turn exceeds ``STEPS_KEPT`` steps, ``total_steps`` (data contract v66) carries the true total count while ``steps`` stays capped.
  A subtask is one step from its start to its end, in its own words (data contract v8, ``steps_of``). The words are plain text, not the
  trace's card escaping; a step whose model said what it is for (Claude's "<purpose> · <command>") is labelled by the purpose and carries
  the command in ``detail``, as does a step whose label had to be cut (data contract v18, ``step_row``).
- ``plan``: the checkpoint's ``steps`` ({title, state}, core/checkpoint.py ``checkpoint_steps``); once the turn has ended, a step left
  ``doing`` is ``todo`` (it was not done, and nothing does it now).
- ``usage`` {input, output, cache_read, total}, ``seconds``, ``speed``, ``context`` {used, limit}: as the cards show them (cards/facts.py
  ``usage_figures``, core/metrics.py ``run_seconds``). While the turn runs ``seconds`` moves in steps of ``RUNNING_STEP`` and ``speed`` is a
  whole number, so a quiet minute does not change the item's ``rev`` every second.
- ``notes``: the record's ``memory_notes`` as written by the memory feature ({kind, text, scope, entry_id}); none without the field.
- ``memory`` (data contract v43): how many memory entries the turn carried, the titles of those it used (what the ended turn's
  checkpoint names in ``memory_used``) and their short codes (``memory_of``); a topic item's ``repos`` and ``home_start`` are
  ``topic_fields``.
- ``ran_with`` (data contract v27): the Harness, provider, model, budget and workspace the turn ran with (``ran_with``).
- ``artifacts`` (data contract v32): the turn's 产物 as its answer card lists them, each by its file name only, with its cloud-space link
  and size once uploaded, why it could not be, or that it is going up (``artifacts_of``).
- ``failure`` (data contracts v4, v10, v33): why the turn did not succeed and what next (core/failure.py failure_view), with what the
  page needs to act as the task card's buttons do (``failure_of``): each button's words, how the page carries it out, and a pending
  automatic retry.
- ``source`` and ``auto`` (data contract v78): what started the turn (core/turn_source.py ``kind``; for an older job without the
  field, what its message id says: ``LEGACY_SOURCES``), on the owner's line and on the answer alike, and whether the Bridge started it
  rather than the owner's words (``AUTO_SOURCES``: 周期任务, 到点回来看和长命令的叫醒, 叫醒负责人). An owner line the Bridge wrote
  (``SYSTEM_SOURCES``) also gets a one-line ``display`` (``system_words``), so a page that draws it as the owner's still shows one
  short line, not the instructions written to the model (``put_source``).

A field is left out when nothing is known; the page draws what it gets. Nothing here reads more than the trace file and the checkpoint of
one turn, and never raises."""
from __future__ import annotations

import functools
import html
import json
import re
import time
from pathlib import Path

from covey.app.turns import auto_retry, policy_retry, worker_failover
from covey.cards import facts
from covey.core import criteria, failure
from covey.core import worker_failover as pool_rules
from covey.core.butler import BUTLER, BUTLER_OFF, LEAD, LEAD_OFF, traits_of
from covey.core.checkpoint import artifact_key, checkpoint_delivery, checkpoint_steps, read_checkpoint, shows_change, upload_ledger
from covey.core import bg, history_index, projects, revisits, turn_source
from covey.core.checkpoint import current as current_checkpoint
from covey.core.look import WAITS
from covey.core.metrics import run_seconds, timings_of
from covey.core.state import epoch_seconds
from covey.core.statuses import NOT_ENDED
from covey.core.text import COMMAND_TITLES, command_core, command_purpose, no_paths
from covey.core.trace_store import load_trace
from covey.core.turn_words import BRIDGE_DEFAULTS, BRIDGE_HEAD, bridge_title

STEPS_KEPT = 80
PROGRESS_NOTES_KEPT = 40
PROGRESS_NOTE_CHARS = 1500
PROGRESS_NOTES_BYTES = 20_000
PROGRESS_NOTE_TITLE = "进展说明"
# On-demand full step fetch (data contract v70 ``steps_fetch``): bounded for ack transport safety while fitting multi-hour turns.
FULL_STEPS_MAX = 3000
FULL_STEPS_BYTES = 1_500_000
ACK_DATA_SAFE_BYTES = 1_900_000
FULL_NOTES_MAX = 400
FULL_NOTES_BYTES = 250_000
RUNNING_STEP = 10  # Seconds: the 用时 of a running turn moves by this much.
# What started a turn, as the page is told (``source``): every kind but the owner's own words, which need no word.
WEB_SOURCES = turn_source.KINDS - {turn_source.OWNER}
AUTO_SOURCES = frozenset({turn_source.SCHEDULE, turn_source.BRIDGE_WAKE, turn_source.WAKE})  # Started by the Bridge, not by words.
SYSTEM_SOURCES = AUTO_SOURCES | {turn_source.HANDOVER}  # Their owner line is the Bridge's writing: one short line on the page.
# A job written before turn_source, by its message id: the revisit and 长命令 wake-ups, a lead's wake-up.
LEGACY_SOURCES = ((revisits.PREFIX, turn_source.BRIDGE_WAKE), ("bg-wake-", turn_source.BRIDGE_WAKE),
                  (projects.WAKE_PREFIX, turn_source.WAKE))
AUTO_WAKE_KINDS = ("bg_exit", "bg_timeout", "revisit_due", "revisit_check", "schedule", "lead_wake")
WAKE_SUMMARY_CHARS = 120
WAKE_DETAIL_CHARS = 600
_SCHEDULE_HEAD = re.compile(r"^(?:\[Bridge 周期任务\]|[⏰⚡]\s*)\s*")
_BG_MORE_RE = re.compile(r"^还有\s+(\d+)\s+条")
_WAKE_PROMPT_TAILS = (
    "先看日志末尾判断结果",
    "请检查进程状态和日志活跃度",
    "先看现在的状态",
    "这是连续自动回看的第 ",
    "照常回复用户现在的状态",
    "多半是命令写错了、目录不对或缺权限",
    "设这个周期任务时指定过交给 ",
    "交给谁照管家规则自己判断",
    "回复里用一句话说这次怎么处理的",
    "如果一切正常无需打扰用户",
    "不用写 revisit",
)
SYSTEM_LINE_CHARS = 80
LABEL_CHARS = 80
CHECKPOINT_TITLE = "更新检查点"  # core/trace.py CHECKPOINT_STEP: a command that writes the task's checkpoint.
DETAIL_CHARS = 400
NOTE_KINDS = ("remembered", "voided", "undone", "skipped_ask", "reference", "superseded", "pending")  # The last two carry 不对 too.
NOTES_KEPT = 20
STEP_KINDS = {"读取文件": "read", "浏览目录": "read", "修改文件": "edit", "写入文件": "edit", "执行命令": "command", "后台命令": "command",
              "启动后台命令": "command", "更新检查点": "command", "查找文件": "search", "搜索文件": "search", "分配子任务": "subagent", "子任务": "subagent",
              "读取网页": "web", "搜索网页": "web"}
STEP_STATES = {"running": "running", "done": "done", "failed": "failed", "stopped": "failed"}
AGENT_STATES = {"running": "running", "pendingInit": "running", "completed": "done", "errored": "failed", "interrupted": "failed",
                "cancelled": "failed", "shutdown": "done"}
SUBTASK = "子任务"
UPLOAD_WAIT = 600  # Seconds after its turn's record last changed that an artifact neither up nor failed still reads 上传中 (the upload starts as the turn ends).
NAME_CHARS = 120
ERROR_CHARS = 200
RESULT_WORDS = {"完成": "做完了", "失败": "失败了", "中断": "中断了", "已停止": "停住了"}


def step_kind(title) -> str:
    title = str(title or "")
    return STEP_KINDS.get(title) or ("think" if "思考" in title else "other")


def _step_entries(snapshot) -> tuple[list, float | None]:
    """Filtered (key, step, agent_or_none) entries of the snapshot's main task, oldest first."""
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    steps = snapshot.get("steps")
    if not isinstance(steps, dict):
        return [], None
    agents = snapshot.get("agents") if isinstance(snapshot.get("agents"), dict) else {}
    ended = snapshot.get("ended_at") if isinstance(snapshot.get("ended_at"), (int, float)) else None
    order = [key for key in (snapshot.get("step_order") or list(steps)) if key in steps]
    picked = []
    for key in order:
        step = steps[key]
        if not isinstance(step, dict) or ("agent-" + str(key)) in steps:
            continue
        agent = agents.get(str(key)[len("agent-"):]) if str(key).startswith("agent-") else None
        if isinstance(agent, dict):
            picked.append((key, step, agent))
            continue
        if step.get("status") == "note":
            continue
        picked.append((key, step, None))
    return picked, ended


def _all_steps(snapshot) -> list:
    """All steps of the snapshot's main task, oldest first (notes omitted, subtasks folded into one row each)."""
    picked, ended = _step_entries(snapshot)
    return [agent_step(key, step, agent, ended) if agent is not None else step_row(key, step)
            for key, step, agent in picked]


def _tail_steps(snapshot, max_steps: int) -> tuple[list, int]:
    """(newest max_steps shaped rows, true total step count) without shaping dropped head steps."""
    picked, ended = _step_entries(snapshot)
    total = len(picked)
    tail = picked[-max(1, int(max_steps)):] if total else []
    rows = [agent_step(key, step, agent, ended) if agent is not None else step_row(key, step)
            for key, step, agent in tail]
    return rows, total


def _window_meta(total: int, kept: int, reason: str) -> tuple[dict, str]:
    """Window bounds and plain-Chinese truncation notice for steps_fetch."""
    omitted = max(0, total - kept)
    start = max(1, total - kept + 1) if kept > 0 else 0
    end = total if kept > 0 else 0
    window = {"start": start, "end": end, "kept": kept, "omitted": omitted, "reason": reason}
    if reason == "max_bytes":
        if kept <= 0:
            notice = f"步骤数据超过体积上限，已省略全部 {total:,} 步明细"
        elif omitted <= 0:
            notice = f"步骤明细超过体积上限，已压缩保留最近 {kept:,} 步（共 {total:,} 步）"
        else:
            notice = f"步骤数据超过体积上限，已截断至最近 {kept:,} 步（共 {total:,} 步，省略前面 {omitted:,} 步）"
    else:
        notice = f"步骤较多（共 {total:,} 步），当前仅展示最近 {kept:,} 步（省略前面 {omitted:,} 步）"
    return window, notice


def _json_bytes(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _pack_process(rows: list, total: int, notes: list, budget: int, clipped_by_count: bool, forced_bytes: bool = False) -> dict:
    """Pack newest steps and progress notes strictly within ``budget`` UTF-8 bytes with window metadata when clipped."""
    cur_notes = list(notes)
    notes_cap = max(512, budget // 4)
    while cur_notes and _json_bytes(cur_notes) > notes_cap:
        cur_notes.pop(0)

    def build(cur_steps: list, note_list: list, reason: str) -> dict:
        complete = (len(cur_steps) == total) and not clipped_by_count and not forced_bytes
        out = {"steps": cur_steps, "total_steps": total, "complete": complete}
        if note_list:
            out["progress_notes"] = note_list
        if not complete:
            window, notice = _window_meta(total, len(cur_steps), reason)
            out["window"] = window
            out["notice"] = notice
        return out

    init_reason = "max_bytes" if forced_bytes else ("max_steps" if clipped_by_count else "max_bytes")
    candidate = build(rows, cur_notes, init_reason)
    if _json_bytes(candidate) <= budget:
        return candidate

    lo, hi = 0, len(rows)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _json_bytes(build(rows[-mid:], cur_notes, "max_bytes")) <= budget:
            lo = mid
        else:
            hi = mid - 1
    kept_steps = rows[-lo:] if lo > 0 else []
    if not kept_steps and rows:
        slim = {k: v for k, v in rows[-1].items() if k != "detail"}
        while cur_notes and _json_bytes(build([slim], cur_notes, "max_bytes")) > budget:
            cur_notes.pop(0)
        if _json_bytes(build([slim], cur_notes, "max_bytes")) <= budget:
            kept_steps = [slim]
    result = build(kept_steps, cur_notes, "max_bytes")
    while cur_notes and _json_bytes(result) > budget:
        cur_notes.pop(0)
        result = build(kept_steps, cur_notes, "max_bytes")
    return result


def steps_with_total(snapshot) -> tuple[list, int]:
    """(newest STEPS_KEPT steps, true total step count before truncation)."""
    return _tail_steps(snapshot, STEPS_KEPT)


def steps_of(snapshot) -> list:
    """The newest STEPS_KEPT steps of the snapshot's main task, oldest first.

    A subtask is one step (data contract v8): the ``agent-<id>`` step the trace keeps for it, with kind ``subagent``, the
    subtask's own words (``agent_words``) and its end from the agent's state; the ``分配子任务`` call that started it is left
    out, as it is the same subtask (one started in the background ends that call in a tenth of a second), not
    子任务：子任务 at 0 and 分配子任务：Agent at 0.1 s."""
    return _tail_steps(snapshot, STEPS_KEPT)[0]


def progress_notes_of(snapshot, max_items=PROGRESS_NOTES_KEPT, max_bytes=PROGRESS_NOTES_BYTES) -> list:
    """Timestamped progress notes of the snapshot, oldest first (data contract v69 ``progress_notes``).

    Keeps the newest notes within ``max_items`` and ``max_bytes`` so routine sync stays bounded while on-demand
    ``steps_fetch`` (v70) can pull the full narrative trail."""
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    steps = snapshot.get("steps")
    if not isinstance(steps, dict):
        return []
    order = [key for key in (snapshot.get("step_order") or list(steps)) if key in steps]
    rows = []
    for key in order:
        step = steps[key]
        if not isinstance(step, dict):
            continue
        if step.get("status") != "note" or step.get("title") != PROGRESS_NOTE_TITLE:
            continue
        raw = html.unescape(str(step.get("detail") or "")).strip()
        if not raw:
            continue
        if len(raw) > PROGRESS_NOTE_CHARS:
            raw = raw[:PROGRESS_NOTE_CHARS - 1].rstrip() + "…"
        started = step.get("started")
        at = round(float(started), 3) if isinstance(started, (int, float)) and not isinstance(started, bool) else None
        rows.append({"id": str(key), "at": at, "text": raw})
    if not rows:
        return []
    rows = rows[-max_items:]
    kept = []
    used = 0
    for row in reversed(rows):
        size = len(row["text"].encode("utf-8")) + 48
        if kept and used + size > max_bytes:
            break
        kept.append(row)
        used += size
    kept.reverse()
    return kept


def full_process(snapshot, max_steps=FULL_STEPS_MAX, max_bytes=FULL_STEPS_BYTES) -> dict:
    """Full steps and progress notes for on-demand ``steps_fetch`` (data contract v70), bounded to fit one ack."""
    limit_steps = max(1, int(max_steps))
    budget = max(4_096, min(int(max_bytes), ACK_DATA_SAFE_BYTES))
    rows, total = _tail_steps(snapshot, limit_steps)
    notes = progress_notes_of(snapshot, max_items=FULL_NOTES_MAX, max_bytes=min(FULL_NOTES_BYTES, budget // 4))
    return _pack_process(rows, total, notes, budget, clipped_by_count=(total > len(rows)))


def shrink_full_process(data, max_bytes: int) -> dict | None:
    """Tighten an already-built ``full_process`` payload after a 413 response; None when it cannot fit."""
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        return None
    budget = max(4_096, min(int(max_bytes), ACK_DATA_SAFE_BYTES))
    rows = list(data["steps"])
    raw_total = data.get("total_steps")
    total = max(len(rows), int(raw_total) if isinstance(raw_total, int) and not isinstance(raw_total, bool) else len(rows))
    notes = list(data["progress_notes"]) if isinstance(data.get("progress_notes"), list) else []
    packed = _pack_process(rows, total, notes, budget, clipped_by_count=(total > len(rows)), forced_bytes=True)
    return packed if _json_bytes(packed) <= budget else None


def plain_words(text) -> str:
    """Trace text (escaped for cards by core/text.py safe_text: HTML entities and Markdown backslashes) as plain words on one line."""
    return " ".join(html.unescape(re.sub(r"\\([`*_\[\]\\])", r"\1", str(text or ""))).split())


@functools.lru_cache(maxsize=4096)
def _build_step_row(key_s: str, raw_title, raw_detail, raw_status, raw_started, raw_ended) -> tuple[tuple[str, object], ...]:
    title = "调用工具" if raw_title == "tool" else str(raw_title or "")
    words = plain_words(raw_detail)
    purpose, cut, command = words.partition(" · ")
    name, more = (purpose, command) if cut and purpose else (words, "")
    if not (cut and purpose) and words and (title in COMMAND_TITLES or title == CHECKPOINT_TITLE):
        # A command its model said nothing of in a field: a comment it began with, else what it runs past its wrappers and
        # setup lines (core/text.py); a checkpoint write by its title alone. The whole command is the detail.
        text = html.unescape(re.sub(r"\\([`*_\[\]\\])", r"\1", str(raw_detail or "")))
        said = command_purpose(text)
        name = said or ("" if title == CHECKPOINT_TITLE else " ".join(command_core(text).split()))
        more = words if name != words else ""
    label = f"{title}：{name}" if name else title
    if not more and len(label) > LABEL_CHARS:
        more = words
    status = STEP_STATES.get(raw_status, "done")
    items: list[tuple[str, object]] = [
        ("id", key_s),
        ("kind", step_kind(raw_title)),
        ("label", label[:LABEL_CHARS]),
        ("started_at", raw_started if isinstance(raw_started, (int, float)) else 0),
        ("ended_at", None if status == "running" else raw_ended if isinstance(raw_ended, (int, float)) else None),
        ("status", status),
    ]
    if more:
        items.append(("detail", more[:DETAIL_CHARS]))
    return tuple(items)


def step_row(key, step) -> dict:
    """One ordinary step (data contract v18): ``label`` is its title and what it is about, in plain text; ``detail``, only when there
    is more to it, is the command after the model's stated purpose or the whole of a label that was cut, so
    the page neither cuts a long label to its first words nor shows "&amp;" in the command."""
    key_s = str(key)
    raw_title = step.get("title")
    raw_detail = step.get("detail")
    raw_status = step.get("status")
    raw_started = step.get("started")
    raw_ended = step.get("ended")
    # Running turns re-shape up to STEPS_KEPT steps every second while only the tail step changes; memoize pure scalar rows.
    if (type(raw_title) in (str, type(None))
            and type(raw_detail) in (str, type(None))
            and type(raw_status) in (str, type(None))
            and type(raw_started) in (int, float, type(None))
            and type(raw_ended) in (int, float, type(None))):
        return dict(_build_step_row(key_s, raw_title, raw_detail, raw_status, raw_started, raw_ended))
    return dict(_build_step_row.__wrapped__(key_s, raw_title, raw_detail, raw_status, raw_started, raw_ended))


def agent_words(agent) -> str:
    """What a subtask is about: its name unless that is the placeholder (Claude Code names it by the Agent call's
    description, Codex by its path), else the prompt Codex started it with, else 子任务."""
    for value in (agent.get("name"), agent.get("description")):
        words = " ".join(str(value or "").split())
        if words and not words.startswith(SUBTASK):
            return words
    return SUBTASK


def agent_step(key, step, agent, ended) -> dict:
    """The step of one subtask, from its agent state; one still live when the trace has ended ends with it."""
    status = AGENT_STATES.get(agent.get("status"), "done")
    end = agent.get("ended_at") if isinstance(agent.get("ended_at"), (int, float)) else None
    if status == "running" and ended is not None:
        status = "done"
    if status != "running" and end is None:
        end = ended
    start = agent.get("started_at") if isinstance(agent.get("started_at"), (int, float)) else step.get("started")
    return {"id": str(key), "kind": "subagent", "label": f"{SUBTASK}：{agent_words(agent)}"[:LABEL_CHARS],
            "started_at": start if isinstance(start, (int, float)) else 0, "ended_at": None if status == "running" else end, "status": status}


def plan_of(record) -> list:
    path = str((record or {}).get("checkpoint_path") or "")
    if not path:
        return []
    return checkpoint_steps(current_checkpoint(record))  # The 本机实时通道's copy while it runs, else the file.


def figures(record, snapshot, running, now) -> dict:
    """usage, seconds, speed and context of the turn, each only when known."""
    out = {}
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    seconds = run_seconds(timings_of(record), snapshot, now)
    if seconds is not None:
        out["seconds"] = float(int(seconds // RUNNING_STEP * RUNNING_STEP)) if running else round(seconds, 1)
    if snapshot:
        shown = facts.usage_figures(snapshot)
        counts = shown["shown"]
        have = {name: counts.get(key) for name, key in (("input", "input_tokens"), ("output", "output_tokens"), ("cache_read", "cache_read_tokens"))
                if type(counts.get(key)) is int}
        if have:
            out["usage"] = {"input": have.get("input", 0), "output": have.get("output", 0), "cache_read": have.get("cache_read", 0),
                            "total": have.get("input", 0) + have.get("output", 0)}
        speed = shown["speed"]
        if isinstance(speed, (int, float)) and speed > 0:
            out["speed"] = round(speed) if running else round(speed, 1)
        used = shown["context"]
        if type(used) is int and used > 0:
            window = shown["window"]
            out["context"] = {"used": used, "limit": window if type(window) is int and window > 0 else 0}
    return out


def ran_with(record, menu=None, topic=None, tiers_cache=None) -> dict:
    """What the turn the job ``record`` made ran with, in the words the launch card names them (data contract v27 ``ran_with``, the
    answer's foot on the page): {harness, provider, model, effort, workspace}. ``menu`` is the launch card's model menu
    (app/launch_models.py available_models; {} or None: the model's own name, core/model_names.py, and no provider); ``topic`` (topic.json) names the Harness and workspace of an older record that
    does not. {} without a Harness."""
    from covey.core.menu_choice import tiers
    from covey.core.model_names import model_name
    record = record if isinstance(record, dict) else {}
    topic = topic if isinstance(topic, dict) else {}
    harness = str(record.get("harness_id") or topic.get("harness_id") or "")
    if not harness:
        return {}
    menu = menu if isinstance(menu, dict) else {}
    model = str(record.get("model") or "")
    entry = menu.get(f"{harness}:{model}") or {}
    if menu:
        if tiers_cache is not None and harness in tiers_cache:
            harnesses, providers, _ = tiers_cache[harness]
        else:
            resolved = tiers(menu, harness)
            if tiers_cache is not None:
                tiers_cache[harness] = resolved
            harnesses, providers, _ = resolved
    else:
        harnesses, providers = {}, {}
    out = {"harness": str(harnesses.get(harness) or harness), "provider": str(providers.get(entry.get("provider", ""), "")) if entry else "",
           "model": str(entry.get("display_name") or entry.get("label") or "") or model_name(model) or model,
           "effort": str(record.get("effort") or ""), "workspace": str(record.get("workspace_name") or topic.get("workspace_name") or "")}
    return {key: value for key, value in out.items() if value}


def artifacts_of(state, record, now=None, checkpoint=None) -> list:
    """The 产物 of the turn the job ``record`` made (data contract v32 ``artifacts``), the files its answer card lists
    (app/artifact_policy.py ``drive_paths``: configuration and credential paths left off) with what their cloud-space upload says
    (core/checkpoint.py ``upload_ledger``): {name, key} each, plus ``link`` and ``size`` once up, ``error`` when it could not go up,
    ``uploading`` while the upload is under way or, without a ledger, within UPLOAD_WAIT of the record's last change. ``key``
    (data contract v88) is core/checkpoint.py ``artifact_key``, what the page's ``artifact_fetch`` names the file by; a regular file of
    this machine not up (yet) has its ``size`` from one ``stat``. A file's own name only: no local path goes to the page, an upload's
    error has its paths cut to their last part. [] without artifacts or when they cannot be read."""
    from covey.app.artifact_policy import drive_paths, local_size
    try:
        has_record_artifacts = (
            (bool(record.get("result_file_path")) and not record.get("result_file_kept"))
            or bool(record.get("diff_artifact_path"))
            or bool(record.get("raw_reply_artifact_path"))
        )
        if not record.get("checkpoint_path") and not has_record_artifacts:
            return []
        if isinstance(checkpoint, dict) and not has_record_artifacts:
            raw_list = checkpoint.get("artifacts", [])
            if not (isinstance(raw_list, list) and any(isinstance(p, str) for p in raw_list)):
                return []
        paths = drive_paths(record)
        ledger = upload_ledger(state, record["key"]) if paths else {}
    except (OSError, ValueError, KeyError, TypeError):
        return []
    files, errors = ledger.get("files"), ledger.get("errors")
    files, errors = files if isinstance(files, dict) else {}, errors if isinstance(errors, dict) else {}
    now = time.time() if now is None else now
    ended_undelivered = (record.get("delivery_ok") is False
                         or str(record.get("status") or "") in {"failed", "cancelled", "interrupted"})
    from covey.core.app_manifest import artifact_upload
    going = (artifact_upload() and (ledger.get("status") == "uploading"
             or (not ledger and not ended_undelivered
                 and now - (epoch_seconds(record.get("updated_at")) or 0) < UPLOAD_WAIT)))
    out = []
    for raw in paths:
        key = artifact_key(raw)
        up = files.get(key) if isinstance(files.get(key), dict) else {}
        # A file up without its own link (lark-cli found none, app/artifacts.py) opens the task's folder it is in.
        link = str(up.get("url") or (up and ledger.get("folder_url")) or "")
        item = {"name": no_paths(str(up.get("name") or Path(raw).name or raw))[:NAME_CHARS], "key": key}
        if link.startswith("https://"):
            item["link"] = link
            if type(up.get("size")) is int:
                item["size"] = up["size"]
        else:
            size = local_size(record, raw)
            if size is not None:
                item["size"] = size
            if str(errors.get(key) or "").strip():
                item["error"] = " ".join(no_paths(errors[key]).split())[:ERROR_CHARS]
            elif going:
                item["uploading"] = True
        out.append(item)
    return out


def ended_figures(state, record) -> dict:
    """``figures`` of the ended turn the job ``record`` made, its trace read from disk; {} when it cannot be read."""
    try:
        snapshot = load_trace(Path(state), record) or {}
        return figures(record, snapshot, False, time.time())
    except (OSError, ValueError, KeyError, TypeError):
        return {}


# How the page carries out each next step: RECOVER is its ``recover`` operation (app/web/web_ops.py: the task card's
# own click), SWITCH its own 换配置 (the ``switch`` operation over the topic's ``config``; a project's lead's too),
# SETTINGS its own 设置「模型」page (换个模型 of the butler), FEISHU what only Feishu can do.
RECOVER, SWITCH, SETTINGS, FEISHU = "recover", "switch", "settings", "feishu"
STOP_AUTO_RETRY = "stop_auto_retry"  # 停止自动重试, the ``recover`` action that cancels a pending automatic retry.
BACKUP = "backup"  # 用备用模型接着做, the ``recover`` action that moves the topic onto its 备用池's backup model (``failure_of``).


def failure_of(record, state_dir=None) -> dict | None:
    """The ``failure`` of the turn the job ``record`` made (core/failure.py failure_view: ``title``, ``detail``, ``actions``), or None
    when it succeeded, waits, runs or the owner stopped it; with ``labels`` (each action's button as the task card says it: continue is
    检查并继续 or 重新投递结果, retry 现在重试), ``how`` (``RECOVER``, ``SWITCH``, ``SETTINGS`` or ``FEISHU`` for each action) and, while an automatic
    retry is scheduled, ``auto_retry`` {state, at, attempt, total, kind, now}: ``now`` is the action that runs it at once as the card's
    button does (the scheduled one is then dropped, never both), ``total`` None for a ladder that starts over after progress. No ``now``
    argument: what is pushed does not change by the minute (the page counts down from ``at``). With ``state_dir``, ``backup``
    {harness, model, effort, label, action} when the 干活话题备用池 offers 用备用模型接着做 on it (core/worker_failover.py offered;
    ``action`` is the ``recover`` action that does it, kept out of ``actions`` so a page that does not know it draws nothing)."""
    view = failure.failure_view(record)
    if view is None:
        return None
    actions = list(view["actions"])
    seat = traits_of(record)
    if seat.switch_config or seat in (LEAD, LEAD_OFF):
        switch = SWITCH
    elif seat in (BUTLER, BUTLER_OFF):
        switch = SETTINGS
    else:
        switch = FEISHU
    how = {name: switch if name == failure.SWITCH_MODEL else RECOVER for name in actions}
    labels = {name: failure.label(record, name) for name in actions}
    out = {**view, "labels": labels, "how": how}
    if auto_retry.pending(record):
        kind = auto_retry.kind_of(record)
        now = failure.RETRY if failure.RETRY in actions else failure.CONTINUE
        counted = auto_retry.KINDS[kind].counted or not auto_retry.long_ladder()
        at, attempt = record.get("auto_retry_at"), record.get("auto_retry_attempt")
        # A rate limit's or a server fault's: its place along the whole chain and the chain's limit (auto_retry.CHAIN_RETRIES),
        # as the title says it (core/failure.py chain_words), so the page does not count a second, shorter way.
        chain = record.get("auto_retry_total") if auto_retry.chained(kind) else None
        chain = chain if isinstance(chain, int) and not isinstance(chain, bool) and chain > 0 else None
        out["auto_retry"] = {"state": "pending",
                             "at": round(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
                             "attempt": chain or (attempt if isinstance(attempt, int) and not isinstance(attempt, bool) else None),
                             "total": auto_retry.CHAIN_RETRIES if chain else len(auto_retry.delays_of(kind)) if counted else None,
                             "kind": kind, "now": now}
        labels.setdefault(now, failure.LABELS[failure.RETRY] if now == failure.RETRY else failure.label(record, now))
        labels[STOP_AUTO_RETRY] = "停止自动重试"
        how.setdefault(now, RECOVER)
        how[STOP_AUTO_RETRY] = RECOVER
    elif policy_retry.pending(record):
        out["auto_retry"] = {"state": "pending", "at": None, "attempt": None, "total": None,
                             "kind": "policy_retry", "now": None}
        labels[STOP_AUTO_RETRY] = "不用重试"
        how[STOP_AUTO_RETRY] = RECOVER
    found = (pool_rules.offered(state_dir, record) if state_dir is not None and not policy_retry.pending(record)
             and failure.failure_code(record) in pool_rules.LIMITS + pool_rules.REFUSALS else None)
    if found is not None:
        route = pool_rules.triple(found)  # Named as the topic's bar and the pool's rules name it: its budget too.
        out["backup"] = {**route, "label": worker_failover.label_of(route), "action": BACKUP}
    return out


def notes_of(record) -> list:
    rows = (record or {}).get("memory_notes")
    out = []
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, dict) and row.get("kind") in NOTE_KINDS and str(row.get("text") or "").strip():
            out.append({"kind": row["kind"], "text": str(row["text"])[:300], "scope": str(row.get("scope") or "")[:40],
                        "entry_id": str(row.get("entry_id") or "")[:40]})
    return out[-NOTES_KEPT:]


# 主目录启动 and the memory a turn carried (data contract v43, docs/web.md): optional, left out when nothing is known.
REPOS_KEPT = 10
MEMORY_KEPT = 40


def topic_fields(topic) -> dict:
    """What a topic item adds of its ``topic.json`` (``topic``): ``repos`` [{name, mode, worktree_tail?, branch?, rules_read}]
    (core/topic_repos.py TopicRepo, the worktree by its last part only) and ``home_start`` true for a topic that started
    in the home. {} for an older topic."""
    topic = topic if isinstance(topic, dict) else {}
    out, repos = {}, []
    for repo in topic.get("repos") if isinstance(topic.get("repos"), list) else ():
        if not isinstance(repo, dict) or not str(repo.get("name") or "").strip():
            continue
        row = {"name": str(repo["name"])[:64], "mode": "write" if repo.get("mode") == "write" else "read",
               "rules_read": bool(repo.get("rules_read_at"))}
        if str(repo.get("worktree") or "").strip():
            row["worktree_tail"] = Path(str(repo["worktree"])).name
        if str(repo.get("branch") or "").strip():
            row["branch"] = str(repo["branch"])[:120]
        repos.append(row)
    if repos:
        out["repos"] = repos[:REPOS_KEPT]
    if topic.get("home_start") is True:
        out["home_start"] = True
    return out


def memory_of(state, record, checkpoint=None) -> dict | None:
    """The turn's ``memory`` {count, used, codes}: how many entries it carried (the record's ``memory_ids``), those it said
    it used as [{code, title}] and the short codes it carried. None for a turn that carried none. What it used is what its
    checkpoint (``checkpoint``, read by the caller once the turn has ended) names in ``memory_used`` (a short code, a ref or an
    older M number, read against the turn's own ``memory_ids``: core/memstore.py find_in_turn, as app/memory/memory_observe.py
    counts it), else what an older record kept in ``memory_used``; each the entry's short code ("" while it has none) and its
    title (the name itself while it cannot be told). ``used`` and ``codes`` are lists of their own (the page draws each code
    with its title, never by position)."""
    from covey.core import memstore

    def code_of(item):  # app/memory/memory_turn.py writes {n: its short code, ref, scope, kind, by}; an older turn a code or an M number.
        if isinstance(item, dict):
            return str(item.get("n") or item.get("ref") or "")
        return str(item)
    carried = [row for row in (record or {}).get("memory_ids") or () if isinstance(row, dict)]
    ids = [code_of(item) for item in (record or {}).get("memory_ids") or () if code_of(item).strip()]
    named = (checkpoint or {}).get("memory_used") if isinstance(checkpoint, dict) else None
    if not isinstance(named, list) or not named:
        named = (record or {}).get("memory_used") or ()
    used = list(dict.fromkeys(str(item).strip() for item in named if isinstance(item, str) and item.strip()))
    if not ids and not used:
        return None

    def one(key):
        try:
            entry = memstore.find_in_turn(state, key, carried) if carried else memstore.find(state, key)
        except (NotImplementedError, OSError, ValueError, KeyError, TypeError):
            entry = None
        code = str(getattr(entry, "code", "") or (key if memstore.is_code(key) else ""))
        return {"code": code, "title": str(getattr(entry, "title", "") or key)[:memstore.TITLE_CHARS]}
    return {"count": len(ids), "used": [one(key) for key in used[:MEMORY_KEPT]],
            "codes": [key for key in ids if memstore.is_code(key)][:MEMORY_KEPT]}


def extras(state, record, running, now=None, snapshot=None, include_steps=True, checkpoint=None) -> dict:
    """The optional fields of the turn the job ``record`` made (its trace read from disk, unless the caller has ``snapshot``)."""
    now = time.time() if now is None else now
    try:
        snapshot = load_trace(Path(state), record) or {} if snapshot is None else snapshot
    except (OSError, ValueError, KeyError, TypeError):
        snapshot = {}
    out = {}
    try:
        if include_steps:
            steps, total_steps = steps_with_total(snapshot)
            if steps:
                out["steps"] = steps
                if total_steps > len(steps):
                    out["total_steps"] = total_steps
            pnotes = progress_notes_of(snapshot)
            if pnotes:
                out["progress_notes"] = pnotes
        ended = not running and record.get("status") not in WAITS
        # For an ended turn whose status is terminal, current_checkpoint and _checkpoint read the same file: read it once.
        if ended and record.get("status") not in NOT_ENDED:
            cp = checkpoint if isinstance(checkpoint, dict) else _checkpoint(record)
            plan = checkpoint_steps(cp) if cp else []
        else:
            plan = plan_of(record)
            cp = (checkpoint if isinstance(checkpoint, dict) else _checkpoint(record)) if ended else {}
        if plan and ended:
            # The turn has ended: a step its checkpoint left ``doing`` was not done, and nothing does it now.
            plan = [{**step, "state": "todo"} if step.get("state") == "doing" else step for step in plan]
        if plan:
            out["plan"] = plan
        out.update(figures(record, snapshot, running, now))
        notes = notes_of(record)
        if notes:
            out["notes"] = notes
        memory = memory_of(state, record, cp)
        if memory:
            out["memory"] = memory
        if ended:
            out.update(checked(state, record, cp))
    except (OSError, ValueError, KeyError, TypeError):
        return out
    return out


def _checkpoint(record) -> dict:
    """The checkpoint of the turn of ``record`` ({} without one, or one that cannot be read)."""
    path = str(record.get("checkpoint_path") or "")
    try:
        return read_checkpoint(Path(path)) if path else {}
    except (OSError, ValueError, TypeError):
        return {}


def checked(state, record, cp=None) -> dict:
    """What an ended turn's checkpoint says of its topic's 完成标准 and of what it delivered (data contract v34), as its answer
    card has it: ``criteria`` [{item, state, evidence}] for each of the topic's criteria (core/criteria.py, the state its
    checkpoint marked, 没查 for one it did not; without criteria on the topic, the checkpoint's own marks), ``delivery``
    {commit, deployed, verified} (core/checkpoint.py checkpoint_delivery) when the card shows 改动 (``shows_change``: a commit,
    or files changed and a delivery written). Neither when there is nothing to say."""
    if cp is None:
        cp = _checkpoint(record)
    if not cp:
        return {}
    out = {}
    items, marked = criteria.read(state, str(record.get("topic_id") or "")), criteria.marks(cp)
    if items:
        unmet = {item: state_ for state_, item in criteria.unmet(items, cp)}
        evidence = {item: said for item, _, said in marked if said}
        rows = [{"item": item, "state": unmet.get(item, criteria.MET), **({"evidence": evidence[item]} if item in evidence else {})}
                for item in items]
    else:
        rows = [{"item": item, "state": state_, **({"evidence": said} if said else {})} for item, state_, said in marked if item]
    if rows:
        out["criteria"] = rows
    delivery = checkpoint_delivery(cp)
    diff = str(record.get("diff_json_path") or "")
    if delivery and shows_change(delivery, bool(diff) and Path(diff).is_file()):
        out["delivery"] = {name: value for name, value in delivery.items() if value}
    return out


IMAGES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")
VIDEOS = (".mp4", ".mov", ".webm", ".mkv", ".avi")


def library_kind(row) -> str:
    """A library entry's kind for the page: link, image, video or file (the library's own kinds are file, path, link, delivery)."""
    if row.get("kind") == "link":
        return "link"
    name = str(row.get("name") or row.get("ref") or "").lower()
    return "image" if name.endswith(IMAGES) else "video" if name.endswith(VIDEOS) else "file"


def event_words(text) -> str:
    """A ``thread_end`` receipt ("T34 的任务 #5 完成：…") as the page's grey line ("T34 做完了"); '' for a text it cannot read."""
    head = str(text or "").split("：", 1)[0].split()
    if len(head) >= 4 and head[1] == "的任务" and head[3] in RESULT_WORDS:
        return f"{head[0]} {RESULT_WORDS[head[3]]}"
    return ""


def source_of(job, message_id="") -> str:
    """What started a turn, for the page: ``job``'s turn_source kind when it has one (owner's words: ''), else what the message id
    (the job's, or ``message_id`` of a history line without a job) says of an older job (``LEGACY_SOURCES``), else ''."""
    kind = turn_source.kind(job) if isinstance(job, dict) else turn_source.LEGACY
    if kind in WEB_SOURCES:
        return kind
    if kind != turn_source.LEGACY:
        return ""
    mid = str(message_id or (job.get("message_id") if isinstance(job, dict) else "") or "")
    return next((source for prefix, source in LEGACY_SOURCES if mid.startswith(prefix)), "")


def system_words(source, text) -> str:
    """The one line the page shows for an owner line the Bridge wrote: a wake-up's or a revisit's title as its cards say it
    (core/turn_words.py bridge_title: 收件箱有新回执, 到点回来看：<what to look at>), never the ``[Bridge 唤醒]`` orders after
    the head; else its first line. Cut to SYSTEM_LINE_CHARS with an ellipsis."""
    first = bridge_title(text) or next((line.strip() for line in str(text or "").splitlines() if line.strip()), "")
    if source == turn_source.WAKE and not first:
        first = BRIDGE_DEFAULTS["唤醒"]
    return first if len(first) <= SYSTEM_LINE_CHARS else first[:SYSTEM_LINE_CHARS - 1] + "…"


def _clip_wake_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + "…"


def _clean_wake_lines(text: str) -> list[str]:
    """Strip internal Bridge heads and model-only instruction tails from a wake prompt, shortening local paths."""
    cleaned: list[str] = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if any(line.startswith(prefix) for prefix in _WAKE_PROMPT_TAILS):
            continue
        if not cleaned:
            line = BRIDGE_HEAD.sub("", line, count=1).strip()
            line = _SCHEDULE_HEAD.sub("", line, count=1).strip()
        line = line.replace("（结束时会再叫醒你）", "（结束后会自动继续）").replace("，提前叫醒你：", "，提前回来看：")
        line = no_paths(history_index.scrub(line)).strip()
        if line:
            cleaned.append(line)
    return cleaned


def auto_wake_of(source: str, message_id: str = "", text: str = "") -> dict | None:
    """Structured auto-wake metadata ``{kind, summary?, detail?}`` for Bridge-initiated topic turns.

    Classifies deterministic wake types from ``source``, authoritative ``message_id`` prefixes
    (``bg-wake-`` / ``revisit-``), and canonical Bridge prompt headings, without guessing.
    Lead wake turns (``turn_source.WAKE``) are omitted so lead pages keep their existing 同步进展 indicator.
    """
    if source not in AUTO_SOURCES or source == turn_source.WAKE:
        return None
    mid = str(message_id or "")
    lines = _clean_wake_lines(text)
    first = lines[0] if lines else ""
    if source == turn_source.SCHEDULE:
        kind = "schedule"
    elif bg.is_bg_wake(mid):
        kind = "bg_timeout" if "已超时未结束" in first else "bg_exit"
    elif revisits.is_revisit(mid):
        kind = "revisit_check" if first.startswith("你约的条件") else "revisit_due"
    elif first.startswith("这个话题起的长命令已超时未结束"):
        kind = "bg_timeout"
    elif first.startswith("这个话题起的长命令有结束的了"):
        kind = "bg_exit"
    elif first.startswith("你约的条件"):
        kind = "revisit_check"
    else:
        kind = "revisit_due"

    out: dict = {"kind": kind}
    if not lines:
        return out

    summary = ""
    if kind in ("bg_exit", "bg_timeout"):
        bullets: list[str] = []
        extra_count = 0
        for ln in lines[1:]:
            if not ln.startswith("- "):
                break
            item_text = ln[2:].strip()
            more_match = _BG_MORE_RE.match(item_text)
            if more_match:
                extra_count += int(more_match.group(1))
            elif item_text:
                bullets.append(item_text)
        if bullets:
            lead_item = bullets[0].split("；", 1)[0].strip()
            total = len(bullets) + extra_count
            summary = f"{lead_item} 等 {total} 条" if total > 1 else lead_item
        else:
            summary = bridge_title(text) or first
    elif kind in ("revisit_due", "revisit_check"):
        for prefix in (
            "到了上一轮约定的回看时间，要看的是：",
            "你约的条件满足了，提前回来看：",
            "你约的条件检查出错，已经停了，提前回来看：",
            "你约的条件检查出错，已经停了，提前叫醒你：",
        ):
            if first.startswith(prefix):
                summary = first[len(prefix):].strip()
                break
        if not summary:
            summary = bridge_title(text) or first
    else:
        summary = bridge_title(text) or first

    if summary:
        out["summary"] = _clip_wake_text(summary, WAKE_SUMMARY_CHARS)
    detail = "\n".join(lines)
    if detail:
        out["detail"] = _clip_wake_text(detail, WAKE_DETAIL_CHARS)
    return out


def put_source(turn, job, message_id="", trigger_text="") -> None:
    """Write ``source``, ``auto`` and structured ``auto_wake`` on ``turn`` (an owner line or an answer) from ``job``
    (or the line's ``message_id``), or take them off when nothing is known (a cached turn read again); an owner line
    the Bridge wrote also gets its one-line ``display``."""
    source = source_of(job, message_id)
    if not source:
        turn.pop("source", None)
        turn.pop("auto", None)
        turn.pop("auto_wake", None)
        return
    turn["source"] = source
    mid = str(message_id) if message_id else (str(job.get("message_id") or "") if isinstance(job, dict) else "")
    if source in AUTO_SOURCES:
        turn["auto"] = True
        wake_text = trigger_text if trigger_text else (str(turn.get("body") or "") if turn.get("role") == "owner" else "")
        wake = auto_wake_of(source, mid, wake_text)
        if wake is not None:
            turn["auto_wake"] = wake
        else:
            turn.pop("auto_wake", None)
    else:
        turn.pop("auto", None)
        turn.pop("auto_wake", None)
    if turn.get("role") == "owner" and source in SYSTEM_SOURCES:
        turn["display"] = system_words(source, turn["body"])

