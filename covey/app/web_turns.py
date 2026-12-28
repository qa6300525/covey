"""What a turn tells the web page beside its words (docs/web.md, COVEY_WEB=1; data contract v3): the steps of its process,
the checkpoint's plan, the token figures, the time it took and the notes of the memory feature. Pure shaping of a job record and its trace
(core/trace_store.py) into the optional fields of a ``turn`` item; app/web_sync.py asks for them and keeps the result of an ended turn.

- ``steps``: the newest ``STEPS_KEPT`` steps of the main task as {id, kind, label, started_at, ended_at, status}; ``kind`` is by the step's
  title (``STEP_KINDS``), a running step's ``ended_at`` is None. A note (the progress note) is no step: it is the turn's body.
  A subtask is one step from its start to its end, in its own words (data contract v8, ``steps_of``). The words are plain text, not the
  trace's card escaping; a step whose model said what it is for (Claude's "<purpose> · <command>") is labelled by the purpose and carries
  the command in ``detail``, as does a step whose label had to be cut (data contract v18, ``step_row``).
- ``plan``: the checkpoint's ``steps`` ({title, state}, core/checkpoint.py ``checkpoint_steps``); once the turn has ended, a step left
  ``doing`` is ``todo`` (it was not done, and nothing does it now).
- ``usage`` {input, output, cache_read, total}, ``seconds``, ``speed``, ``context`` {used, limit}: as the cards show them (cards/facts.py
  ``usage_figures``, core/metrics.py ``run_seconds``). While the turn runs ``seconds`` moves in steps of ``RUNNING_STEP`` and ``speed`` is a
  whole number, so a quiet minute does not change the item's ``rev`` every second.
- ``notes``: the record's ``memory_notes`` as written by the memory feature ({kind, text, scope, entry_id}); none without the field.
- ``ran_with`` (data contract v27): the Harness, provider, model, budget, workspace and 敏感词脱敏 the turn ran with (``ran_with``).
- ``artifacts`` (data contract v32): the turn's 产物 as its answer card lists them, each by its file name only, with its cloud-space link
  and size once uploaded, why it could not be, or that it is going up (``artifacts_of``).
- ``failure`` (data contracts v4, v10, v33): why the turn did not succeed and what next (core/failure.py failure_view), with what the
  page needs to act as the task card's buttons do (``failure_of``): each button's words, how the page carries it out, and a pending
  automatic retry.
- ``handed_back`` (optional, data contract version unchanged): the grey status line for a finished member turn of an active project
  whose lead takes it on from the receipt, "已交回「专项名」负责人续推，无需你操作" (``handed_back``); turns the owner started
  directly (including T419 ``ask_lead`` turns), turns that left a question card waiting, failed/stopped turns, ordinary topics,
  paused/expired projects, and butler/lead turns have none.

A field is left out when nothing is known; the page draws what it gets. Nothing here reads more than the trace file and the checkpoint of
one turn, and never raises."""
from __future__ import annotations

import html
import re
import time
from pathlib import Path

from covey.app import auto_retry
from covey.app.answers import is_lead_answer
from covey.cards import facts
from covey.core import butler_opened, criteria, failure, progress as turn_progress, projects
from covey.core import revisits as revisits_core
from covey.core.butler import LEAD, LEAD_OFF, traits_of
from covey.core.checkpoint import artifact_key, artifact_paths, checkpoint_delivery, checkpoint_steps, read_checkpoint, shows_change, upload_ledger
from covey.core.jobs import find_job_record
from covey.core.look import WAITS
from covey.core.metrics import finite, run_seconds, timings_of
from covey.core.state import epoch_seconds, read_object
from covey.core.statuses import RUNNING
from covey.core.text import COMMAND_TITLES, command_core, command_purpose
from covey.core.trace import BRIDGE_NOTE, ToolTrace, finish_record_trace, is_system_note
from covey.core.trace_store import load_trace

STEPS_KEPT = 80
RUNNING_STEP = 10  # Seconds: the 用时 of a running turn moves by this much.
LABEL_CHARS = 80
CHECKPOINT_TITLE = "更新检查点"  # core/trace.py CHECKPOINT_STEP: a command that writes the task's checkpoint.
DETAIL_CHARS = 400
NOTE_KINDS = ("remembered", "voided", "undone", "skipped_ask", "reference")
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
SAID_BY = {"owner": "你说的", "owner_answer": "你说的", "owner_fix": "你说的", "lead": "它总结的"}
RESULT_WORDS = {"完成": "做完了", "失败": "失败了", "中断": "中断了", "已停止": "停住了"}


def step_kind(title) -> str:
    title = str(title or "")
    return STEP_KINDS.get(title) or ("think" if "思考" in title else "other")


def steps_of(snapshot) -> list:
    """The newest STEPS_KEPT steps of the snapshot's main task, oldest first.

    A subtask is one step (data contract v8): the ``agent-<id>`` step the trace keeps for it, with kind ``subagent``, the
    subtask's own words (``agent_words``) and its end from the agent's state; the ``分配子任务`` call that started it is left
    out, as it is the same subtask (one started in the background ends that call in a tenth of a second), not
    子任务：子任务 at 0 and 分配子任务：Agent at 0.1 s."""
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    steps = snapshot.get("steps")
    if not isinstance(steps, dict):
        return []
    agents = snapshot.get("agents") if isinstance(snapshot.get("agents"), dict) else {}
    ended = snapshot.get("ended_at") if isinstance(snapshot.get("ended_at"), (int, float)) else None
    order = [key for key in (snapshot.get("step_order") or list(steps)) if key in steps]
    out = []
    for key in order:
        step = steps[key]
        if not isinstance(step, dict) or ("agent-" + str(key)) in steps:
            continue
        agent = agents.get(str(key)[len("agent-"):]) if str(key).startswith("agent-") else None
        if isinstance(agent, dict):
            out.append(agent_step(key, step, agent, ended))
            continue
        if step.get("status") == "note":
            continue
        out.append(step_row(key, step))
    return out[-STEPS_KEPT:]


def plain_words(text) -> str:
    """Trace text (escaped for cards by core/text.py safe_text: HTML entities and Markdown backslashes) as plain words on one line."""
    return " ".join(html.unescape(re.sub(r"\\([`*_\[\]\\])", r"\1", str(text or ""))).split())


def step_row(key, step) -> dict:
    """One ordinary step (data contract v18): ``label`` is its title and what it is about, in plain text; ``detail``, only when there
    is more to it, is the command after the model's stated purpose or the whole of a label that was cut, so
    the page neither cuts a long label to its first words nor shows "&amp;" in the command."""
    title = "调用工具" if step.get("title") == "tool" else str(step.get("title") or "")
    words = plain_words(step.get("detail"))
    purpose, cut, command = words.partition(" · ")
    name, more = (purpose, command) if cut and purpose else (words, "")
    if not (cut and purpose) and words and (title in COMMAND_TITLES or title == CHECKPOINT_TITLE):
        # A command its model said nothing of in a field (Codex, an Antigravity call without its summary): a comment it began
        # with, else what it runs past its wrappers and setup lines (core/text.py), never "set -euo pipefail for v in
        # http_proxy…" (2026-11-24 T738); a checkpoint write by its title alone. The whole command is the detail.
        text = html.unescape(re.sub(r"\\([`*_\[\]\\])", r"\1", str(step.get("detail") or "")))
        said = command_purpose(text)
        name = said or ("" if title == CHECKPOINT_TITLE else " ".join(command_core(text).split()))
        more = words if name != words else ""
    label = f"{title}：{name}" if name else title
    if not more and len(label) > LABEL_CHARS:
        more = words
    status = STEP_STATES.get(step.get("status"), "done")
    row = {"id": str(key), "kind": step_kind(step.get("title")), "label": label[:LABEL_CHARS],
           "started_at": step.get("started") if isinstance(step.get("started"), (int, float)) else 0,
           "ended_at": None if status == "running" else step.get("ended") if isinstance(step.get("ended"), (int, float)) else None,
           "status": status}
    if more:
        row["detail"] = more[:DETAIL_CHARS]
    return row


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
    return checkpoint_steps(read_checkpoint(Path(path)))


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
        actual_model = snapshot.get("model")
        if isinstance(actual_model, str) and actual_model.strip():
            out["actual_model"] = actual_model.strip()[:120]
    return out


def ran_with(record, menu=None, redaction=False, topic=None, actual_model="") -> dict:
    """What the turn the job ``record`` made ran with, in the words the launch card names them (data contract v27 ``ran_with``, the
    answer's foot on the page): {harness, provider, model, actual_model?, effort, workspace, redaction}. ``menu`` is the launch card's model menu
    (app/launch_models.py available_models; {} or None: the model's own name, core/model_names.py, and no provider); ``redaction`` is the
    topic's 敏感词脱敏 now, as the record does not keep it; ``topic`` (topic.json) names the Harness and workspace of an older record that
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
    harnesses, providers, _ = tiers(menu, harness) if menu else ({}, {}, {})
    actual = str(actual_model or "").strip()[:120]
    out = {"harness": str(harnesses.get(harness) or harness), "provider": str(providers.get(entry.get("provider", ""), "")) if entry else "",
           "model": str(entry.get("display_name") or entry.get("label") or "") or model_name(model) or model,
           "actual_model": actual,
           "effort": str(record.get("effort") or ""), "workspace": str(record.get("workspace_name") or topic.get("workspace_name") or ""),
           "redaction": "on" if redaction else "off"}
    return {key: value for key, value in out.items() if value}


def artifacts_of(state, record, now=None) -> list:
    """The 产物 of the turn the job ``record`` made (data contract v32 ``artifacts``), the files its answer card lists
    (app/artifact_policy.py ``drive_paths``: configuration and credential paths left off) with what their cloud-space upload says
    (core/checkpoint.py ``upload_ledger``): {name} each, plus ``link`` and ``size`` once up, ``error`` when it could not go up,
    ``uploading`` while the upload is under way or, without a ledger, within UPLOAD_WAIT of the record's last change. A file's own name
    only: no local path goes to the page. [] without artifacts or when they cannot be read."""
    from covey.app.artifact_policy import drive_paths
    from covey.core.app_manifest import artifact_upload
    try:
        if not artifact_paths(record):
            return []
        paths = drive_paths(record)
        ledger = upload_ledger(state, record["key"]) if paths else {}
    except (OSError, ValueError, KeyError, TypeError):
        return []
    files, errors = ledger.get("files"), ledger.get("errors")
    files, errors = files if isinstance(files, dict) else {}, errors if isinstance(errors, dict) else {}
    now = time.time() if now is None else now
    going = ledger.get("status") == "uploading" or (
        not ledger and artifact_upload() and now - (epoch_seconds(record.get("updated_at")) or 0) < UPLOAD_WAIT
    )
    out = []
    home = Path.home().resolve()
    tmp_roots = (home, Path("/tmp").resolve(), Path("/private/tmp").resolve())
    for raw in paths:
        key = artifact_key(raw)
        up = files.get(key) if isinstance(files.get(key), dict) else {}
        # A file up without its own link (lark-cli found none, app/artifacts.py) opens the task's folder it is in.
        link = str(up.get("url") or (up and ledger.get("folder_url")) or "")
        item = {"name": str(up.get("name") or Path(raw).name or raw)[:NAME_CHARS]}
        try:
            lp = Path(raw).expanduser().resolve()
            if lp.is_file() and any(lp == root or root in lp.parents for root in tmp_roots):
                item["path"] = str(lp)
                if "size" not in item:
                    item["size"] = lp.stat().st_size
        except OSError:
            pass
        if link.startswith("https://"):
            item["link"] = link
            if type(up.get("size")) is int:
                item["size"] = up["size"]
        elif str(errors.get(key) or "").strip():
            item["error"] = " ".join(str(errors[key]).split())[:ERROR_CHARS]
        elif going:
            item["uploading"] = True
        out.append(item)
    return out


def review_page_of(state, record, now=None) -> dict | None:
    """The 1-minute delivery review HTML page of job ``record``, sanitized for web_sync; None when absent."""
    if not isinstance(record, dict):
        return None
    page = record.get("delivery_page") if isinstance(record.get("delivery_page"), dict) else {}
    raw_path = str(record.get("delivery_page_path") or page.get("path") or "").strip()
    if not raw_path and not page:
        return None
    name = str(page.get("name") or (Path(raw_path).name if raw_path else "") or "1分钟交付核对.html")[:NAME_CHARS]
    out = {"name": name, "kind": "delivery"}
    if raw_path:
        try:
            lp = Path(raw_path).expanduser().resolve()
            roots = (Path.home().resolve(), Path("/tmp").resolve(), Path("/private/tmp").resolve())
            if lp.is_file() and any(lp == root or root in lp.parents for root in roots):
                out["path"] = str(lp)
                out["size"] = lp.stat().st_size
        except OSError:
            pass
    link = str(page.get("url") or "").strip()
    if not link.startswith("https://") and raw_path and record.get("key"):
        try:
            ledger = upload_ledger(state, record["key"])
            up = (ledger.get("files") or {}).get(artifact_key(raw_path))
            if isinstance(up, dict):
                link = str(up.get("url") or ledger.get("folder_url") or "")
        except (OSError, ValueError, KeyError, TypeError):
            link = ""
    if link.startswith("https://"):
        out["link"] = link[:2000]
    if "size" not in out and type(page.get("size")) is int and page["size"] >= 0:
        out["size"] = page["size"]
    return out if ("path" in out or "link" in out) else None


def _has_open_trace(snapshot: dict) -> bool:
    """Whether ``snapshot`` (or any nested child trace) still lacks ``ended_at`` or has live steps/agents."""
    stack = [snapshot]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        if node.get("ended_at") is None:
            return True
        steps = node.get("steps")
        if isinstance(steps, dict) and any(isinstance(s, dict) and s.get("status") == "running" for s in steps.values()):
            return True
        agents = node.get("agents")
        if isinstance(agents, dict) and any(
            isinstance(a, dict) and a.get("status") in ("running", "pendingInit") for a in agents.values()
        ):
            return True
        children = node.get("children")
        if isinstance(children, dict):
            stack.extend(children.values())
    return False


def _closed_snapshot(snapshot: dict, record: dict | None) -> dict:
    """Close residual running steps/agents in an ended turn's historical trace without touching disk."""
    if not isinstance(snapshot, dict) or not snapshot:
        return snapshot if isinstance(snapshot, dict) else {}
    status = str((record or {}).get("status") or "")
    if status in RUNNING:
        return snapshot
    if not _has_open_trace(snapshot):
        return snapshot
    return finish_record_trace(ToolTrace.restore(snapshot), record or {}).snapshot()


def ended_figures(state, record) -> dict:
    """``figures`` of the ended turn the job ``record`` made, its trace read from disk; {} when it cannot be read."""
    try:
        snapshot = _closed_snapshot(load_trace(Path(state), record) or {}, record)
        return figures(record, snapshot, False, time.time())
    except (OSError, ValueError, KeyError, TypeError):
        return {}


# How the page carries out each next step (data contract v33): RECOVER is its ``recover`` operation (app/web_ops.py: the task card's
# own click), SWITCH its own 换配置 (the ``switch`` operation over the topic's ``config``; a project's lead's too since v36), FEISHU
# what only Feishu does (换个模型 of the butler, whose model is on the 设置 card).
RECOVER, SWITCH, FEISHU = "recover", "switch", "feishu"
STOP_AUTO_RETRY = "stop_auto_retry"  # 停止自动重试, the ``recover`` action that cancels a pending automatic retry.


def failure_of(record, state_dir=None) -> dict | None:
    """The ``failure`` of the turn the job ``record`` made (core/failure.py failure_view: ``title``, ``detail``, ``actions``), or None
    when it succeeded, waits, runs or the owner stopped it; with ``labels`` (each action's button as the task card says it: continue is
    检查并继续 or 重新投递结果, retry 现在重试), ``how`` (``RECOVER``, ``SWITCH`` or ``FEISHU`` for each action) and, while an automatic
    retry is scheduled, ``auto_retry`` {state, at, attempt, total, kind, now}: ``now`` is the action that runs it at once as the card's
    button does (the scheduled one is then dropped, never both), ``total`` None for a ladder that starts over after progress. No ``now``
    argument: what is pushed does not change by the minute (the page counts down from ``at``)."""
    view = failure.failure_view(record)
    if view is None:
        return None
    actions = list(view["actions"])
    seat = traits_of(record)
    switch = SWITCH if seat.switch_config or seat in (LEAD, LEAD_OFF) else FEISHU
    how = {name: switch if name == failure.SWITCH_MODEL else RECOVER for name in actions}
    labels = {name: failure.label(record, name) for name in actions}
    out = {**view, "labels": labels, "how": how}
    if auto_retry.pending(record):
        kind = auto_retry.kind_of(record)
        now = failure.RETRY if failure.RETRY in actions else failure.CONTINUE
        at, attempt = record.get("auto_retry_at"), record.get("auto_retry_attempt")
        out["auto_retry"] = {"state": "pending",
                             "at": round(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
                             "attempt": attempt if isinstance(attempt, int) and not isinstance(attempt, bool) else None,
                             "total": auto_retry.retry_total(kind, state_dir=state_dir), "kind": kind, "now": now}
        labels.setdefault(now, failure.LABELS[failure.RETRY] if now == failure.RETRY else failure.label(record, now))
        labels[STOP_AUTO_RETRY] = "停止自动重试"
        how.setdefault(now, RECOVER)
        how[STOP_AUTO_RETRY] = RECOVER
    return out


def notes_of(record) -> list:
    rows = (record or {}).get("memory_notes")
    out = []
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, dict) and row.get("kind") in NOTE_KINDS and str(row.get("text") or "").strip():
            out.append({"kind": row["kind"], "text": str(row["text"])[:300], "scope": str(row.get("scope") or "")[:40],
                        "entry_id": str(row.get("entry_id") or "")[:40]})
    return out[-NOTES_KEPT:]


_UNSET = object()


def live_activity(record, snapshot=None, now=None, *, has_steps: bool | None = None, last_activity_at=_UNSET) -> dict:
    """Real model-output and execution-activity signals for a running turn.

    Reads the job record's ``timings.first_output``, ``last_activity_at``,
    ``tool_step_count`` and the trace ``snapshot`` (excluding note-only / system-note
    entries, never trusting ``snapshot.total`` which includes ``ToolTrace.note``)
    so the web UI can distinguish genuine pre-first-output waits from active
    generation or sync lag.
    """
    record = record if isinstance(record, dict) else {}
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    out: dict = {}
    raw_first = timings_of(record).get("first_output")
    first_at = float(raw_first) if finite(raw_first) and float(raw_first) > 0 else None
    if first_at is not None:
        out["first_output"] = int(first_at)

    step_found = bool(has_steps) if has_steps is not None else False
    if not step_found:
        raw_steps = snapshot.get("steps")
        has_snapshot_steps = isinstance(raw_steps, dict) and bool(raw_steps)
        if isinstance(snapshot.get("agents"), dict) and any(
            isinstance(agent, dict) for agent in snapshot["agents"].values()
        ):
            step_found = True
        elif has_snapshot_steps:
            step_found = any(
                isinstance(step, dict)
                and step.get("status") != "note"
                and step.get("title") != BRIDGE_NOTE
                and not is_system_note(step)
                for step in raw_steps.values()
            )
        else:
            rec_steps = record.get("tool_step_count")
            if isinstance(rec_steps, int) and not isinstance(rec_steps, bool) and rec_steps > 0:
                step_found = True
    if step_found:
        out["has_steps"] = True

    if last_activity_at is _UNSET:
        at, _ = turn_progress.record_activity(record)
        if snapshot:
            trace_at, _ = turn_progress.newest_activity(snapshot, now)
            if trace_at is not None and (at is None or trace_at > at):
                at = trace_at
    else:
        at = float(last_activity_at) if finite(last_activity_at) and float(last_activity_at) > 0 else None
    if first_at is not None and (at is None or first_at > at):
        at = first_at
    if at is not None and finite(at) and at > 0:
        out["last_activity_at"] = int(at)
    return out


def extras(state, record, running, now=None, snapshot=None, *, activity: dict | None = None) -> dict:
    """The optional fields of the turn the job ``record`` made (its trace read from disk, unless the caller has ``snapshot``)."""
    now = time.time() if now is None else now
    try:
        snapshot = load_trace(Path(state), record) or {} if snapshot is None else snapshot
    except (OSError, ValueError, KeyError, TypeError):
        snapshot = {}
    if not running:
        try:
            snapshot = _closed_snapshot(snapshot, record)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    out = {}
    try:
        steps, plan = steps_of(snapshot), plan_of(record)
        rec_steps = record.get("tool_step_count") if isinstance(record, dict) else None
        rec_count = rec_steps if isinstance(rec_steps, int) and not isinstance(rec_steps, bool) and rec_steps > 0 else 0
        has_snapshot_steps = isinstance(snapshot.get("steps"), dict) and bool(snapshot["steps"])
        if steps:
            out["steps"] = steps
        elif running and rec_count > 0 and not has_snapshot_steps:
            out["total_steps"] = rec_count
        if running:
            if activity is not None:
                out.update(activity)
                if "steps" in out or "total_steps" in out:
                    out["has_steps"] = True
            else:
                known_steps = True if ("steps" in out or "total_steps" in out) else None
                out.update(live_activity(record, snapshot, now, has_steps=known_steps))
        if plan and not running and record.get("status") not in WAITS:
            # The turn has ended: a step its checkpoint left ``doing`` was not done, and nothing does it now.
            plan = [{**step, "state": "todo"} if step.get("state") == "doing" else step for step in plan]
        if plan:
            out["plan"] = plan
        out.update(figures(record, snapshot, running, now))
        notes = notes_of(record)
        if notes:
            out["notes"] = notes
        if not running and record.get("status") not in WAITS:
            out.update(checked(state, record))
    except (OSError, ValueError, KeyError, TypeError):
        return out
    return out


def checked(state, record) -> dict:
    """What an ended turn's checkpoint says of its topic's 完成标准 and of what it delivered (data contract v34), as its answer
    card has it: ``criteria`` [{item, state, evidence}] for each of the topic's criteria (core/criteria.py, the state its
    checkpoint marked, 没查 for one it did not; without criteria on the topic, the checkpoint's own marks), ``delivery``
    {commit, deployed, verified} (core/checkpoint.py checkpoint_delivery) when the card shows 改动 (``shows_change``: a commit,
    or files changed and a delivery written). Neither when there is nothing to say."""
    path = str(record.get("checkpoint_path") or "")
    cp = read_checkpoint(Path(path)) if path else {}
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


def said_by(source) -> str:
    return SAID_BY.get(str(source or ""), "")


def handed_words(project: str) -> str:
    """The grey status line at the bottom of a project member's finished answer turn on the web page."""
    name = str(project or "").strip()
    return f"已交回「{name}」负责人续推，无需你操作" if name else "已交回当前专项负责人续推，无需你操作"


def _origin_record(state: Path, record: dict) -> dict:
    """The job record that started ``record``'s automatic or policy retry chain (up to 8 hops)."""
    cur = record
    seen = set()
    for _ in range(8):
        key = str(cur.get("retry_of") or "")
        if not key or key in seen:
            break
        seen.add(key)
        prev = find_job_record(state, key)
        if not prev:
            break
        cur = prev
    return cur


def _is_handed_source(state: Path, record: dict, chat_id: str, *, allow_owner_answer: bool = True) -> bool:
    """Whether ``record`` (a member topic's turn) is one its project's lead takes on from the receipt without the owner
    having started it directly: a lead hand-on (``main-`` whose sender is a lead topic), a lead-answered continuation
    (non-steward ``answer-``), a revisit wake-up, or (one hop back) the owner's answer to a question asked by one of those."""
    if not isinstance(record, dict):
        return False
    origin = _origin_record(state, record)
    mid = str(origin.get("message_id") or origin.get("key") or "")
    if not mid:
        return False
    if revisits_core.is_revisit(mid):
        return True
    if butler_opened.handed_on(mid):
        token = mid[len(butler_opened.HANDED):]
        if not token or "/" in token or token.startswith("."):
            return False
        opened = butler_opened.by_token(state, token)
        sender_key = str((opened or {}).get("job_key") or "")
        sender = find_job_record(state, sender_key) if sender_key else None
        return bool(sender and projects.is_lead_topic(state, str(sender.get("topic_id") or ""),
                                                      str(sender.get("chat_id") or chat_id)))
    if mid.startswith("answer-"):
        token = mid[len("answer-"):]
        if not token or "/" in token or token.startswith("."):
            return False
        qrec = read_object(state / "questions" / (token + ".json"))
        if not qrec:
            return False
        if is_lead_answer(qrec):
            return True
        if allow_owner_answer:
            asked = find_job_record(state, str(qrec.get("job_key") or ""))
            if asked:
                return _is_handed_source(state, asked, chat_id, allow_owner_answer=False)
        return False
    return False


def handed_to(state, record) -> dict:
    """The active project record whose lead takes ``record``'s finished member turn on from its receipt; {} otherwise."""
    if not isinstance(record, dict) or record.get("status") != "done":
        return {}
    state_path = Path(state)
    topic_id = str(record.get("topic_id") or "")
    chat_id = str(record.get("chat_id") or "")
    project = projects.active_member(state_path, topic_id, chat_id)
    if not project:
        return {}
    return project if _is_handed_source(state_path, record, chat_id) else {}


def handed_back(state, record) -> str:
    """``handed_back`` of the answer turn the job ``record`` made (``handed_to`` -> ``handed_words``), '' for none."""
    try:
        project = handed_to(state, record)
        return handed_words(project.get("name", "")) if project else ""
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def event_words(text) -> str:
    """A ``thread_end`` receipt ("T34 的任务 #5 完成：…") as the page's grey line ("T34 做完了"); '' for a text it cannot read."""
    head = str(text or "").split("：", 1)[0].split()
    if len(head) >= 4 and head[1] == "的任务" and head[3] in RESULT_WORDS:
        return f"{head[0]} {RESULT_WORDS[head[3]]}"
    return ""
