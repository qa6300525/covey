"""A launch form's submission: ``submit_launch_form`` checks the 开始任务 click (model, effort; an older card's workspace, run mode),
starts the topic and remembers the choice (``remember_launch``); a worktree launch creates its checkout in the
background (``finish_worktree_launch``) and is finished or given back after a restart (``recover_worktree_launches``).
The card's own building, rebuilding and closing stay in app/launch/launch.py."""
from __future__ import annotations


import functools
import re
import threading
import time
from pathlib import Path

from covey.core import budgets, devices, timing
from covey.core import home as homes
from covey.core.state import read_each, read_json
from covey.core.locks import LOCK, resource_lock, topic_lock
from covey.core.workspaces import RUN_MODES, add_topic_worktree, plan_topic_worktree, resolve_binding


from covey.cards.launch_config import SUBMIT_PREFIX
from covey.cards.launch_receipt import build_preparing_card
from covey.app.card_actions import StaleCard, form_fields
from covey.app.card_lanes import after_ack
from covey.app.form_cards import LAUNCH_FORM_LOCK, replace_form_card, save_record
from covey.app.launch.launch_receipt import publish_receipt
from covey.app.launch_models import available_models, catalog_changed, run_choice
from covey.core.menu_choice import budget_effort, chosen_work_mode
from covey.app.launch import model_usage
from covey.app.topics import route_locked, topic_target
from covey.core.jobs import topic_job_records, upsert_job_record
from covey.core.topics import load_topic, mark_home, read_topic, start_marks, topic_label, topic_title, workspace_locked
from covey.core.statuses import WORKTREE_STATUS
from covey.app.launch.launch import (CLOSED, LATEST_DEFAULTS, card_selection, chat_defaults_path, form_draft,
                              rebuild_launch_card, selected_effort, stale_form)

OWNER_ONLY_PATH = '仅机器人的使用者可以填写其他目录，请选择已保存的工作区'  # A group member's, said on the card (app/access.py).
RUN_MODE_INVALID = '运行方式只能是原目录或独立 worktree'
RESTART_ABANDONED = '服务重启时 worktree 尚未创建完成'


def home_selection(ctx) -> str:
    """Where a new topic starts (docs/configuration.md 主目录与常用路径: one way to start, no workspace to pick): the
    home, the service's ``--workdir`` (``ctx.default_workdir``), resolved (core/home.py ``resolved``). Never a device
    (用户 D2Y4T, core/devices.py START_RETIRED): a topic uses one from the home (``covey device``)."""
    return str(homes.resolved(ctx))


def home_binding(ctx) -> tuple:
    """(workspace name, core/devices.py Binding) of ``home_selection``: what a new topic's topic.json records
    (``workspace_name`` and ``workdir`` as before, so an older release's task runner reads it). The home itself is not
    looked up in the workspace list: its name is its directory's and workspace-config.json is neither read nor written."""
    home = Path(home_selection(ctx))
    return home.name or 'root', devices.Binding(home, '', '', str(home))


def run_in_background(target, *args):
    threading.Thread(target=target, args=args, daemon=True, name='launch-worktree').start()


SWITCH_WAIT = 3.0


def follow_model_switch(ctx, event, wait=None):
    """A 开始任务 click on the form a model switch replaces counts for its replacement.

    The client can show the old card for a few seconds after the switch, and a
    click can land while the replacement is still being published. The user has
    already picked the model, so wait briefly (``wait`` seconds, SWITCH_WAIT unless
    given) for the switch and start from the form it produced. Directory-picker
    replacements are not followed."""
    action = event.get('action_name')
    if not isinstance(action, str) or not action.startswith(SUBMIT_PREFIX):
        return event
    token, hops = action[len(SUBMIT_PREFIX):], 0
    deadline = time.monotonic() + (SWITCH_WAIT if wait is None else wait)
    while hops < 8 and re.fullmatch('[0-9a-f]{24}', token):
        try:
            record = read_json(ctx.state_dir / 'launch-forms' / (token + '.json'))
        except (OSError, ValueError):
            break
        if record.get('status') == 'replaced' and isinstance(record.get('replaced_by'), str):
            token, hops = record['replaced_by'], hops + 1
        elif record.get('status') == 'ready' and record.get('config_pending') and time.monotonic() < deadline:
            time.sleep(0.1)
        else:
            break
    return {**event, 'action_name': SUBMIT_PREFIX + token}


def switch_pending(ctx, event) -> bool:
    """Whether the form a 开始任务 click ends up on (``follow_model_switch``, not waiting) still has a model switch being
    published (``config_pending``): the click then waits for it (``submit_launch_form``)."""
    action = follow_model_switch(ctx, event, wait=0).get('action_name')
    if not isinstance(action, str) or not action.startswith(SUBMIT_PREFIX):
        return False
    token = action[len(SUBMIT_PREFIX):]
    if not re.fullmatch('[0-9a-f]{24}', token):
        return False
    try:
        record = read_json(ctx.state_dir / 'launch-forms' / (token + '.json'))
    except (OSError, ValueError):
        return False
    return record.get('status') == 'ready' and bool(record.get('config_pending'))


def submit_launch_form(app, ctx, event):
    if switch_pending(ctx, event):
        # The model switch the click's form waits for is still being published: the click is acknowledged now and
        # starts from the form the switch produces once it is out, in the topic's follow-ups, where waiting for it
        # (``follow_model_switch``, up to SWITCH_WAIT) holds no click. Its refusal is said as the click's.
        after_ack(functools.partial(start_launch_form, app, ctx, event))
        return True
    return start_launch_form(app, ctx, event)


def start_launch_form(app, ctx, event):
    """``submit_launch_form`` once no switch is waited for in the click: the form the click counts for (``follow_model_switch``)
    started, its cards and the topic's waiting messages after the acknowledgement. False when the click is no 开始任务."""
    event = follow_model_switch(ctx, event)
    outcome = _submit_launch_form(app, ctx, event)
    if not outcome:
        return False
    path = ctx.state_dir / 'launch-forms' / (event['action_name'][len(SUBMIT_PREFIX):] + '.json')
    if outcome == 'worktree':
        # A checkout takes seconds to tens of seconds on the NAS. One consumer
        # handles every card click, so the click only switches this card.
        run_in_background(finish_worktree_launch, app, ctx, path)
        publish_preparing(app, ctx, path)
    elif outcome in (True, 'started'):
        # Once more after the bound topic's own: this retries a receipt that did not go out (a
        # repeated click included); nothing when it did. Queue persistence is authoritative; a
        # cosmetic update cannot undo it.
        after_ack(functools.partial(publish_receipt, app, ctx, path), beside=True)
    if outcome == 'started':
        # A click again on a started topic's card also queues what its first click's follow-up left
        # waiting (it failed, or a restart came first): "请稍后重试" then means what it says.
        after_ack(functools.partial(app.submission.release_waiting, ctx, event['chat_id']))
    return True


def launch_in_progress(ctx):
    """The token of this topic's launch that is still creating its worktree, or ''."""
    token = read_topic(ctx).get('launching') or ''
    try:
        record = read_json(ctx.state_dir / 'launch-forms' / (token + '.json')) if token else {}
    except (OSError, ValueError):
        return ''
    return token if record.get('status') == WORKTREE_STATUS else ''


def _mark_launching(ctx, token):
    with LOCK:
        topic = read_topic(ctx)
        if token:
            topic['launching'] = token
        else:
            topic.pop('launching', None)
        save_record(ctx.history_path.parent / 'topic.json', topic)


def _submit_launch_form(app, ctx, event):
    action = event.get('action_name') or ''
    if not isinstance(action, str) or not action.startswith(SUBMIT_PREFIX):
        return False
    token = action[len(SUBMIT_PREFIX):]
    if not re.fullmatch('[0-9a-f]{24}', token):
        raise ValueError('选择卡无效，请在主聊天重新发送任务')
    path = ctx.state_dir / 'launch-forms' / (token + '.json')
    started = time.monotonic()
    submitted_at = time.time()
    # The topic lock orders this start with the topic's other submissions; LOCK is taken only
    # for each rewrite, so publishing cards here never holds up other topics.
    with resource_lock(LAUNCH_FORM_LOCK, path), topic_lock(ctx):
        try:
            record = read_json(path)
        except (OSError, ValueError):
            raise ValueError('选择卡已失效，请在主聊天重新发送任务') from None
        started_already = _launch_record_state(ctx, event, record)
        if started_already:
            return started_already
        fields = _launch_fields(event)
        model_key, choice = _launch_model(app, ctx, event, record, token)
        effort, preference_effort = _launch_effort(record, choice, fields)
        name, (model, effort) = choice['harness'], run_choice(choice, effort)
        work_mode = chosen_work_mode(choice, record.get('selected_work_mode'))
        selection, run_mode, device = _launch_workspace(record, fields)
        if device:
            # An older card's 执行设备 row (D2Y4T): no new topic starts on a device; its other choices are kept on the card.
            raise ValueError(devices.START_RETIRED + '；任务还没开始，把设备选回「本机」再点开始')
        if str(fields.get('path') or '').strip() and not app.runtime.access.is_owner(event.get('operator_id', '')):
            raise ValueError(OWNER_ONLY_PATH)  # A typed path is added to the saved workspaces.
        # Validate all user choices before changing a route or queue.
        if record['new_topic'] or route_locked(ctx) or workspace_locked(ctx):
            raise ValueError('本话题配置已固定；新任务请在主聊天发送消息')
        if not _waiting_jobs(ctx, event['chat_id']):
            raise ValueError('本话题没有待启动的消息，请先发送任务')
        timing.mark('checked')
        # A card of the home start names no workspace: the topic starts in the home (``home_binding``).
        workspace, binding = (resolve_binding(ctx.state_dir, ctx.default_workdir, selection) if selection
                              else home_binding(ctx))
        source = binding.workdir
        from covey.app.launch.launch import check_execution_target
        check_execution_target(str(source), name, run_mode)
        if binding.device:
            # An older card's workspace on a device (D2Y4T): refused like its 执行设备 row.
            raise ValueError(devices.START_RETIRED + '；任务尚未启动，请换一个本机的工作区')
        plan = {'harness': name, 'model': model, 'effort': effort, 'label': choice['label'], 'work_mode': work_mode,
                'model_key': model_key, 'preference_effort': preference_effort,
                'workspace': workspace, 'source': str(source), 'run_mode': run_mode,
                # A card of the home start: the topic starts in the home (core/topics.py mark_home).
                **({'home_start': True} if not selection and run_mode == 'direct' else {}),
                'chat_id': event['chat_id'], 'submitted_at': submitted_at,
                'topic': topic_label(ctx.state_dir, ctx.topic_id)}
        if choice.get('work_modes'):
            plan['work_modes'] = True  # Its receipt names the mode, the default too (Focus).
        if run_mode == 'worktree':
            # Only the checkout is slow; a directory outside git is refused now.
            plan['worktree'] = plan_topic_worktree(source, ctx.topic_id)
            record.update(status=WORKTREE_STATUS, pending=plan)
            save_record(path, record)
            _mark_launching(ctx, token)
            app.runtime.log(f'launch form accepted harness={name} run_mode=worktree '
                    f'elapsed_ms={(time.monotonic() - started) * 1000:.0f}')
            return 'worktree'
        _start_topic(app, ctx, path, record, plan, source, '')
    app.runtime.log(f'launch form submitted harness={name} new_topic={record["new_topic"]} '
            f'elapsed_ms={(time.monotonic() - started) * 1000:.0f}')
    return True


def _launch_record_state(ctx, event, record):
    """'started' or 'creating' when an earlier click already started this form (a repeated callback
    must never create or enqueue twice); None when this click may start it; ValueError otherwise."""
    if record.get('topic_id') != ctx.topic_id or record.get('chat_id') != event.get('chat_id'):
        raise ValueError('选择卡不属于当前话题')
    if record.get('message_id') and record['message_id'] != event.get('message_id'):
        raise ValueError('选择卡来源不匹配')
    if record.get('status') == 'done':
        return 'started'
    if record.get('status') == WORKTREE_STATUS:
        return 'creating'  # The first click is still creating the worktree.
    if record.get('status') == 'publishing':
        raise ValueError('配置正在准备，请稍后点击开始；任务尚未启动')
    if record.get('status') == CLOSED:
        raise ValueError('本话题已结束，未启动任务；新任务请在主聊天发送消息')
    if stale_form(record):
        raise StaleCard()
    if record.get('status') != 'ready' or record.get('picker'):
        raise ValueError('请在最新选择表单中开始任务；选目录时先点击“使用所选目录”或“返回”。')
    current = read_topic(ctx)
    if (record.get('binding_revision') != current.get('binding_revision', 1)
            or record.get('harness_id') != current.get('harness_id')):
        raise ValueError('选择卡已过期，请使用本话题最新的选择卡')
    if launch_in_progress(ctx):
        raise ValueError('本话题正在创建独立 worktree，完成后任务会自动开始')
    return None


def _launch_fields(event):
    fields = form_fields(event)
    if fields is None:
        raise ValueError('表单内容无效，请重新选择')
    return fields


def _launch_model(app, ctx, event, record, token):
    """(model key, catalogue entry) the form selected, still the same in the live catalogue; a
    form whose catalogue was refreshed gets a new selection card."""
    model_key = record.get('selected_model')
    choice = record['models'].get(model_key)
    if not choice:
        app.submission.selection_card(ctx, event['chat_id'], 'refresh-' + token)
        raise ValueError('模型目录已刷新，请在新选择卡中选择模型')
    # A form sent before one entry per model names a preset the menu no longer lists alone.
    if catalog_changed(choice, available_models(app.topics, ctx).get(model_key)):
        raise ValueError('模型或预算目录已更新，请重新打开配置后选择')
    return model_key, choice


def _launch_effort(record, choice, fields):
    """(effort to run with, effort to remember as the preference) of the form's selection."""
    preference_effort = selected_effort(record, fields.get('effort'))
    effort = budget_effort(choice, preference_effort)  # 'default': the selected backend's native default.
    levels = budgets.of(choice).levels
    if not isinstance(effort, str) or (effort and effort not in levels):
        raise ValueError('该模型不支持此推理强度，可选：模型默认' + ''.join(' / ' + e for e in levels))
    return effort, preference_effort


def _launch_workspace(record, fields):
    """(workspace selection, run mode, device) the form submitted. The selection is '' for a card of the home start, which
    names no workspace (``device``: the 执行设备 row's alias of a card sent before D2Y4T, '' for 本机; one chosen is
    refused); a card sent before it (a record or a click that names a workspace or a typed path) keeps its own and starts
    there, in its run mode."""
    custom_path = fields.get('path', '')
    if not isinstance(custom_path, str):
        raise ValueError('路径必须是文本')
    # A compact card records its selects as they change; the form holds no select.
    defaults = record.get('form_defaults', {}) if record.get('compact') else {}
    selection = custom_path.strip() or fields.get('workspace') or defaults.get('workspace') or ''
    if not isinstance(selection, str):
        raise ValueError('请选择工作区')
    device = defaults.get('device') or ''
    if not isinstance(device, str):
        raise ValueError('这台设备不在设备名单里')
    # Cards published before the field existed submit without it.
    run_mode = fields.get('run_mode') or defaults.get('run_mode') or 'direct'
    if not isinstance(run_mode, str) or run_mode not in RUN_MODES:
        raise ValueError(RUN_MODE_INVALID)
    return selection.strip(), run_mode, ('' if selection.strip() else device)


def _waiting_jobs(ctx, chat_id):
    return topic_job_records(ctx.state_dir, ctx.topic_id, chat_id=chat_id, status='waiting_workspace')


def _start_topic(app, ctx, path, record, plan, directory, branch):
    """Bind the topic and queue its waiting messages; the caller holds the form lock and the topic lock."""
    mode = {'work_mode': plan['work_mode']} if plan.get('work_mode') else {}

    def bound():
        # The binding decides it: the form is done, and a click on it again only repaints the
        # receipt. The receipt is written beside the task cards, not before them: first, it held them
        # 0.4 s (S35). A worktree's launch, off the click, still writes it first.
        timing.mark('bound')
        record.pop('pending', None)
        record.update(status='done', selection={
            'topic': plan['topic'], 'model_label': plan['label'], 'effort': plan['effort'] or '模型默认', **mode,
            'workspace': plan['workspace'], 'workdir': plan['source'] if plan.get('device') else str(directory), 'run_mode': plan['run_mode'], 'branch': branch,
            **({'work_modes': True} if plan.get('work_modes') else {}),
        })
        save_record(path, record)
        after_ack(functools.partial(publish_receipt, app, ctx, path), beside=True)
    _bind_topic(app, ctx, plan, directory, on_bound=bound)
    remember_launch(ctx.state_dir, plan['chat_id'], {**plan, 'workdir': plan['source']}, form=path.stem, log=app.runtime.log)


def _bind_topic(app, ctx, plan, directory, *, on_bound=None):
    """Bind the topic as ``plan`` says (its Harness, model, budget, work mode; a home start marked) in ``directory`` and
    queue its waiting messages; ``on_bound()`` once the binding is saved. The caller holds the topic lock (and a launch
    card's, its form lock). ValueError when nothing waits or the topic started meanwhile."""
    chat_id, name = plan['chat_id'], plan['harness']
    # Messages sent while a worktree was being created wait with the first one.
    pending = _waiting_jobs(ctx, chat_id)
    if not pending:
        raise ValueError('本话题没有待启动的消息，请先发送任务')
    target_app = app.topics.apps[name]
    target = app.topics.select_harness(ctx, chat_id, name)
    # '' for the default mode, so a default-mode or no-mode binding is written as before work modes.
    mode = {'work_mode': plan['work_mode']} if plan.get('work_mode') else {}
    # Its slug's title read before LOCK (rule 2: no history read under it).
    title = topic_title(ctx.state_dir, ctx.topic_id) if plan.get('home_start') else ''
    # The home it starts in and the outputs template it starts with, read before LOCK too (core/topics.py start_marks).
    marks = start_marks(ctx.state_dir, directory) if plan.get('home_start') else {}
    # One topic is the authority for future messages, including after restart.
    pending_council = None
    with LOCK:
        topic = read_topic(target)
        topic.pop('launching', None)
        topic.pop('work_mode', None)
        topic.update(model=plan['model'], effort=plan['effort'], model_settings_snapshot=True, **mode)
        if plan.get('home_start'):  # Once, with its start and slug: its outputs directory never moves after (app/turns/home_turn.py).
            mark_home(topic, title=title, now=plan['submitted_at'], **marks)
        origin = topic.get('origin') if isinstance(topic.get('origin'), dict) else None
        launch_cfg = origin.get('launch') if isinstance(origin, dict) and isinstance(origin.get('launch'), dict) else None
        if isinstance(launch_cfg, dict) and isinstance(launch_cfg.get('council'), dict):
            raw_c = launch_cfg.get('council')
            if isinstance(raw_c.get('payload'), dict):
                pending_council = dict(raw_c)
                launch_cfg.pop('council', None)
        save_record(target.history_path.parent / 'topic.json', topic)
    placeholder_key = None
    if pending_council is not None:
        ph_mid = str(pending_council.get('placeholder_message_id') or '')
        ordered_pending = sorted(pending, key=lambda r: int(r.get('job_id') or 0))
        matched = next(
            (j for j in ordered_pending if ph_mid and (j.get('message_id') == ph_mid or j.get('key') == ph_mid)),
            None,
        )
        if matched is None:
            matched = next(
                (j for j in ordered_pending if str(j.get('message_id') or '').startswith('main-')),
                None,
            )
        if matched is None:
            matched = ordered_pending[0]
        placeholder_key = matched['key']
    for job in pending:
        if placeholder_key is not None and job['key'] == placeholder_key:
            upsert_job_record(ctx.state_dir, job['key'], backend=name, harness_id=name,
                              status='cancelled', cancel_requested_by='council_launch',
                              timings={'submitted': plan['submitted_at']},
                              binding_revision=topic['binding_revision'], model=plan['model'], effort=plan['effort'],
                              model_settings_snapshot=True, **mode)
        else:
            upsert_job_record(ctx.state_dir, job['key'], backend=name, harness_id=name,
                              timings={'submitted': plan['submitted_at']},
                              binding_revision=topic['binding_revision'], model=plan['model'], effort=plan['effort'],
                              model_settings_snapshot=True, **mode)
    has_other_pending = any(job['key'] != placeholder_key for job in pending)
    result = target_app.submission.start_workspace(target_app.models.configured_context(target), chat_id, plan['workspace'],
                                        directory=directory, on_bound=on_bound,
                                        release=(pending_council is None or has_other_pending))
    if result:
        raise ValueError(result)
    if pending_council is not None:
        def _start_deferred_council():
            import importlib

            env = getattr(app.topics, 'butler_env', None)
            if env is None:
                app.runtime.log(f'deferred council skipped topic={ctx.topic_id[-8:]}: butler_env unavailable')
                return
            start_fn = getattr(env, 'council_start', None)
            if not callable(start_fn):
                start_fn = importlib.import_module('covey.app.model_council').start_council
            touch = getattr(env, 'web_touch', None)
            on_update = (lambda: touch(ctx.topic_id)) if callable(touch) else None
            c_workdir = None if plan.get('device') else Path(directory)
            suffix = str(ctx.topic_id or '')[-12:] or 'launch'
            try:
                start_fn(
                    env,
                    target_app,
                    ctx.state_dir,
                    chat_id,
                    ctx.topic_id,
                    str(pending_council.get('op_id') or f'launch-{suffix}'),
                    dict(pending_council['payload']),
                    topic_title=str(pending_council.get('topic_title') or topic.get('title') or ''),
                    workdir=c_workdir,
                    message_id_override=str(pending_council.get('message_id_override') or f'cp-lc-{suffix}'),
                    council_id_override=str(pending_council.get('council_id_override') or f'mc-lc-{suffix}'),
                    tolerate_unavailable=True,
                    skip_history_user=True,
                    default_preset='debate',
                    on_update=on_update,
                )
            except Exception as exc:  # noqa: BLE001 - launch binding succeeded; surface council failure cleanly
                app.runtime.log(f'deferred council start failed topic={ctx.topic_id[-8:]}: {type(exc).__name__}: {exc}')
                try:
                    app.messenger.reply(
                        target,
                        chat_id,
                        f'工作区已就绪，但多模型讨论室未能自动拉起：{exc}',
                        app.key('launch-council-failed', suffix),
                        voice=app.voice,
                    )
                except Exception:  # noqa: BLE001
                    pass

        after_ack(_start_deferred_council)


def start_at_once(app, ctx, chat_id, message_id, *, allow_draft=False) -> bool:
    """Start a new topic as its launch card would preselect it, without the card (app/access.py starts_at_once).
    The topic starts in the home with the preselected model, budget and work mode (``card_selection``: the chat's last
    开始任务, the 新话题 page, the chat's usual budget), its waiting messages are queued (``_bind_topic``) and the choice
    is kept as the chat's last 开始任务 (``remember_launch``). False, with nothing changed, where the card has to ask:
    no menu yet, no budget to preselect, a saved launch draft (unless ``allow_draft`` is True, as when the butler's
    topic_send unsticks a waiting topic), or a topic bound or launching already. ``app``: what has the Bridge's
    ``topics`` and ``runtime`` (app/submission.py Submission, whose publish_submission calls it holding the topic lock)."""
    started = time.monotonic()
    topic = read_topic(ctx)
    if (route_locked(ctx) or workspace_locked(ctx) or topic.get('launching')
            or (not allow_draft and (topic.get('origin') or {}).get('launch'))
            or not _waiting_jobs(ctx, chat_id)):
        return False
    selection = card_selection(app.topics, ctx, chat_id, {'device': ''})
    choice = selection.choices.get(selection.model)
    if not choice or not selection.effort or choice.get('harness') not in app.topics.apps:
        app.runtime.log(f'topic not started at once: {"no budget preselected" if choice else "no model on the menu"}; '
                        f'launch card instead')
        return False
    effort = budget_effort(choice, selection.effort)
    if not isinstance(effort, str) or (effort and effort not in budgets.of(choice).levels):
        return False
    name, (model, effort) = choice['harness'], run_choice(choice, effort)
    workspace, binding = home_binding(ctx)
    plan = {'harness': name, 'model': model, 'effort': effort, 'label': choice['label'],
            'work_mode': chosen_work_mode(choice, selection.work_mode), 'model_key': selection.model,
            'preference_effort': selection.effort, 'workspace': workspace, 'source': str(binding.workdir),
            'run_mode': 'direct', 'home_start': True, 'chat_id': chat_id, 'submitted_at': time.time(),
            'topic': topic_label(ctx.state_dir, ctx.topic_id)}
    try:
        _bind_topic(app, ctx, plan, binding.workdir)
    except ValueError as exc:
        app.runtime.log(f'topic not started at once: {exc}')
        return False
    remember_launch(ctx.state_dir, chat_id, {**plan, 'workdir': plan['source']}, form='at-once-' + str(message_id)[-24:],
                    log=app.runtime.log)
    app.runtime.log(f'topic started at once harness={name} model={model} '
                    f'elapsed_ms={(time.monotonic() - started) * 1000:.0f}')
    return True


def remember_launch(state_dir, chat_id, plan, *, form, log):
    """A launch's choices kept for the next one: the chat's usage (app/launch/model_usage.py) and its last 开始任务
    (``launch_defaults``, and the Bridge's latest). The launch card's 开始任务 and the web page's launch (app/web/web_launch.py)
    both keep them here; a failure to save is logged, the launch is done already."""
    mode = {'work_mode': plan['work_mode']} if plan.get('work_mode') else {}
    try:
        model_usage.record(state_dir, chat_id, plan['model_key'], plan['preference_effort'], plan.get('work_mode') or '',
                           'launch', form=form)
    except OSError as exc:
        log(f'model usage save failed: {type(exc).__name__}; submission already completed')
    # Each is replaced whole: concurrent launches leave the latest, and nothing is read back first.
    defaults = {'model_choice': plan['model_key'], 'effort': plan['preference_effort'], 'workdir': plan['workdir'], **mode}
    for path, value in ((chat_defaults_path(state_dir, chat_id), {**defaults, 'chat_id': chat_id}),
                        (Path(state_dir) / LATEST_DEFAULTS, defaults)):
        try:
            save_record(path, value)
        except OSError as exc:
            log(f'launch preference save failed: {type(exc).__name__}; submission already completed')


def publish_preparing(app, ctx, path):
    """Replace the whole launch card with a note while its worktree is created."""
    try:
        with resource_lock(LAUNCH_FORM_LOCK, path):
            record = read_json(path)
            if record.get('status') != WORKTREE_STATUS or not record.get('card_id'):
                return  # Already started or failed: that card replaces this one.
            replace_form_card(ctx, path, record, dict(record), build_preparing_card(record['pending']),
                              app.messenger, 'launch-preparing')
    except Exception as exc:
        app.runtime.log(f'launch preparing card unavailable: {type(exc).__name__}')


def finish_worktree_launch(app, ctx, path):
    started = time.monotonic()
    created = None
    try:
        plan = read_json(path)['pending']
        directory, branch = add_topic_worktree(plan['worktree'])
        created = plan['worktree']
        with resource_lock(LAUNCH_FORM_LOCK, path), topic_lock(ctx):
            record = read_json(path)
            if record.get('status') != WORKTREE_STATUS:
                app.runtime.log(f'launch worktree created after its form closed status={record.get("status")}')
                return
            _start_topic(app, ctx, path, record, plan, directory, branch)
    except Exception as exc:  # noqa: BLE001 - every failure must give the card back
        app.runtime.log(f'launch worktree failed: {type(exc).__name__} elapsed_ms={(time.monotonic() - started) * 1000:.0f}')
        abandon_worktree_launch(app, ctx, path, str(exc) if isinstance(exc, ValueError) else
                                f'内部错误（{type(exc).__name__}）', created)
        return
    app.runtime.log(f'launch form submitted harness={plan["harness"]} run_mode=worktree '
            f'elapsed_ms={(time.monotonic() - started) * 1000:.0f}')
    publish_receipt(app, ctx, path)


def abandon_worktree_launch(app, ctx, path, reason, created=None):
    """Nothing was queued: give the topic a fresh launch card that keeps its choices."""
    kept = f'；已创建的 worktree 保留在 {created["dest"]}（分支 {created["branch"]}），可手动删除' if created else ''
    with resource_lock(LAUNCH_FORM_LOCK, path):
        with LOCK:
            record = read_json(path)
            if record.get('status') != WORKTREE_STATUS:
                return
            record['status'] = 'worktree_failed'
            save_record(path, record)
            if read_topic(ctx).get('launching') == path.stem:
                _mark_launching(ctx, '')
        restored = False
        try:
            # The workspace that was resolved, including a path typed into the form.
            draft = form_draft(record)
            draft['workspace'] = (record.get('pending') or {}).get('workspace') or draft.get('workspace')
            draft['expanded'] = True  # Unfolded: retrying likely means another run mode or workspace.
            restored = rebuild_launch_card(app.topics, ctx, path, record, draft, kind='launch-retry',
                                           notice=f'任务未启动：{reason}{kept}', harness_id=read_topic(ctx)['harness_id'],
                                           status=None, follow=False)
        except Exception as exc:  # noqa: BLE001
            app.runtime.log(f'launch card not restored: {type(exc).__name__}')
    app.messenger.reply(ctx, record['chat_id'],
        f'独立 worktree 未就绪，任务尚未启动：{reason}{kept}。'
        + ('配置卡已恢复，可重试或改用原目录。' if restored else '在本话题回复任意消息可重新显示配置卡。'),
        app.key('launch-worktree-failed', path.stem), voice=app.voice)


def _form_status(path):
    """The status of the launch form at ``path``, None when it cannot be read as one."""
    try:
        form = read_json(path)
    except (OSError, ValueError):  # recover_worktree_launches reads it again and logs why
        return None
    return form.get('status') if isinstance(form, dict) else None


def recover_worktree_launches(topics, ctx):
    """A restart stopped these checkouts; none queued a task, so each topic gets its card back."""
    folder = ctx.state_dir / 'launch-forms'
    paths = sorted(folder.glob('*.json')) if folder.exists() else []
    # Which still create a worktree, read many at a time (one by one 718 forms took 1.6 s on NAS, T648). Each of those is
    # read again below, as before, and so is one this could not read, for its failure to be logged as before.
    for path, status in zip(paths, read_each(paths, _form_status)):
        if status is not None and status != WORKTREE_STATUS:
            continue
        try:
            record = read_json(path)
            if record.get('status') != WORKTREE_STATUS:
                continue
            topic = load_topic(ctx.state_dir, record['topic_id'])
            app = topics.apps.get(topic['harness_id'])
            if app is None:
                # A topic on a Harness since retired has no app of its own: another one carries the form back (as
                # app/topics.py switch_target does). Left "creating a worktree" for good, it held every later deploy and
                # rollback back (service/manager.py restart_refusals).
                app = topics.apps[topics.default] if topics.default in topics.apps else next(iter(topics.apps.values()))
            target = topic_target(app, record['chat_id'], topic)
            plan = record.get('pending') or {}
            left = plan.get('worktree') if Path(plan.get('worktree', {}).get('dest', '/nonexistent')).exists() else None
            abandon_worktree_launch(app, target, path, RESTART_ABANDONED, left)
        except Exception as exc:  # noqa: BLE001 - one record never blocks startup
            topics.runtime.log(f'launch worktree recovery failed: {type(exc).__name__}')
