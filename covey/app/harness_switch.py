"""Change a topic's Harness, provider, model, workspace, run mode or 敏感词脱敏 mid-conversation (🔁 换配置).

Task and question cards offer 🔁 换配置, which opens the switch card (cards/switch_form.py; a message of
换配置 is an ordinary one): Harness, provider and model selects, the budget (and its work mode), the
workspace and run mode, 敏感词脱敏, then 确认更换 or 取消. Confirming a new model, budget, work mode or place
rebinds the topic under a new binding revision; a new place is another configured workspace or the other
run mode, a worktree made then from the workspace's current commit (the old one stays). Pending questions of
the old binding are cancelled, and cards of earlier jobs can no longer start jobs. 敏感词脱敏 alone only
sets the topic's choice: each request goes through the relay whole, so the session goes on.

A click from a relay card at the private chat's top level (cards/topic_actions.py RELAY: a 做完了 relay's 换配置, a 停住了
relay's 换个模型, app/relay_stops.py) opens the card there, a message of its own under the relay that names the topic and
whose quote goes to it; whatever it answers goes there too, and the card closes there, in place. The record says so
(``top_level``); a click on a task or question card in the topic's thread is answered in the thread, as always. A 停住了 relay's
card is redrawn once its 换个模型 switched the topic (app/relay_stops.py switched), or when it meets a card from before the
topic's latest switch.

A project's lead (COVEY_PROJECTS=1) has no thread and no task card of its own: its 换配置 is on the 专项卡 (cards/project_card.py
``buttons``, the value naming the project, ``LEAD``). Its card is a reply to the 专项卡 at the chat's top level (a reply to
either is the lead's), lists only the models a lead can run on (app/lead_harness.py ``can_lead``: the Bridge's tools),
has no workspace or run mode rows (the lead stays where it reads), and always acts on the lead's binding as it is now; the
record says so (``lead``: the project's id and name). The rebind is a topic's (a new session, the handoff, the old
binding's questions void); the lead's next turn reads the project's state pack whole, as on any new session.

This module keeps the card's record and handles its clicks; the rebind itself and its checks are in
app/binding.py, and the next run's handoff (recent rounds and a transcript file) in app/switch_handoff.py.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

from covey.app.binding import (REDACTION_ONLY, STALE_CARD, active_task, current_binding_card, run_mode_of,
                                        switch_topic)
from covey.app.card_queue import CardActionQueue
from covey.app.switch_handoff import tagged
from covey.cards import switch_form
from covey.cards.elements import notice_card
from covey.cards.project_card import SWITCH_LEAD
from covey.cards.launch_config import PAGES
from covey.core.menu_choice import budget_effort, chosen_work_mode, effort_options, parse_budget, tier_pick
from covey.cards.switch_form import (BUDGET, CANCEL, CONFIRM, HARNESS, MODEL, PAGE, PROVIDER, REDACTION,
                                              RUN_MODE, WORK_MODE, WORKSPACE, build_switch_card)
from covey.core.redaction import TOPIC_KEY as REDACTION_KEY
from covey.app.menu_panel import valid_token
from covey.core.locks import resource_lock
from covey.core.state import keyed_json_path, read_json, write_json
from covey.core import devices
from covey.core.workspaces import (RUN_MODES, add_topic_worktree, load_config, plan_topic_worktree, resolve_binding,
                                    visible_workspaces)
from covey.app.card_actions import action_value
from covey.cards.topic_actions import PREFER_OTHER, RELAY, SWITCH_OPEN
from covey.app.launch_models import available_models, catalog_changed, run_choice
from covey.app.preselection import switch_selection
from covey.app import lead_harness, model_usage
from covey.core import projects
from covey.core.topics import route_message, topic_label
from covey.app.form_cards import click_token, publish_form, refused, replace_form_card

OPEN = SWITCH_OPEN
SELECTS = frozenset({HARNESS, PROVIDER, MODEL, BUDGET, WORK_MODE, WORKSPACE, RUN_MODE, REDACTION})
# Recorded on their own; the others choose the model (chosen_model). Either way the card is redrawn: its rows
# mark what differs from the topic and 确认更换 is greyed out while nothing does (a budget alone left it grey).
RECORDED = frozenset({BUDGET, WORK_MODE, WORKSPACE, RUN_MODE})
KINDS = frozenset({OPEN, CONFIRM, CANCEL, PAGE} | SELECTS)
REBUILD_FAILED = "选项没有刷新成功，卡片上的选项可能还是之前的。请重新选一次，再点确认更换。"
NO_OTHER_HARNESS = "现在没有别的 Harness 能接着做（没启用、刚报过限流或额度用完，或者这个话题开着脱敏）；可以稍后再试，或点「换个模型」。"
# What a switch confirmed at the top level says comes next: a top-level message is the butler's, a reply to this card the topic's.
TOP_NEXT = "回复这张卡说一句，就由新会话接着做"
LEAD = SWITCH_LEAD  # In a 换配置 click from a 专项卡: the project whose lead it changes (cards/project_card.py ``buttons``).
# What a lead's switch says comes next: its next turn (a wake-up, or the owner's words) starts a new session.
LEAD_NEXT = ("负责人下一轮起由新会话接着做：它重新读一遍专项的状态，最近几轮对话一起带上，仍然只读。"
             "引用专项卡或这张卡回复，就是对负责人说。")
NO_LEAD_MODEL = "现在没有能当负责人的模型：要能接 Bridge 工具的 Harness（设置卡「配置」里管家一段能选的那些），在 harnesses.json 里启用一个。"


def other_harness_key(topics, state_dir, sel, topic, *, allowed_harnesses=None) -> str:
    """The menu entry 换个 Harness preselects (#36): the first in the card's order (the chat's recent ones first,
    app/preselection.py switch_selection) on another Harness than the topic's that can take a task now
    (app/availability.py usable); '' for none, and for a topic that redacts. ``allowed_harnesses`` (not None):
    only Harnesses in that set (e.g. a remote execution target's supported Harnesses). The owner still confirms
    the switch."""
    from covey.app import availability
    from covey.core.menu_choice import harness_of

    if sel.redacting:
        return ""
    allowed = None if allowed_harnesses is None else set(allowed_harnesses)
    usable = {}
    for key, entry in sel.choices.items():
        name = harness_of(key, entry)
        if name == topic.get("harness_id"):
            continue
        if allowed is not None and name not in allowed:
            continue
        if name not in usable:
            usable[name] = availability.usable(topics.runtime, state_dir, name)
        if usable[name]:
            return key
    return ""


def done_text(record, choice, effort, mode, place, redaction, was, switched):
    """The 已换配置 card: each change, from what to what, and what the next message gets (a card at the private chat's top
    level, ``top_level``: a reply to it, as a top-level message is the butler's)."""
    current, lead = record["current"], record.get("lead") or {}
    lines = ["**🔁 已换配置**" + (f" · 专项「{lead.get('name') or '专项'}」的负责人" if lead
                                  else f" · 话题 {record['topic']}" if record.get("topic") else "")]
    if switched:
        before, after = switched
        if [before[k] for k in ("harness_id", "model", "effort", "work_mode")] != [
                after[k] for k in ("harness_id", "model", "effort", "work_mode")]:
            lines.append(f"模型：{current['label']}{tagged(current.get('work_mode'))} → "
                         f"{choice['label']} · 思考预算 {effort or '模型默认'}{tagged(mode)}")
        if lead:
            pass  # The lead stays where it reads (no workspace row on its card).
        elif place:
            lines.append(f"工作区：{switch_form.place(current['workspace'], current['run_mode'])} → "
                         f"{switch_form.place(place['workspace'], place['run_mode'])}"
                         + (f"，分支 {place['branch']}" if place.get("branch") else ""))
            if current["run_mode"] == "worktree":
                lines.append(f"原来的独立 worktree 还在 {current.get('workdir')}，其中的改动不会自动带过来。")
        else:
            lines.append(f"工作区沿用：{switch_form.place(current.get('workspace') or record.get('workspace') or '', current.get('run_mode') or 'direct')}")
    if redaction != was:
        lines.append("敏感词脱敏：关 → 开（之前各轮已经原样发出过）" if redaction else "敏感词脱敏：开 → 关")
    top = bool(record.get("top_level"))
    if lead:
        lines.append(LEAD_NEXT if switched else "会话不变，负责人下一轮起生效。")
        return "\n".join(lines)
    lines.append(((TOP_NEXT if top else "下一条消息由新会话接手") + "，上下文不断：它拿到交接摘要和最近的问答，"
                  "完整记录放在文件里，需要时自己去读；交接了什么写在下一张任务卡上。"
                  "更换前的任务卡只能查看，不能再重试、回退或换配置。") if switched
                 else "会话不变，话题的下一轮起生效。" if top else "会话不变，下一条消息起生效。")
    return "\n".join(lines)


class HarnessSwitch(CardActionQueue):
    """The 🔁 换配置 button and the switch card; card writes run on a worker."""

    def __init__(self, topics):
        super().__init__(topics, name="harness-switch", workers=2, label="harness switch")

    action = staticmethod(action_value)

    def matches(self, event):
        return self.action(event).get("kind") in KINDS

    def claim(self, ctx, event, raw, owner):
        """The click's outcome when it is 换配置's, else None (app/unified.py EARLY)."""
        if not self.matches(event):
            return None
        self.dispatch(ctx, event)
        return "harness_switch"

    def path(self, ctx, token):
        return keyed_json_path(ctx.state_dir, "switch-forms", token)

    @staticmethod
    def save(path, record):
        write_json(path, record, ensure_ascii=False)

    def topic_context(self, ctx, topic_id, chat, project=""):
        """The topic's current app, context and topic.json; Nones when it cannot be routed. ``project``: the topic is that
        project's lead (``lead_context``)."""
        if project:
            return self.lead_context(ctx, topic_id, chat, project)
        return self.topics.target(ctx.state_dir, topic_id, chat) or (None, None, None)

    def lead_context(self, ctx, topic_id, chat, project):
        """(app, context, topic.json) of project ``project``'s lead ``topic_id`` in ``chat`` (app/lead_harness.py ``target``:
        the context that of the 专项卡's message); Nones when it is not that project's lead in this chat."""
        found = lead_harness.target(self.topics, ctx.state_dir, topic_id, chat, str(project), allow_alias=True)
        return found[:3] if found else (None, None, None)

    @staticmethod
    def here(target, top):
        """Where the switch answers: the topic's thread (``target``, its context), or the private chat's top level for a
        click from a relay card there (``top``), a message of its own that is still the topic's (Messenger.reply)."""
        return dataclasses.replace(target, reply_to_message_id="") if top else target

    @staticmethod
    def tell(app, target, chat, text, tag, click, top=False):
        app.messenger.reply(HarnessSwitch.here(target, top), chat, text, app.key("switch-" + tag, click), voice=app.voice)

    def tell_topic(self, ctx, topic_id, chat, text, tag, click, top=False, project=""):
        app, target, _ = self.topic_context(ctx, topic_id, chat, project)
        if app is not None:
            self.tell(app, target, chat, text, tag, click, top)

    def dropped(self, ctx, event, topic_id, text, top=False, project=""):
        """A click the full queue dropped still gets an answer, never silence."""
        chat = str(event.get("chat_id") or "")
        self.tell_topic(ctx, topic_id, chat, text, "dropped", str(event.get("event_id") or event.get("message_id") or ""),
                        top, project)

    def dispatch(self, ctx, event):
        raw, chat = self.action(event), str(event.get("chat_id") or "")
        kind = raw.get("kind")
        if kind == OPEN:
            if not self.submit("switch card not opened", self.open, ctx, event, raw):
                project = str(raw.get(LEAD) or projects.lead_record(ctx.state_dir, raw.get("topic_id"), chat).get("id") or "")
                self.dropped(ctx, event, raw.get("topic_id"), "换配置卡片暂时没有打开（处理队列已满），请稍后再点一次“换配置”。",
                             bool(raw.get(RELAY)), project)
            return
        token = raw.get("token")
        if not valid_token(token):
            return
        path = self.path(ctx, token)
        if kind in SELECTS or kind == PAGE:
            with resource_lock("switch-form", path):
                try:
                    record = read_json(path)
                except (OSError, ValueError):
                    return
                if (record.get("status") != "ready" or record.get("chat_id") != chat
                        or record.get("message_id") != event.get("message_id")):
                    return
                # A row's tap (a card sent with options pages) draws that row open (‹ 返回: none); a choice there, the current one or one
                # no longer offered too, returns to the list. A select (a card sent before) has no page.
                page = record.get("page") or ""
                option = raw.get("page") if kind == PAGE else event.get("option")
                if not isinstance(option, str):
                    return
                if kind == PAGE:
                    if option == page or option not in PAGES:
                        return
                    key = record["selected_model"]
                elif kind in RECORDED:
                    # A budget from a card a redraw is replacing names the old revision and is refused.
                    if not self.record_choice(record, kind, option) and not page:
                        return
                    key = record["selected_model"]
                    if kind == WORKSPACE:
                        remote_h = record.get("remote_harnesses") or {}
                        if option in remote_h:
                            from covey.app.preselection import device_fit
                            fitted = device_fit(record["models"], key, remote_h[option])
                            if fitted != key:
                                key = fitted
                                self.follow_redaction(record, key)
                else:
                    if kind == REDACTION:
                        if option in ("on", "off") and option != record.get("selected_redaction"):
                            record["selected_redaction"] = option
                            record.pop("redaction_auto_off", None)  # The owner's own choice from here.
                        elif not page:
                            return
                    key = self.chosen_model(record, kind, option)
                    followed = False
                    if kind != REDACTION:  # A model's choice, or its own again: 脱敏 follows what it can do.
                        was = record.get("selected_redaction")
                        self.follow_redaction(record, key or record["selected_model"])
                        followed = record.get("selected_redaction") != was
                    if key is None:
                        if not page and not followed:
                            return
                        key = record["selected_model"]
                revision = record["config_revision"] + 1
                # A refusal answered the previous choice; the rebuilt card drops it.
                record.update(config_pending=True, config_revision=revision, notice="", page=option if kind == PAGE else "",
                              selected_effort=(record.get("selected_effort") if key == record["selected_model"]
                                               else self.effort_for(record, key)), selected_model=key)
                self.save(path, record)
            if not self.submit("switch card model not updated", self.rebuild, ctx, path, revision):
                self.dropped(ctx, event, record["topic_id"], REBUILD_FAILED, bool(record.get("top_level")), lead_of(record))
        elif kind in (CONFIRM, CANCEL):
            if not self.submit("switch not confirmed", self.finish, ctx, event, path, kind == CONFIRM):
                try:
                    record = read_json(path)
                except (OSError, ValueError):
                    return
                self.dropped(ctx, event, record.get("topic_id"), "这次点击没有处理（处理队列已满），话题配置没有改变，请稍后再点一次。",
                             bool(record.get("top_level")), lead_of(record))

    @staticmethod
    def record_choice(record, kind, option):
        """Record a budget, work mode, workspace or run mode the card's select chose; whether it was one of its
        options. A model without work modes ignores a recorded one at confirmation."""
        choice = record["models"][record["selected_model"]]
        if kind == WORK_MODE and option in (choice.get("work_modes") or ()):
            record["selected_work_mode"] = option
        elif kind == BUDGET and (budget := parse_budget(option, record["config_revision"], choice)) is not None:
            record["selected_effort"] = budget
        elif kind == WORKSPACE and option in (record.get("workspaces") or ()):
            record["selected_workspace"] = option
            if option in (record.get("remote") or {}):
                record["selected_run_mode"] = "direct"
        elif kind == RUN_MODE and option in RUN_MODES:
            record["selected_run_mode"] = option
        else:
            return False
        return True

    @staticmethod
    def follow_redaction(record, key):
        """A model that cannot redact turns a chosen 脱敏 off (confirmed with 确认更换's OFF_TITLE); choosing one
        that can again turns it back on, unless the owner set 脱敏 since. The launch card does not: it keeps the
        choice, draws no 脱敏 row for such a model, and starts it without redaction (app/launch.py plan)."""
        redacts = bool(record["models"].get(key, {}).get("redaction"))
        if record.get("selected_redaction") == "on" and not redacts:
            record.update(selected_redaction="off", redaction_auto_off=True)
        elif record.get("redaction_auto_off") and redacts:
            record["selected_redaction"] = "on"
            record.pop("redaction_auto_off")

    @staticmethod
    def chosen_model(record, kind, option):
        """The model a Harness, provider, model or 敏感词脱敏 choice selects: the topic's own where it is among
        those the choice leaves, else the first of them (the chat's latest first); None when it changes nothing."""
        offered, prefer = switch_form.offered(record), record["current"]["key"]
        if kind == HARNESS:
            return tier_pick(offered, record["selected_model"], harness=option, prefer=prefer)
        if kind == PROVIDER:
            # The selected entry's own Harness field: one from before the Harness select has none, so no models.
            harness = record["models"].get(record["selected_model"], {}).get("harness") or ""
            return tier_pick(offered, record["selected_model"], harness=harness, provider=option, prefer=prefer)
        if kind == MODEL:
            pool = [option] if option in offered else []
        else:  # 敏感词脱敏 redraws the card; turned on, a model that cannot redact gives way.
            redacting = [key for key, entry in offered.items() if entry.get("redaction")]
            on = record.get("selected_redaction") == "on"
            pool = [record["selected_model"]] if not on or record["selected_model"] in redacting else redacting
        if not pool:
            return None
        key = prefer if prefer in pool else pool[0]
        return None if key == record["selected_model"] and kind != REDACTION else key

    @staticmethod
    def effort_for(record, key):
        """The budget a model comes with on the card: the topic's for its own model, else the one the chat
        usually gives it, else the model's default."""
        if key == record["current"]["key"] and record["current"].get("budget"):
            return record["current"]["budget"]
        return (record.get("usual_efforts") or {}).get(key) or effort_options(record["models"][key])[1]

    def open(self, ctx, event, raw):
        chat, click = str(event.get("chat_id") or ""), str(event.get("event_id") or event.get("message_id") or "")
        from_project_card = bool(raw.get(LEAD))
        # A 专项卡's 换配置 names ``LEAD``; a lead's failed recovery card only carries ``topic_id`` + ``binding_revision``.
        project = str(raw.get(LEAD) or projects.lead_record(ctx.state_dir, raw.get("topic_id"), chat).get("id") or "")
        app, target, topic = self.topic_context(ctx, raw.get("topic_id"), chat, project)
        if app is None:
            if project:  # Not this chat's lead, projects off, no card, or the lead's Harness is not enabled here.
                self.topics.runtime.log(f"lead switch not opened project={project[:8]}: no lead to switch here")
            return
        if project and not target.reply_to_message_id and event.get("message_id"):
            target = dataclasses.replace(target, reply_to_message_id=str(event.get("message_id") or ""))
        top = bool(raw.get(RELAY))  # A relay card's, at the private chat's top level: answered there.
        if project and not self.topics.runtime.access.is_owner(str(event.get("operator_id") or "")):
            self.tell(app, target, chat, "只有主人能换专项负责人的配置。", "owner", click)
            return
        if not from_project_card and not current_binding_card(ctx.state_dir, topic, raw, chat):
            # A 停住了 relay's 换个模型 says so on its own card, redrawn (as its 检查并继续, app/card_routing.py job_route).
            if not (top and self.relay_redrawn(ctx, app, raw, chat)):
                self.tell(app, target, chat, STALE_CARD, "stale", click, top)
            return
        # Opening only selects. The binding changes in switch_topic,
        # which rechecks activity under LOCK when the user confirms.
        token = click_token(target.topic_id, click)
        path = self.path(ctx, token)
        with resource_lock("switch-form", path):
            if path.exists():
                return  # A redelivered click.
            choices = available_models(self.topics, target)
            if not choices:
                self.tell(app, target, chat, "模型目录准备中，请稍后再点换配置。", "catalog", click, top)
                return
            remote_nodes, remote_harnesses = {}, {}
            if project:  # Only the models a lead can run on; the workspace it reads in stays.
                choices = lead_harness.lead_choices(choices)
                if not choices:
                    self.tell(app, target, chat, NO_LEAD_MODEL, "no-lead-model", click)
                    return
                names = [str(topic.get("workspace_name") or "")]
            else:
                try:
                    config = load_config(ctx.state_dir, ctx.default_workdir)
                    # A device's workspaces only where its ``spaces`` say (app/access.py allows_device).
                    config = visible_workspaces(config, lambda alias: self.topics.runtime.access.allows_device(chat, alias))
                    names = sorted(config["workspaces"], key=lambda name: -config.get("recent", {}).get(name, 0))
                    from covey.app.launch import execution_harnesses, execution_nodes
                    remote_nodes = execution_nodes(config)
                    remote_harnesses = {name: list(allowed) for name, allowed in execution_harnesses(config).items()}
                except (OSError, ValueError):
                    names = []
            sel = switch_selection(choices, model_usage.recent(ctx.state_dir, chat), topic, names)
            # 换个 Harness on a limit's failure (cards/recovery.py OTHER_HARNESS, #36), and a 停住了 relay's 换个模型
            # (PREFER_OTHER), which opens on the topic's own model when no other Harness can take it now.
            allowed = remote_harnesses.get(sel.workspace) if sel.workspace in remote_harnesses else None
            if raw.get("other") or raw.get(PREFER_OTHER):
                picked = other_harness_key(self.topics, ctx.state_dir, sel, topic, allowed_harnesses=allowed)
                if not picked and raw.get("other"):
                    self.tell(app, target, chat, NO_OTHER_HARNESS, "no-other", click, top)
                    return
                if picked:
                    sel = sel._replace(selected=picked, effort=sel.usual.get(picked) or effort_options(choices[picked])[1])
            current = choices.get(sel.key, {})
            mode, run_mode = str(topic.get("work_mode") or ""), run_mode_of(topic.get("workdir") or "")
            record = {"token": token, "topic_id": target.topic_id, "chat_id": chat, "job_id": raw.get("job_id"),
                      "harness_id": topic["harness_id"], "binding_revision": topic.get("binding_revision", 1),
                      "status": "publishing", "models": sel.choices, "selected_model": sel.selected, "config_revision": 1,
                      "selected_effort": sel.effort, "usual_efforts": sel.usual,
                      "current": {"label": current.get("label") or f"{app.spec.title} · {topic.get('model') or '默认模型'}",
                                  "effort": topic.get("effort") or "", "key": sel.key, "work_mode": mode,
                                  # What the card preselects for the topic's own model: confirming it unchanged changes nothing.
                                  "budget": sel.effort if sel.selected == sel.key else "",
                                  "workspace": sel.workspace, "run_mode": run_mode, "redaction": sel.redacting,
                                  "workdir": str(topic.get("workdir") or "")},
                      # The topic's mode is preselected while the select shows; "" is the default's.
                      "selected_work_mode": mode, "workspaces": sel.names, "selected_workspace": sel.workspace,
                      "selected_run_mode": "direct" if sel.workspace in remote_nodes else run_mode,
                      "selected_redaction": "on" if sel.redacting else "off",
                      "workspace": sel.workspace, "topic": topic_label(ctx.state_dir, target.topic_id),
                      "active_task": active_task(self.topics, ctx.state_dir, target.topic_id),
                      **({"remote": remote_nodes} if remote_nodes else {}),
                      **({"remote_harnesses": remote_harnesses} if remote_harnesses else {}),
                      # Opened from a relay card at the top level: it goes there, and so does what it answers.
                      **({"top_level": True} if top else {}),
                      # Opened from a 专项卡: the project's lead (no workspace rows; its words name the project).
                      **({"lead": lead_harness.named(projects.read_record(ctx.state_dir, project))} if project else {})}
            _, mid = publish_form(path, record, lambda: app.messenger.create_and_send_card(
                ctx.profile, chat, build_switch_card(record), app.key("switch-card", token),
                reply_to_message_id=self.here(target, top).reply_to_message_id, voice=app.voice),
                topic=(ctx.state_dir, target.topic_id, chat))
            if mid and (top or project):
                # The topic's message at the top level, as its relay is (app/relay_send.py remember_sent): a quote of it
                # goes to the topic, so a reply to its 已换配置 card is the topic's next turn (a lead's: as a reply to the 专项卡).
                route_message(ctx.state_dir, chat, mid, target.topic_id)
            if not mid:
                self.tell(app, target, chat, "换配置卡片暂未送达，话题配置没有改变；请稍后再点。", "undelivered", click, top)

    def relay_redrawn(self, ctx, app, raw, chat) -> bool:
        """A 停住了 relay's card, redrawn from the records for its button's click (app/relay_stops.py redraw); whether it was
        written. Never raises: the owner is told by a message instead."""
        from covey.app import relay_stops

        try:
            return relay_stops.redraw(ctx.state_dir, app.messenger, ctx.profile, raw.get("topic_id"), chat,
                                      raw.get("job_id"))
        except Exception as exc:  # noqa: BLE001 - said by a message instead
            self.topics.runtime.log(f"stopped relay card not redrawn for a switch: {type(exc).__name__}")
            return False

    def replace(self, ctx, path, record, candidate, card, kind):
        return replace_form_card(ctx, path, record, candidate, card, self.topics.messenger, kind)

    def rebuild(self, ctx, path, revision):
        """A choice rebuilds the whole card (never one element): a model's with that model's budgets."""
        with resource_lock("switch-form", path):
            record = read_json(path)
            if record.get("status") != "ready" or record.get("config_revision") != revision:
                return
            candidate = {**record, "config_pending": False,
                         "active_task": active_task(self.topics, ctx.state_dir, record["topic_id"])}
            if not self.replace(ctx, path, record, candidate, build_switch_card(candidate), "switch-model"):
                self.topics.runtime.log(f"switch card model update failed token={path.stem}")
                # Choosing the model again retries; say so instead of leaving 确认 refused with no way out.
                self.tell_topic(ctx, record["topic_id"], record["chat_id"], REBUILD_FAILED,
                                "rebuild", f"{path.stem}-{revision}", bool(record.get("top_level")), lead_of(record))

    def finish(self, ctx, event, path, confirm):
        chat, click = str(event.get("chat_id") or ""), str(event.get("event_id") or event.get("message_id") or "")
        with resource_lock("switch-form", path):
            try:
                record = read_json(path)
            except (OSError, ValueError):
                return
            if record.get("chat_id") != chat or record.get("message_id") != event.get("message_id"):
                return
            app, target, topic = self.topic_context(ctx, record["topic_id"], chat, lead_of(record))
            if app is None or record.get("status") != "ready":
                return
            if not confirm:
                current = record["current"]  # Named as the card's 当前 line names it.
                text = (f"已取消换配置，{'负责人' if lead_of(record) else '话题'}继续使用 {current['label']} · 思考预算 "
                        f"{current.get('effort') or '模型默认'}"
                        f"{tagged(current.get('work_mode'))}。")
                self.replace(ctx, path, record, {**record, "status": "cancelled"}, notice_card(text, "已取消换配置"),
                             "switch-cancel")
                return
            if record.get("config_pending"):
                # Redrawing the card for the refusal also shows the chosen model's budgets.
                self.refuse(ctx, path, record, app, target, chat, click, "模型选项刚刷新，请确认思考预算后再点确认更换",
                            "模型选项还在刷新。如果卡片上的思考预算还是之前模型的，请重新选一次模型再确认")
                return
            try:
                name, model, effort, choice = self.selection(target, record)
                mode = chosen_work_mode(choice, record.get("selected_work_mode"))
                current = record["current"]
                if record["selected_model"] == current["key"] and record.get("selected_effort") == current.get("budget"):
                    # The topic's own model and budget, untouched: kept exactly (a budget preset, a native default).
                    model, effort = str(topic.get("model") or ""), str(topic.get("effort") or "")
                was = topic.get(REDACTION_KEY) is True
                if record.get("selected_redaction") not in ("off", "on") or "selected_workspace" not in record:
                    raise ValueError("配置卡信息不完整，请重新打开换配置")
                redaction = record["selected_redaction"] == "on"
                if redaction and not choice.get("redaction"):
                    raise ValueError(REDACTION_ONLY)
                if lead_of(record) and not lead_harness.can_lead(choice):
                    raise ValueError(lead_harness.CANNOT_LEAD)
                place = None if lead_of(record) else self.place(target, record)  # A lead stays where it reads.
                if isinstance(place, dict) and "top" in place:
                    from covey.app.launch import check_execution_target
                    check_execution_target(place["source"], name, "worktree")
                    record = self.make_worktree(ctx, path, record, place)
                    place = self.place(target, record)
                if isinstance(place, dict) and devices.is_device_value(place.get("workdir") or ""):
                    alias = place["workdir"].split(":", 1)[0]
                    if not self.topics.runtime.access.allows_device(chat, alias):
                        raise ValueError(f"设备 {alias} 不允许在这个聊天里使用（devices.json 的 spaces）")
                # Where the topic runs after the switch: its Harness must be one that device declares.
                where = place["workdir"] if isinstance(place, dict) else str(topic.get("workdir") or "")
                if devices.is_device_value(where):
                    refused = devices.undeclared_refusal(where.split(":", 1)[0], name, choice.get("title") or name)
                    if refused:
                        raise ValueError(refused.replace("任务尚未启动", "话题配置没有改变"))
                switched = switch_topic(self.topics, target, chat, record, name, model, effort, mode, place=place,
                                        redaction=redaction)
            except ValueError as exc:
                reason = str(exc)
                if lead_of(record):  # A lead has no task card: its 换配置 is on the 专项卡.
                    reason = reason.replace("请在最新的任务卡上重新打开换配置", "请在专项卡上重新点「换配置」")
                self.refuse(ctx, path, record, app, target, chat, click, reason)
                return
            if switched is not None:
                if lead_of(record):
                    from covey.app import project_loop

                    project_loop.resume_lead_wakes(ctx.state_dir, lead_of(record))
                try:
                    model_usage.record(ctx.state_dir, chat, record["selected_model"], record.get("selected_effort") or "",
                                       mode, "switch", form=path.stem)
                except OSError as exc:
                    self.topics.runtime.log(f"model usage save failed: {type(exc).__name__}; the switch is done")
            text = done_text(record, choice, effort, mode, place, redaction, was, switched)
            done = {**record, "status": "done", **({"switched": {"from": switched[0], "to": switched[1]}} if switched else {})}
            if not self.replace(ctx, path, record, done, notice_card(text, "已换配置"), "switch-done"):
                # With the sequence that write reserved (record holds it), never the one before it (rule 3).
                self.save(path, {**done, "sequence": record["sequence"]})
                self.tell(self.topics.apps[name], target, chat, text, "done", click, bool(record.get("top_level")))
        if switched is not None and record.get("top_level") and not lead_of(record):
            # A 停住了 relay whose 换个模型 opened this card: its buttons become one line (outside the form's lock).
            from covey.app import relay_stops

            relay_stops.switched(ctx.state_dir, self.topics.messenger, ctx.profile, record, choice.get("label") or "")

    @staticmethod
    def place(ctx, record):
        """Where the topic runs after the switch: None for where it runs now; {workspace, workdir, run_mode,
        branch} for another place; a worktree plan ({top, branch, dest, subdir, workspace, source}) when the
        place is a Bridge worktree not made yet. ValueError for a workspace gone or a directory outside git."""
        current = record["current"]
        workspace, run_mode = record.get("selected_workspace"), record.get("selected_run_mode") or "direct"
        if (workspace, run_mode) == (current.get("workspace"), current.get("run_mode")):
            return None
        name, binding = resolve_binding(ctx.state_dir, ctx.default_workdir, workspace)
        source = binding.workdir
        if binding.device:
            # The switch card was drawn for this chat (names above); a click on an older card is checked again here.
            if run_mode != "direct":
                raise ValueError("设备上的工作区只能用原目录运行")
            return {"workspace": name, "workdir": binding.value, "run_mode": "direct", "branch": ""}
        if run_mode == "direct":
            return {"workspace": name, "workdir": str(source), "run_mode": "direct", "branch": ""}
        made = record.get("made_worktree") or {}
        if made.get("source") == str(source) and Path(made.get("workdir") or "/nonexistent").is_dir():
            return {"workspace": name, "workdir": made["workdir"], "run_mode": "worktree", "branch": made["branch"]}
        return {**plan_topic_worktree(source, ctx.topic_id), "workspace": name, "source": str(source)}

    def make_worktree(self, ctx, path, record, plan):
        """Check out the planned worktree (seconds to tens of seconds on the NAS) with the card saying so; the
        record, which keeps it for a confirmation again when the switch is refused after all."""
        preparing = notice_card(f"**正在创建独立 worktree…**\n从 {plan['workspace']} 的当前提交新建分支 {plan['branch']}；"
                                "大仓库可能要几十秒，完成后自动换配置。", "正在创建独立 worktree")
        self.replace(ctx, path, record, dict(record), preparing, "switch-preparing")
        record = read_json(path)
        directory, branch = add_topic_worktree(plan)
        record["made_worktree"] = {"source": plan["source"], "workdir": str(directory), "branch": branch,
                                   "dest": plan["dest"]}
        self.save(path, record)
        self.topics.runtime.log(f"switch worktree created topic={record['topic_id'][:12]} branch={branch}")
        return record

    def refuse(self, ctx, path, record, app, target, chat, click, reason, fallback=""):
        """A refused confirm is answered on the switch card, so a later success replaces it.

        A separate topic message would stay under the 已换配置 card; it is only
        the fallback when the card cannot be updated."""
        candidate = {**record, "notice": refused("还没有换", reason), "config_pending": False,
                     "active_task": active_task(self.topics, ctx.state_dir, record["topic_id"])}
        if not self.replace(ctx, path, record, candidate, build_switch_card(candidate), "switch-refused"):
            self.tell(app, target, chat, f"换配置未完成：{fallback or reason}", "refused", click, bool(record.get("top_level")))

    def selection(self, ctx, record):
        key = record["selected_model"]
        choice = record["models"].get(key)
        live = available_models(self.topics, ctx).get(key)
        if not choice or catalog_changed(choice, live):
            raise ValueError("模型或预算目录已更新，请重新点换配置后选择")
        effort = budget_effort(choice, record.get("selected_effort") or "")
        if effort and effort not in choice["levels"]:
            raise ValueError("该模型不支持此思考预算")
        return (choice["harness"], *run_choice(choice, effort), choice)


def lead_of(record) -> str:
    """The project whose lead a switch record changes ('' for an ordinary topic's)."""
    lead = record.get("lead") if isinstance(record, dict) else None
    return str(lead.get("project_id") or "") if isinstance(lead, dict) else ""


# -- Project lead running two-mode switch (UI-B4′: next_turn / stop_and_switch) -------------------------------------------
PENDING_SWITCH_KEY = "pending_switch"
PENDING_SWITCH_TTL = 1800.0  # Seconds before an unapplied pending lead switch expires.
FORCE_SWITCH_WAIT = 2.5      # Brief wait for existing stop -> settle state machine before returning pending.
FORCE_SWITCH_POLL = 0.05
LEAD_SWITCH_MODES = frozenset({"next_turn", "stop_and_switch"})


def pending_switch_view(topic: dict | None, *, now: float | None = None) -> dict | None:
    """Read-only projection of an unexpired ``pending_switch`` on a lead's ``topic.json``, else None."""
    import time

    if not isinstance(topic, dict):
        return None
    raw = topic.get(PENDING_SWITCH_KEY)
    if not isinstance(raw, dict):
        return None
    at = raw.get("at")
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return None
    now = time.time() if now is None else now
    if now - float(at) > PENDING_SWITCH_TTL:
        return None
    mode = "stop_and_switch" if raw.get("force") is True or raw.get("mode") == "stop_and_switch" else "next_turn"
    model_key = str(raw.get("key") or "").strip()
    if not model_key:
        harness = str(raw.get("harness_id") or "").strip()
        model = str(raw.get("model") or "").strip()
        model_key = f"{harness}:{model}" if harness else model
    if not model_key:
        return None
    return {
        "mode": mode,
        "force": mode == "stop_and_switch",
        "model": model_key,
        "effort": str(raw.get("budget") or raw.get("effort") or ""),
        "label": str(raw.get("label") or model_key),
        "at": float(at),
    }


def _rewrite_topic_pending(ctx, mutator) -> bool:
    """Atomically mutate ``topic.json`` under ``topic_lock`` + ``LOCK``."""
    from covey.core.locks import LOCK, topic_lock
    from covey.core.topics import topic_file

    path = topic_file(ctx.state_dir, ctx.topic_id)
    with topic_lock(ctx):
        with LOCK:
            try:
                data = read_json(path)
            except (OSError, ValueError):
                return False
            if not isinstance(data, dict):
                return False
            if mutator(data) is False:
                return False
            write_json(path, data, ensure_ascii=False, indent=2)
            return True


def save_pending_lead_switch(ctx, entry: dict) -> bool:
    """Persist ``pending_switch`` onto a lead's ``topic.json`` without disturbing the running turn."""
    def _put(data: dict) -> bool:
        data[PENDING_SWITCH_KEY] = dict(entry)
        return True
    return _rewrite_topic_pending(ctx, _put)


def clear_pending_lead_switch(ctx, *, expected_op_id: str = "") -> bool:
    """Remove ``pending_switch`` from ``topic.json`` (only when ``expected_op_id`` matches if provided)."""
    def _drop(data: dict) -> bool:
        raw = data.get(PENDING_SWITCH_KEY)
        if not isinstance(raw, dict):
            return False
        if expected_op_id and str(raw.get("op_id") or "") != str(expected_op_id):
            return False
        data.pop(PENDING_SWITCH_KEY, None)
        return True
    return _rewrite_topic_pending(ctx, _drop)


def _prepare_lead_switch(env, op_id, chat: str, topic_id: str, payload: dict, *, mode: str):
    """Validate and resolve a running-lead switch payload through the exact same checks as ``web_switch.switch``."""
    import time
    from types import SimpleNamespace
    from covey.app import web_launch, web_switch

    state = Path(env.state_dir)
    lead = lead_harness.target(env.topics, state, str(topic_id or ""), chat, allow_alias=True)
    if lead is None:
        raise ValueError("这个话题不是专项负责人，不能使用运行中切换")
    app, target, topic, project = lead
    _, base = web_launch.base_app(env)
    ctx = SimpleNamespace(state_dir=state, profile=env.profile, default_workdir=base.default_workdir)
    choices = available_models(env.topics, ctx)
    current = web_switch.topic_config(topic, choices)
    if current is None:
        raise ValueError("负责人当前配置读不到")
    harness, key, choice, budget, work_mode_raw, redaction = web_launch.model_choice(env, ctx, payload)
    workspace = str(payload.get("workspace") or current["workspace"])
    req_run_mode = str(payload.get("run_mode") or current["run_mode"])
    if (workspace, req_run_mode) != (current["workspace"], current["run_mode"]):
        raise ValueError(web_switch.LEAD_PLACE)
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
    existing = pending_switch_view(topic)
    if unchanged:
        if existing is not None:
            clear_pending_lead_switch(target)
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


def consume_pending_lead_switch(env, state_dir, topic_id: str, chat: str, *, expected_op_id: str = ""):
    """Apply a lead's persisted ``pending_switch`` once no task is active, strictly via ``binding.switch_topic``.

    Returns ``(outgoing, incoming)`` when switched, ``"already"`` when already on target, or ``None`` when
    not ready / no pending switch / expired."""
    import time
    from covey.app import project_loop
    from covey.app.binding import OPEN_FOR_THE_OWNER
    from covey.cards.switch_form import UNCHANGED
    from covey.core.store import directory_store

    state = Path(state_dir)
    lead = lead_harness.target(env.topics, state, str(topic_id or ""), chat, allow_alias=True)
    if lead is None:
        return None
    _, target, topic, project = lead
    raw = topic.get(PENDING_SWITCH_KEY)
    if not isinstance(raw, dict):
        return None
    at = raw.get("at")
    if not isinstance(at, (int, float)) or isinstance(at, bool) or time.time() - float(at) > PENDING_SWITCH_TTL:
        clear_pending_lead_switch(target)
        return None
    op_id = str(raw.get("op_id") or "")
    if expected_op_id and op_id != str(expected_op_id):
        return None
    if active_task(env.topics, state, target.topic_id):
        return None
    force = raw.get("force") is True or raw.get("mode") == "stop_and_switch"
    # Non-force next_turn switch waits for any open owner question on the lead so it never voids a live question card.
    if not force:
        has_open_q = any(
            row.get("status") in OPEN_FOR_THE_OWNER
            for _, row in directory_store(state / "questions").query(topic_id=target.topic_id, chat_id=chat)
        )
        if has_open_q:
            return None
    harness = str(raw.get("harness_id") or "")
    if not lead_harness.runs_lead(env.topics.apps.get(harness)):
        clear_pending_lead_switch(target, expected_op_id=op_id)
        return None
    form = {"harness_id": topic["harness_id"], "binding_revision": topic.get("binding_revision", 1), "job_id": None}
    try:
        switched = switch_topic(
            env.topics, target, chat, form, harness,
            str(raw.get("model") or ""), str(raw.get("effort") or ""), str(raw.get("work_mode") or ""),
            place=None, redaction=bool(raw.get("redaction")),
        )
    except ValueError as exc:
        if str(exc) == UNCHANGED:
            clear_pending_lead_switch(target, expected_op_id=op_id)
            if project.get("id"):
                project_loop.resume_lead_wakes(state, project["id"])
            return "already"
        # Still busy or racing with another switch: leave pending for the next look unless stale.
        env.runtime.log(f"pending lead switch deferred topic={target.topic_id[:12]}: {exc}")
        return None
    clear_pending_lead_switch(target, expected_op_id=op_id)
    if project.get("id"):
        project_loop.resume_lead_wakes(state, project["id"])
    key = str(raw.get("key") or "")
    if key:
        try:
            model_usage.record(state, chat, key, str(raw.get("budget") or ""), str(raw.get("work_mode") or ""),
                               "switch", form="web-" + op_id)
        except OSError as exc:
            env.runtime.log(f"model usage save failed: {type(exc).__name__}; the switch is done")
    return switched


def lead_switch_next_turn(env, op_id, chat: str, topic_id: str, payload: dict) -> str:
    """Lead running switch mode 1 (下一轮生效): record ``pending_switch`` without interrupting the active turn;
    if the lead is already idle, switch immediately through ``web_switch.switch``."""
    from covey.app import web_switch

    status, _, target, _, _, entry = _prepare_lead_switch(env, op_id, chat, topic_id, payload, mode="next_turn")
    if status == "cleared":
        return "已取消待切换，负责人继续使用当前配置"
    state = Path(env.state_dir)
    if not active_task(env.topics, state, target.topic_id):
        clear_pending_lead_switch(target)
        return web_switch.switch(env, op_id, chat, topic_id, payload)
    if not save_pending_lead_switch(target, entry):
        raise ValueError("负责人配置暂时无法保存待切换，请稍后重试")
    env.runtime.log(f"lead pending switch (next_turn) topic={target.topic_id[:12]} -> {entry['key']}")
    return f"已预约下一轮切换至 {entry['label']}（当前轮继续执行，结束后自动生效）"


def lead_stop_and_switch(env, op_id, chat: str, topic_id: str, payload: dict, stop_fn) -> str:
    """Lead running switch mode 2 (停止本轮并切换): strictly Stop (existing ``stop_fn``) -> Settle -> Switch
    (existing ``binding.switch_topic``). Never kills subprocesses directly."""
    import time
    from covey.app import web_switch

    status, app, target, _, _, entry = _prepare_lead_switch(env, op_id, chat, topic_id, payload, mode="stop_and_switch")
    if status == "cleared":
        return "已取消待切换，负责人继续使用当前配置"
    state = Path(env.state_dir)
    if not active_task(env.topics, state, target.topic_id):
        clear_pending_lead_switch(target)
        return web_switch.switch(env, op_id, chat, topic_id, payload)
    # Persist pending intent first so ProjectLoop does not re-wake the lead while stopping.
    if not save_pending_lead_switch(target, entry):
        raise ValueError("负责人配置暂时无法保存待切换，请稍后重试")
    # Step 1: Delegate to the existing stop flow (runner_ipc / cancel_reply_job_from_card + pause_lead_wakes).
    try:
        stop_fn()
    except ValueError as exc:
        # Turn may have already settled between active_task check and stop_fn; verify below.
        env.runtime.log(f"lead stop_and_switch stop_fn note topic={target.topic_id[:12]}: {exc}")
    # Also cancel any queued turns behind the running one via the existing card-cancel path (no direct process kill).
    from covey.core.jobs import JOB_STOP_ACTION_KIND
    for queued_job in list(env.runtime.jobs.topic_jobs(target.topic_id, chat)):
        if getattr(queued_job, "cancelled_before_start", False):
            continue
        if not queued_job.cancel_event.is_set():
            action = {"kind": JOB_STOP_ACTION_KIND, "job_id": str(queued_job.job_id),
                      "message_id": queued_job.message_id, "by": "web"}
            try:
                app.controls.cancel_reply_job_from_card(target, action, chat, f"web-switch-{op_id}")
            except Exception as exc:  # noqa: BLE001
                env.runtime.log(f"lead stop_and_switch queued cancel note job=#{queued_job.job_id}: {type(exc).__name__}")
    # Step 2: Wait briefly for the existing stop -> settle state machine to settle the turn.
    deadline = time.monotonic() + FORCE_SWITCH_WAIT
    while active_task(env.topics, state, target.topic_id) and time.monotonic() < deadline:
        time.sleep(FORCE_SWITCH_POLL)
    # Step 3: If settled, run standard binding.switch_topic immediately; else ProjectLoop finishes on settlement.
    if not active_task(env.topics, state, target.topic_id):
        applied = consume_pending_lead_switch(env, state, target.topic_id, chat, expected_op_id=str(op_id or ""))
        if applied is not None:
            return f"已停止本轮并切换至 {entry['label']}，负责人下一轮起由新会话接着做"
    env.runtime.log(f"lead pending switch (stop_and_switch) awaiting settlement topic={target.topic_id[:12]} -> {entry['key']}")
    return f"已请求停止当前轮，停稳结算后自动切换至 {entry['label']}"
