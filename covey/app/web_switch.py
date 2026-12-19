"""网页换配置 (docs/web.md, COVEY_WEB=1; data contract v21 ``config`` and ``switch``): a topic's configuration as the page's chat box shows it
(``config``), and the page's ``switch`` that changes it as 🔁 换配置's 确认更换 does (``switch``).

- ``config``: what a topic runs with, in the words of the ``launch`` block (app/web_launch.py catalog): the model's menu key (a topic bound to a
  budget preset is that model with the preset's budget, as the 换配置 card preselects it, app/preselection.py switch_selection), its budget, work
  mode, workspace, run mode and 敏感词脱敏. Read from topic.json alone, so a push does not ask anything else.
- ``switch``: the page's choices checked as 开始任务 checks a model (app/web_launch.py model_choice); a place (workspace, run mode) other than the
  topic's checked as the switch card checks it, but a worktree the Bridge would have to make now is left to the card (minutes on the NAS, which
  the inbox thread does not wait); then the rebind of the switch card (app/binding.py switch_topic: refused while a task is queued or runs, and
  for nothing changed). The model's choice is kept in the chat's usage as the card keeps it, and the topic's thread in Feishu gets the
  card's 已换配置 words, so Feishu shows the switch the page made. The receipt says from what to what.
- A project's lead (data contract v36): its ``config`` is pushed too, and ``switch`` changes it as the 专项卡's 换配置 does
  (app/harness_switch.py): only a model a lead can run on (app/lead_harness.py ``can_lead``), its workspace and run mode as they
  are; the 已换配置 words go as a reply to the 专项卡.
"""
from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

from covey.core.redaction import TOPIC_KEY as REDACTION_KEY

WORKTREE_ON_CARD = "新建独立 worktree 要在飞书的换配置卡上做"
LEAD_PLACE = "负责人的工作区和运行方式不能换：只能换 Harness、模型、思考预算和脱敏"
BUTLER_CANNOT = "管家只能用能接 Bridge 工具的模型（和负责人能选的一样）"
BUTLER_PLACE = "管家的配置在这里只能换 Harness、模型和思考预算（工作区请到设置页改）"


def _worktree_prefix() -> str:
    from covey.core.workspaces import worktree_root
    return str(worktree_root()).rstrip("/") + "/"


def run_mode(workdir, prefix=None) -> str:
    """"worktree" for a topic in a Bridge worktree, else "direct" (app/binding.py run_mode_of without resolving the path, which a push
    must not wait on)."""
    workdir = str(workdir or "")
    return "worktree" if workdir.startswith(prefix or _worktree_prefix()) else "direct"


def topic_config(topic, choices=None, prefix=None):
    """The data contract v21 ``config`` of a topic's record (topic.json); None without a Harness. ``choices``: the menu (available_models),
    to find a budget preset's model; None or {}: the topic's own model and budget as they are."""
    from covey.core.menu_choice import preset_choice
    harness = str(topic.get("harness_id") or "")
    if not harness:
        return None
    model = str(topic.get("model") or "")
    saved_effort = str(topic.get("effort") or "")
    direct_key = f"{harness}:{model}"
    if choices and direct_key in choices and saved_effort:
        key, budget = direct_key, saved_effort
    else:
        key, budget = preset_choice(choices or {}, harness, model) or (direct_key, saved_effort)
    return {"model": key, "effort": budget, "work_mode": str(topic.get("work_mode") or ""),
            "workspace": str(topic.get("workspace_name") or ""), "run_mode": run_mode(topic.get("workdir"), prefix),
            "redaction": "on" if topic.get(REDACTION_KEY) is True else "off"}


def butler_binding(state_dir, apps, topic=None, choices=None) -> dict:
    """The butler's topic.json fields overlaid with main-thread.json's effective Harness/model/effort/redaction,
    so the butler page header and ConfigBar always stay in sync with settings even while a turn is running."""
    from covey.app import butler_harness
    from covey.core import butler_settings
    from covey.core.menu_choice import default_entry, explicit, models_of

    base = dict(topic or {})
    now = butler_harness.effective(state_dir, apps) if apps else {}
    if now:
        harness = str(now.get("harness") or "")
        model = str(now.get("model") or "")
        effort = str(now.get("effort") or "")
        if not model and choices:
            entry = default_entry(choices, harness)
            if entry is not None:
                model = str(entry.get("model") or "")
            if not model:
                listed = models_of(explicit(choices), harness)
                if listed:
                    model = next(iter(listed))
        base["harness_id"] = harness
        base["model"] = model
        base["effort"] = effort
        base["work_mode"] = ""
        if now.get("redaction"):
            base[REDACTION_KEY] = True
        else:
            base.pop(REDACTION_KEY, None)
        if not base.get("workspace_name"):
            app = apps.get(harness) if isinstance(apps, dict) else None
            if app is not None and getattr(app, "harness", None) is not None:
                try:
                    space, workdir = butler_harness.workspace_of(
                        state_dir, app.harness.context.default_workdir, butler_settings.load(state_dir),
                    )
                    base["workspace_name"] = space
                    if not base.get("workdir"):
                        base["workdir"] = workdir
                except (OSError, ValueError, KeyError):
                    pass
    return base


def butler_config(state_dir, apps, topic=None, choices=None, prefix=None):
    """The butler page's ``config`` object derived from main-thread.json (single source of truth with settings)."""
    from covey.core.menu_choice import plain_budget

    bound = butler_binding(state_dir, apps, topic=topic, choices=choices)
    cfg = topic_config(bound, choices, prefix=prefix)
    if cfg and choices:
        entry = choices.get(cfg["model"])
        if entry:
            cfg["effort"] = plain_budget(entry, cfg.get("effort") or "")
    return cfg


def switch_butler(env, op_id, chat, payload) -> str:
    """Switch the butler's Harness/model/effort from the web butler page, writing only the butler fields of
    main-thread.json (never touching steward/lead sections) and syncing idle butler root/track topic.json files."""
    from covey.app import butler_harness
    from covey.app.launch_models import available_models, run_choice
    from covey.app.web_launch import base_app, model_choice
    from covey.core import butler as contract, butler_settings, butler_tracks
    from covey.core.menu_choice import plain_budget
    from covey.core.state import Unreadable
    from covey.core.topics import load_topic

    state = Path(env.state_dir)
    apps = getattr(getattr(env, "topics", None), "apps", None) or {}
    _, base = base_app(env)
    root = contract.butler_topic_id(chat)
    try:
        topic = load_topic(state, root)
    except (OSError, ValueError):
        topic = {}
    ctx = SimpleNamespace(
        state_dir=state,
        profile=env.profile,
        default_workdir=base.default_workdir,
        workdir=str(topic.get("workdir") or ""),
    )
    choices = available_models(env.topics, ctx)
    current = butler_config(state, apps, topic, choices) or {}
    harness, key, choice, budget, _mode, _redaction = model_choice(env, ctx, payload)
    if not choice.get("bridge_tools") or not butler_harness.takes_tools(apps.get(harness)):
        raise ValueError(BUTLER_CANNOT)
    req_workspace = str(payload.get("workspace") or "").strip()
    req_run_mode = str(payload.get("run_mode") or "").strip()
    if current and (
        (req_workspace and current.get("workspace") and req_workspace != current["workspace"])
        or (req_run_mode and current.get("run_mode") and req_run_mode != current["run_mode"])
    ):
        raise ValueError(BUTLER_PLACE)
    old_settings = butler_settings.load(state)
    if old_settings.redaction and not choice.get("redaction"):
        raise ValueError("管家当前开着敏感词脱敏，这个模型不支持脱敏，请先到设置页关掉脱敏再切")
    shown_budget = plain_budget(choice, budget)
    if current and (key, shown_budget) == (current.get("model"), current.get("effort")):
        raise ValueError("配置没有变化")
    model, effort = run_choice(choice, shown_budget)
    old_harness = butler_harness.name_of(old_settings, apps)
    saved_harness = "" if harness == contract.HARNESS else harness
    try:
        butler_settings.update(state, harness=saved_harness, model=model, effort=effort)
    except Unreadable:
        raise ValueError(butler_settings.UNREADABLE) from None
    butler_harness.sync_topic_binding(state, apps, chat, runtime=env.runtime)
    label = str(choice.get("label") or f"{harness} · {model or '默认模型'}")
    budget_note = f" · 思考 {shown_budget}" if shown_budget and shown_budget != "default" else ""
    jobs = getattr(env.runtime, "jobs", None)
    busy = any(
        (jobs is not None and jobs.in_topic(tid)) or butler_harness.waits(state, tid, chat)
        for tid in butler_tracks.family_ids(chat)
    )
    if old_harness != harness:
        if busy:
            return f"已换配置：{label}{budget_note}（已同步到设置页，当前轮结束后由新会话接着做）"
        return f"已换配置：{label}{budget_note}（已同步到设置页，管家下一轮起由新会话接着做）"
    return f"已换配置：{label}{budget_note}（已同步到设置页，管家下一轮起生效）"


def _label(app, choices, key, topic) -> str:
    entry = choices.get(key) or {}
    return str(entry.get("label") or f"{app.spec.title} · {topic.get('model') or '默认模型'}")


def _place(env, ctx, chat, current, workspace, mode, harness, choice):
    """None for where the topic runs now, else {workspace, workdir, run_mode, branch}; ValueError for one the page may not choose."""
    from covey.app.launch import check_execution_target
    from covey.app.web_launch import workspace_config
    from covey.core import devices
    from covey.core.workspaces import RUN_MODES, resolve_binding
    if mode not in RUN_MODES:
        raise ValueError("运行方式只能是原目录或独立 worktree")
    if (workspace, mode) == (current["workspace"], current["run_mode"]):
        return None
    if mode == "worktree":
        raise ValueError(WORKTREE_ON_CARD)
    config, _, _ = workspace_config(env, ctx, chat)
    if workspace not in config["workspaces"]:
        raise ValueError(f"没有登记工作区「{workspace}」，请重新选")
    name, binding = resolve_binding(Path(ctx.state_dir), ctx.default_workdir, workspace)
    check_execution_target(binding.value, harness, "direct")
    if binding.device:
        if not env.runtime.access.allows_device(chat, binding.device):
            raise ValueError(f"设备 {binding.device} 不允许在这个聊天里使用")
        refused = devices.undeclared_refusal(binding.device, harness, choice.get("title") or harness)
        if refused:
            raise ValueError(refused.replace("任务尚未启动", "话题配置没有改变"))
        return {"workspace": name, "workdir": binding.value, "run_mode": "direct", "branch": ""}
    return {"workspace": name, "workdir": str(binding.workdir), "run_mode": "direct", "branch": ""}


def _receipt(apps, before, after, redaction, was, lead=False) -> str:
    from covey.core.model_names import model_name

    def named(side):
        app = apps.get(side["harness_id"])
        title = app.spec.title if app is not None else side["harness_id"]
        return " · ".join(part for part in (title, model_name(side.get("model")) or side.get("model") or "默认模型") if part)
    parts = []
    if [before[k] for k in ("harness_id", "model", "effort", "work_mode")] != [after[k] for k in ("harness_id", "model", "effort", "work_mode")]:
        parts.append(f"{named(before)} → {named(after)}" + (f" · 思考 {after['effort']}" if after.get("effort") else ""))
    if (before.get("workspace"), before.get("run_mode")) != (after.get("workspace"), after.get("run_mode")):
        parts.append(f"工作区 {before.get('workspace') or '?'} → {after.get('workspace') or '?'}")
    if redaction != was:
        parts.append("脱敏 " + ("关 → 开" if redaction else "开 → 关"))
    return "已换配置：" + "；".join(parts or ["已更新"]) + ("，负责人下一轮起由新会话接着做" if lead else "，下一句话起由新会话接着做")


def switch(env, op_id, chat, topic_id, payload) -> str:
    """Change the topic's configuration (see the module's docstring); the receipt the page shows. ValueError says why nothing changed."""
    from covey.app import lead_harness, model_usage
    from covey.app.binding import busy_reason, switch_topic
    from covey.app.harness_switch import done_text
    from covey.app.launch_models import available_models, run_choice
    from covey.app.web_launch import base_app, model_choice
    from covey.core import devices
    from covey.core.menu_choice import chosen_work_mode
    from covey.core.topics import topic_label
    state = Path(env.state_dir)
    lead = lead_harness.target(env.topics, state, str(topic_id or ""), chat, allow_alias=True)  # A project's lead (v36), else None.
    found = lead[:3] if lead else env.topics.target(state, str(topic_id or ""), chat)
    if found is None:
        raise ValueError("这个话题不认识，或不在你的私聊里，或已经结束")
    app, target, topic = found
    _, base = base_app(env)
    ctx = SimpleNamespace(
        state_dir=state, profile=env.profile, default_workdir=base.default_workdir,
        workdir=str(topic.get("workdir") or ""),
    )
    choices = available_models(env.topics, ctx)
    current = topic_config(topic, choices)
    harness, key, choice, budget, mode, redaction = model_choice(env, ctx, payload)
    workspace = str(payload.get("workspace") or current["workspace"])
    if lead:
        if (workspace, str(payload.get("run_mode") or current["run_mode"])) != (current["workspace"], current["run_mode"]):
            raise ValueError(LEAD_PLACE)
        if not lead_harness.can_lead(choice):
            raise ValueError(lead_harness.CANNOT_LEAD)
        place = None
    else:
        place = _place(env, ctx, chat, current, workspace, str(payload.get("run_mode") or current["run_mode"]), harness, choice)
    if (key, budget, mode, redaction, place) == (current["model"], current["effort"], current["work_mode"],
                                                 current["redaction"] == "on", None):
        raise ValueError("配置没有变化")
    reason = busy_reason(env.topics, target, chat, action="换配置")
    if reason:
        raise ValueError(reason.replace("在任务卡上停止", "停止"))
    if key == current["model"] and budget == current["effort"]:
        model, effort = str(topic.get("model") or ""), str(topic.get("effort") or "")  # The topic's own, untouched (a preset, a default).
    else:
        model, effort = run_choice(choice, budget)
    work_mode = chosen_work_mode(choice, mode)
    where = place["workdir"] if place else str(topic.get("workdir") or "")
    if place is None:
        from covey.app.launch import check_execution_target
        check_execution_target(where, harness, current["run_mode"])
    if place is None and devices.is_device_value(where):  # A place chosen now was checked in _place.
        refused = devices.undeclared_refusal(where.split(":", 1)[0], harness, choice.get("title") or harness)
        if refused:
            raise ValueError(refused.replace("任务尚未启动", "话题配置没有改变"))
    was = topic.get(REDACTION_KEY) is True
    form = {"harness_id": topic["harness_id"], "binding_revision": topic.get("binding_revision", 1), "job_id": None}
    record = {"topic": topic_label(state, target.topic_id), "workspace": current["workspace"],
              "current": {"label": _label(app, choices, current["model"], topic), "work_mode": current["work_mode"],
                          "workspace": current["workspace"], "run_mode": current["run_mode"], "workdir": str(topic.get("workdir") or "")},
              **({"lead": lead_harness.named(lead[3])} if lead else {})}
    switched = switch_topic(env.topics, target, chat, form, harness, model, effort, work_mode, place=place, redaction=redaction)
    if switched is not None:
        if lead:
            from covey.app import project_loop

            project_loop.resume_lead_wakes(state, lead[3]["id"])
        try:
            model_usage.record(state, chat, key, budget, work_mode, "switch", form="web-" + str(op_id))
        except OSError as exc:
            env.runtime.log(f"model usage save failed: {type(exc).__name__}; the switch is done")
    text = done_text(record, choice, effort, work_mode, place, redaction, was, switched)
    from covey.core import placement, projects
    now = env.topics.apps.get(harness, app)
    has_card = bool(projects.card_message(lead[3])) if lead else True
    if not placement.feishu_quiet() and has_card:
        def _notify_feishu() -> None:
            try:  # Feishu's thread says it too; run asynchronously so the web ack returns immediately.
                now.messenger.reply(target, chat, text, now.key("switch-web", str(op_id)), voice=now.voice)
            except Exception as exc:  # noqa: BLE001 - the page already has its receipt
                env.runtime.log(f"web switch note not sent topic={str(topic_id)[:12]}: {type(exc).__name__}")

        t = threading.Thread(target=_notify_feishu, name=f"switch-note-{str(op_id)[:8]}", daemon=True)
        t.start()
        t.join(timeout=0.02)
    if switched is None:
        return "已打开脱敏，会话不变" if redaction else "已关闭脱敏，会话不变"
    return _receipt(env.topics.apps, *switched, redaction, was, lead=bool(lead))


# -- Running project lead two-mode switch (UI-B4′: next_turn / stop_and_switch) -------------------------------------------
FORCE_SWITCH_WAIT = 2.5  # Brief wait for existing stop -> settle state machine before returning pending.
FORCE_SWITCH_POLL = 0.05


def _prepare_lead_switch(env, op_id, chat: str, topic_id: str, payload: dict, *, mode: str):
    """Validate and resolve a running-lead switch payload through the exact same checks as ``switch``."""
    import time
    from covey.app import binding, lead_harness, web_launch
    from covey.app.launch_models import available_models, run_choice
    from covey.core import devices
    from covey.core.menu_choice import chosen_work_mode

    state = Path(env.state_dir)
    lead = lead_harness.target(env.topics, state, str(topic_id or ""), chat, allow_alias=True)
    if lead is None:
        raise ValueError("这个话题不是专项负责人，不能使用运行中切换")
    app, target, topic, project = lead
    _, base = web_launch.base_app(env)
    ctx = SimpleNamespace(
        state_dir=state, profile=env.profile, default_workdir=base.default_workdir,
        workdir=str(topic.get("workdir") or ""),
    )
    choices = available_models(env.topics, ctx)
    current = topic_config(topic, choices)
    if current is None:
        raise ValueError("负责人当前配置读不到")
    harness, key, choice, budget, work_mode_raw, redaction = web_launch.model_choice(env, ctx, payload)
    workspace = str(payload.get("workspace") or current["workspace"])
    req_run_mode = str(payload.get("run_mode") or current["run_mode"])
    if (workspace, req_run_mode) != (current["workspace"], current["run_mode"]):
        raise ValueError(LEAD_PLACE)
    if not lead_harness.can_lead(choice):
        raise ValueError(lead_harness.CANNOT_LEAD)
    where = str(topic.get("workdir") or "")
    if devices.is_device_value(where):
        refused = devices.undeclared_refusal(where.split(":", 1)[0], harness, choice.get("title") or harness)
        if refused:
            raise ValueError(refused.replace("任务尚未启动", "话题配置没有改变"))
    if key == current["model"] and budget == current["effort"]:
        model, effort = str(topic.get("model") or ""), str(topic.get("effort") or "")
    else:
        model, effort = run_choice(choice, budget)
    work_mode = chosen_work_mode(choice, work_mode_raw)
    unchanged = (key, budget, work_mode_raw, redaction) == (
        current["model"], current["effort"], current["work_mode"], current["redaction"] == "on"
    )
    existing = binding.pending_switch_view(topic)
    if unchanged:
        if existing is not None:
            binding.clear_pending_lead_switch(target)
            binding.resume_lead_wakes_if_paused(state, str(project.get("id") or ""))
            return ("cleared", app, target, topic, project, None)
        raise ValueError("配置没有变化")
    label = str(choice.get("label") or f"{harness} · {model or '默认模型'}")
    entry = {
        "mode": mode,
        "force": mode == "stop_and_switch",
        "harness_id": harness,
        "model": model,
        "effort": effort,
        "work_mode": work_mode,
        "key": key,
        "budget": budget,
        "redaction": bool(redaction),
        "label": label,
        "at": time.time(),
        "op_id": str(op_id or ""),
        "chat_id": str(chat or ""),
        "project_id": str(project.get("id") or ""),
    }
    return ("ready", app, target, topic, project, entry)


def lead_switch_next_turn(env, op_id, chat: str, topic_id: str, payload: dict) -> str:
    """Lead running switch mode 1 (下一轮生效): record ``pending_switch`` without interrupting the active turn;
    if the lead is already idle, switch immediately through ``switch``."""
    from covey.app import binding

    status, _, target, _, _, entry = _prepare_lead_switch(env, op_id, chat, topic_id, payload, mode="next_turn")
    if status == "cleared":
        return "已取消待切换，负责人继续使用当前配置"
    state = Path(env.state_dir)
    if not binding.active_task(env.topics, state, target.topic_id):
        binding.clear_pending_lead_switch(target)
        return switch(env, op_id, chat, topic_id, payload)
    if not binding.save_pending_lead_switch(target, entry):
        raise ValueError("负责人配置暂时无法保存待切换，请稍后重试")
    env.runtime.log(f"lead pending switch (next_turn) topic={target.topic_id[:12]} -> {entry['key']}")
    return f"已预约下一轮切换至 {entry['label']}（当前轮继续执行，结束后自动生效）"


def lead_stop_and_switch(env, op_id, chat: str, topic_id: str, payload: dict, stop_fn) -> str:
    """Lead running switch mode 2 (停止本轮并切换): strictly Stop (existing ``stop_fn``) -> Settle -> Switch
    (existing ``binding.switch_topic``). Never kills subprocesses directly and never cancels a job owned by an
    external task runner locally."""
    import time
    from covey.app import binding, runner_ipc
    from covey.app.runtime import job_stage, supplement_target_of
    from covey.core.jobs import JOB_STOP_ACTION_KIND, find_job_record, job_key

    status, app, target, _, _, entry = _prepare_lead_switch(env, op_id, chat, topic_id, payload, mode="stop_and_switch")
    if status == "cleared":
        return "已取消待切换，负责人继续使用当前配置"
    state = Path(env.state_dir)
    if not binding.active_task(env.topics, state, target.topic_id):
        binding.clear_pending_lead_switch(target)
        return switch(env, op_id, chat, topic_id, payload)
    # Persist pending intent first so ProjectLoop does not re-wake the lead while stopping.
    if not binding.save_pending_lead_switch(target, entry):
        raise ValueError("负责人配置暂时无法保存待切换，请稍后重试")
    # Identify the primary active job handled by stop_fn before issuing stop, so cross-process task-runner proxy
    # jobs (whose local execution_started may be False and whose cancel_event is not set locally) are never
    # mistaken for unstarted queued turns and prematurely marked cancelled.
    primary = supplement_target_of(env.runtime.jobs.topic_jobs(target.topic_id, chat), job_stage)
    primary_id = getattr(primary, "job_id", None)
    # Step 1: Delegate to the existing stop flow (runner_ipc / cancel_reply_job_from_card + pause_lead_wakes).
    try:
        stop_fn()
    except ValueError as exc:
        # Turn may have already settled between active_task check and stop_fn; verify below.
        env.runtime.log(f"lead stop_and_switch stop_fn note topic={target.topic_id[:12]}: {exc}")
    # Cancel ONLY truly queued follow-up turns behind the running job that are NOT owned by an external task runner.
    for queued_job in list(env.runtime.jobs.topic_jobs(target.topic_id, chat)):
        if getattr(queued_job, "cancelled_before_start", False) or queued_job.cancel_event.is_set():
            continue
        if getattr(queued_job, "detached_run_dir", None):
            continue
        if job_stage(queued_job) != "queued":
            continue
        jkey = job_key(queued_job.message_id, queued_job.job_id)
        if runner_ipc.runner_for(env.runtime, state, job_id=queued_job.job_id, key=jkey) is not None:
            continue
        disk = find_job_record(state, jkey) or {}
        if str(disk.get("status") or "") not in ("", "queued"):
            continue
        if primary is not None and (queued_job is primary or getattr(queued_job, "job_id", None) == primary_id):
            continue
        action = {"kind": JOB_STOP_ACTION_KIND, "job_id": str(queued_job.job_id),
                  "message_id": queued_job.message_id, "by": "web"}
        try:
            app.controls.cancel_reply_job_from_card(target, action, chat, f"web-switch-{op_id}")
        except Exception as exc:  # noqa: BLE001
            env.runtime.log(f"lead stop_and_switch queued cancel note job=#{queued_job.job_id}: {type(exc).__name__}")
    # Step 2: Wait briefly for the existing stop -> settle state machine to settle the turn.
    deadline = time.monotonic() + FORCE_SWITCH_WAIT
    while binding.active_task(env.topics, state, target.topic_id) and time.monotonic() < deadline:
        time.sleep(FORCE_SWITCH_POLL)
    # Step 3: If settled, run standard binding.switch_topic immediately; else ProjectLoop finishes on settlement.
    if not binding.active_task(env.topics, state, target.topic_id):
        applied = binding.consume_pending_lead_switch(env, state, target.topic_id, chat, expected_op_id=str(op_id or ""))
        if applied == "redaction":
            return "已停止本轮并打开脱敏，会话不变" if entry.get("redaction") else "已停止本轮并关闭脱敏，会话不变"
        if applied is not None:
            return f"已停止本轮并切换至 {entry['label']}，负责人下一轮起由新会话接着做"
    env.runtime.log(f"lead pending switch (stop_and_switch) awaiting settlement topic={target.topic_id[:12]} -> {entry['key']}")
    return f"已请求停止当前轮，停稳结算后自动切换至 {entry['label']}"
