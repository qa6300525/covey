"""The rules of 配置 on the web page's 设置 (app/web/web_settings.py): what a choice on a row of the butler's settings saves
(``SettingsRules.changes``), when it takes effect (``takes_effect``) and what the page says once it is saved (``saved_notice``).
The rows themselves are cards/settings_rows.py's. The settings are read from core/butler_settings.py and written only by its
``update``, so whatever reads them (the butler, the leads, the launch card, the page) sees what holds now. The butler only reads
them; the owner changes them on the page.

The Feishu 设置 card that once drew these rows was taken out: settings are changed on the web page's 设置 alone, and a click on an
older card gets app/card_actions.py SETTINGS_RETIRED.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Callable, NamedTuple

from covey.app import butler_harness
from covey.app.launch_models import available_models, provider_name
from covey.core.menu_choice import (budget_effort, butler_harnesses, default_entry, entry_of, explicit,
                                    model_provider, models_of, plain_budget, tiers)
from covey.app.butler.butler_model_choice import resolve
from covey.cards.settings_rows import (ASSIST, ASSIST_EFFORT, ASSIST_MODEL, ASSIST_PROVIDER, AUTO_CAP, AUTO_UPGRADE,
                                       AUTONOMY_KINDS, AUTONOMY_MODE, BUSY_WAIT, WAIT_REMIND,
                                       BACKUP_EFFORT, BACKUP_HARNESS, BACKUP_MODEL, BACKUP_OFF, BACKUP_PROVIDER,
                                       COMPACT, DIGEST_TIMES, EFFORT, HARNESS, MODE_KINDS, MODEL, NIGHT_AUTO_ADVANCE,
                                       MODEL_FOLLOW, NOTE_LENGTH, PROVIDER, QUIET_HOURS,
                                       REPLY_DOC, RETIRED_KINDS, SUBAGENTS,
                                       TOPIC_EFFORT, TOPIC_HARNESS, TOPIC_MODEL, TOPIC_PROVIDER,
                                       CLAUDE, follow_text, LEAD_KINDS)
from covey.cards.launch_config import effort_choices
from covey.core import butler, butler_settings, night_auto_advance, projects, wait_remind
from covey.core.providers import provider_of
from covey.core.butler_settings import FallbackChoice, SUBAGENTS as SUBAGENT_MODES
from covey.core.state import read_object
from covey.core.workspaces import config_path

BUTLER, TOPIC = 'main', 'topic'  # The scopes of a row (ROW_CHANGES): the butler's own and the leads', a new topic's or bot-wide.
ASSIST_SCOPE = 'assist'  # The scope of 辅助模型's 供应商, 模型 and 思考预算 rows (ROW_CHANGES).
BACKUP_SCOPE = 'backup'  # The scope of 管家与负责人备用's Harness, 供应商, 模型 and 思考预算 rows (ROW_CHANGES).
# Said on the page once a setting was saved (docs/ui.md 5.2: 保存后用一句灰字回执), by the scope of the row (ROW_CHANGES).
SAVED = {BUTLER: '已保存：管家下一轮起照这个来。', TOPIC: '已保存：之后新开的话题照这个来。'}
SAVED_NOTE = '已保存。'  # A workspace's 用途 (``notes``), and a row whose scope says nothing more.
# A row whose change waits for the butler to be idle and starts a new session (app/butler/butler.py write_topic).
SAVED_NEW_SESSION = '已保存：管家手上这一轮做完后换过去，开一个新会话，最近的对话会带上。'
# The same two with COVEY_PROJECTS=1: the projects' leads run on the butler's setting (app/project/lead_harness.py follow).
SAVED_ROLES = '已保存：管家和各专项的负责人下一轮起照这个来。'
SAVED_ROLES_SESSION = '已保存：管家和各专项的负责人手上这一轮做完后换过去，各开一个新会话，最近的对话会带上。'
SAVED_OF = {HARNESS: SAVED_NEW_SESSION,
            **dict.fromkeys((ASSIST, ASSIST_PROVIDER, ASSIST_MODEL, ASSIST_EFFORT), '已保存：辅助模型下一次调用起照这个来。')}
# When a row's change takes effect, in a few words: the grey line under it on the web page's 设置 (app/web/web_settings.py ``row``'s
# ``when``). The same as its saved notice says (saved_notice), shorter.
WHEN_TOPIC = '之后新开的话题生效，已有的话题不变'
WHEN_BUTLER, WHEN_ROLES = '管家下一轮起生效', '管家和负责人下一轮起生效'
WHEN_BUTLER_HARNESS, WHEN_ROLES_HARNESS = '管家手上这一轮做完后换，开新会话', '管家和负责人手上这一轮做完后换，各开新会话'
WHEN_ASSIST = '辅助模型下一次调用起生效'
WHEN_BACKUP = '立即生效，仅管家和负责人主力模型撞额度或持续限流时启用'
SAVED_BACKUP = '已保存：管家与负责人备用已更新，仅在管家和负责人主力模型受限时启用。'
# 子 Agent is bot-wide: every Claude Code turn's claude reads it when it starts (backends/claude/subagents.py), a lead's too
# with COVEY_PROJECTS=1; a turn on another Harness has none.
WHEN_SUBAGENTS = '用 Claude Code 的话题和管家下一轮起生效'
WHEN_DIGEST_TIMES = '立即生效，按北京时间到点发早晚汇总'
SAVED_DIGEST_TIMES = '已保存：早晚汇总时间已更新，立即生效。'
WHEN_QUIET_HOURS = '立即生效，夜间非紧急提醒会攒到白天再发'
SAVED_QUIET_HOURS = '已保存：夜间免打扰时段已更新，立即生效。'
WHEN_AUTO_UPGRADE = '立即生效，按北京时间每天空闲时检查并自动升级'
# 夜间自动推进 (core/night_auto_advance.py): the cards waiting in a 托管时段 are stamped (one already waiting when it opens, with its
# whole wait from then: ``retroactive_stamp``); turned off, the stamped ones stop too.
WHEN_NIGHT_AUTO = '托管时段里等你回的问题卡生效，开窗前就在等的从开窗起算；关掉立即生效'
SAVED_NIGHT_AUTO = '已保存：夜间自动推进已更新，托管时段里等你回的问题卡照这个来。'
SAVED_AUTO_UPGRADE = '已保存：定时自动升级时间已更新，立即生效。'
# 托管模式 (core/night_auto_advance.py): a mode turned on stamps the cards waiting for the owner, their whole wait from then; one
# turned off or over stops the stamped ones too. A new wait counts again from the change (MOVED), a new cap at the next answer.
WHEN_AUTONOMY = '等你回的问题卡从开启起算等待；回到严格手动立即生效，忙碌托管到点自动回到开启前的模式'
SAVED_AUTONOMY = '已保存：托管模式已更新，等你回的问题卡从现在起算等待。'
WHEN_AUTONOMY_ROW = '立即生效：已打上自动推进的卡按新设置重算'
SAVED_AUTONOMY_ROW = '已保存：已打上自动推进的卡按新设置重算。'
# 夜间自动推进's own row while 忙碌托管 is on: it changes only the mode 忙碌托管 returns to (night_auto_advance.py night_switch).
WHEN_NIGHT_AUTO_BUSY = '忙碌托管开着：这里只改它到点后回到的档'
SAVED_NIGHT_AUTO_BUSY = '已保存：忙碌托管到点后照这个来，忙碌托管开着时不变。'
# 超时提醒 (core/wait_remind.py): turned on, only cards that run over the wait from now on are told of, each once.
WHEN_WAIT_REMIND = '立即生效：之后超时没回的问题卡各提醒一次，开启前已经超时的不补提醒；免打扰时段里攒到白天'
SAVED_WAIT_REMIND = '已保存：超时提醒已更新，立即生效。'
WHEN_SUBAGENTS_ROLES = '用 Claude Code 的话题、管家和负责人下一轮起生效'
SAVED_SUBAGENTS = '已保存：用 Claude Code 的话题和管家下一轮起照这个来。'
SAVED_SUBAGENTS_ROLES = '已保存：用 Claude Code 的话题、管家和负责人下一轮起照这个来。'


def workspace_names(state_dir):
    """The saved workspaces' names in their order (core/workspaces.py), read only: [] before there is a list."""
    workspaces = read_object(config_path(Path(state_dir))).get('workspaces')
    return [str(name) for name in workspaces] if isinstance(workspaces, dict) else []


def offered(entry, effort, empty=True):
    """Whether the 思考预算 row of ``entry`` (a menu entry, or None) offers ``effort`` (cards/launch_config.py
    effort_choices: '' where ``empty``, the levels by name)."""
    return effort in dict(effort_choices(entry, empty=empty))


def kept(entry, effort, empty=True):
    """``effort`` where the newly chosen model ``entry`` offers it too; else '' (what the row's empty choice says)
    where ``empty``, else a level of its own (core/menu_choice.py plain_budget)."""
    if entry and offered(entry, effort, empty):
        return effort
    return plain_budget(entry, effort) if entry and not empty else ''


def new_budget(rows, entry):
    """The budget saved with the newly chosen model ``entry`` (kept), as the page saves a 思考预算 option."""
    effort = kept(entry, rows.effort, rows.empty)
    return rows.budget(entry, effort) if effort and entry else effort


class Rows(NamedTuple):
    """A page's Harness, 供应商, 模型 and 思考预算 rows as the row handlers (ROW_CHANGES) read and write them: 私聊默认's
    are the butler's own, 新话题默认's a new topic's."""
    harness: str  # '' none chosen: the 新话题默认 rows under it offer nothing.
    model: str
    effort: str
    empty: bool  # Whether the rows have an empty choice (新话题默认's: what it follows); 管家's name each.
    entry: Callable  # () -> the menu entry whose budgets the 思考预算 row offers (or None).
    budget: Callable  # (entry, option) -> the budget saved for a 思考预算 option.
    save: Callable  # (**fields) -> the settings fields that set them.


def pick_provider(rows, choices, option, state_dir):
    """供应商: a provider with its first model (the model id carries the provider: acme/gpt-6-astra), as on the launch
    card, and the budget where that model offers it too; '' (新话题默认 only) leaves the model to the default."""
    providers = tiers(choices, rows.harness)[1] if rows.harness else {}
    if not rows.harness or option and option not in providers or not option and not rows.empty:
        return None
    if option == model_provider(rows.harness, rows.model, choices):
        return {}
    first = next(iter(models_of(explicit(choices), rows.harness, option)), '') if option else ''
    if option and not first:
        return None
    return rows.save(model=first, effort=new_budget(rows, entry_of(choices, rows.harness, first)))


def pick_model(rows, choices, option, state_dir):
    """模型: any of the Harness's models by name (a card drawn before may list another provider's, or "Default
    (recommended)": no more), the budget where it offers it too; '' only on 新话题默认. The saved one again
    changes nothing."""
    if option == rows.model:
        return {}
    if not rows.harness or option and option not in models_of(explicit(choices), rows.harness) \
            or not option and not rows.empty:
        return None
    return rows.save(model=option, effort=new_budget(rows, entry_of(choices, rows.harness, option)))


def pick_effort(rows, choices, option, state_dir):
    """思考预算: a level by name ('' only on 新话题默认); 推荐 or 模型原生默认 of a page drawn before is no more.
    The saved one again changes nothing."""
    if option == rows.effort:
        return {}
    entry = rows.entry()
    if not offered(entry, option, empty=rows.empty):
        return None
    return rows.save(effort=rows.budget(entry, option))


def pick_harness(rows, choices, option, state_dir):
    """新话题默认's Harness: another one empties the model and budget."""
    if option and option not in tiers(choices, option)[0]:
        return None
    return rows.save(**({'harness': option} if option == rows.harness else {'harness': option, 'model': '', 'effort': ''}))


def pick_butler_harness(rows, choices, option, state_dir):
    """The butler's Harness: one that can run it (butler_harnesses); another one takes its first model by name and that model's budget
    (core/menu_choice.py plain_budget), so the rows say what the butler runs. The first of the butler order
    (app/butler_harness.py preferred: Claude Code) is saved as '', the default, with its model's Harness named
    (``model_harness``)."""
    if option == rows.harness:
        return {}
    if option not in butler_harnesses(choices):
        return None
    first = next(iter(models_of(explicit(choices), option)), '')
    entry = entry_of(choices, option, first)
    default = option == butler_harness.preferred()
    return {'harness': '' if default else option, 'model_harness': option if default else '', 'model': first,
            'effort': budget_effort(entry, plain_budget(entry, rows.effort)) if entry else ''}


def takes_effect(kind):
    """When a change of a row of ``kind`` takes effect (WHEN_*), '' for a kind this does not know; the butler's rows say the
    leads follow too with COVEY_PROJECTS=1, as saved_notice does."""
    if kind == SUBAGENTS:
        return WHEN_SUBAGENTS_ROLES if projects.enabled() else WHEN_SUBAGENTS
    if kind == DIGEST_TIMES:
        return WHEN_DIGEST_TIMES
    if kind == QUIET_HOURS:
        return WHEN_QUIET_HOURS
    if kind == AUTO_UPGRADE:
        return WHEN_AUTO_UPGRADE
    if kind == NIGHT_AUTO_ADVANCE:
        return WHEN_NIGHT_AUTO
    if kind in AUTONOMY_KINDS:
        return WHEN_AUTONOMY if kind == AUTONOMY_MODE else WHEN_AUTONOMY_ROW
    if kind == WAIT_REMIND:
        return WHEN_WAIT_REMIND
    if kind in (ASSIST, ASSIST_PROVIDER, ASSIST_MODEL, ASSIST_EFFORT):
        return WHEN_ASSIST
    if kind in (BACKUP_HARNESS, BACKUP_PROVIDER, BACKUP_MODEL, BACKUP_EFFORT):
        return WHEN_BACKUP
    scope = ROW_CHANGES.get(kind, (None,))[0]
    if scope == BUTLER:
        roles = projects.enabled()
        if kind == HARNESS:
            return WHEN_ROLES_HARNESS if roles else WHEN_BUTLER_HARNESS
        return WHEN_ROLES if roles else WHEN_BUTLER
    return WHEN_TOPIC if scope == TOPIC else ''


def saved_notice(kind):
    """What the page says once a row of ``kind`` was saved (SAVED_OF, else its scope's SAVED); the butler's
    rows say the leads follow too with COVEY_PROJECTS=1 (SAVED_ROLES)."""
    if kind == SUBAGENTS:
        return SAVED_SUBAGENTS_ROLES if projects.enabled() else SAVED_SUBAGENTS
    if kind == DIGEST_TIMES:
        return SAVED_DIGEST_TIMES
    if kind == QUIET_HOURS:
        return SAVED_QUIET_HOURS
    if kind == AUTO_UPGRADE:
        return SAVED_AUTO_UPGRADE
    if kind == NIGHT_AUTO_ADVANCE:
        return SAVED_NIGHT_AUTO
    if kind in AUTONOMY_KINDS:
        return SAVED_AUTONOMY if kind == AUTONOMY_MODE else SAVED_AUTONOMY_ROW
    if kind == WAIT_REMIND:
        return SAVED_WAIT_REMIND
    if kind in (BACKUP_HARNESS, BACKUP_PROVIDER, BACKUP_MODEL, BACKUP_EFFORT):
        return SAVED_BACKUP
    scope = ROW_CHANGES.get(kind, (None,))[0]
    if scope == BUTLER and projects.enabled():
        return SAVED_ROLES_SESSION if kind == HARNESS else SAVED_ROLES
    if kind in SAVED_OF:
        return SAVED_OF[kind]
    return SAVED.get(scope, SAVED_NOTE)


# A settings row's kind -> (its scope, BUTLER the butler's own and the leads', TOPIC a new topic's or bot-wide; what a
# choice on it changes: rows, choices, option, state_dir -> the settings fields, {} for none, None when the choice is
# no longer offered). The scopes share the 供应商, 模型 and 思考预算 rows'.
ROW_CHANGES = {
    HARNESS: (BUTLER, pick_butler_harness),
    PROVIDER: (BUTLER, pick_provider), MODEL: (BUTLER, pick_model), EFFORT: (BUTLER, pick_effort),
    COMPACT: (BUTLER, lambda rows, choices, option, state_dir: {'compact_tokens': int(option)} if option.isdigit() else None),
    TOPIC_HARNESS: (TOPIC, pick_harness), TOPIC_PROVIDER: (TOPIC, pick_provider), TOPIC_MODEL: (TOPIC, pick_model),
    TOPIC_EFFORT: (TOPIC, pick_effort),
    # 子 Agent: bot-wide (backends/claude/subagents.py), not a new topic's default, though on that page.
    SUBAGENTS: (TOPIC, lambda rows, choices, option, state_dir: (
        {'subagents': option} if option in SUBAGENT_MODES else None)),
    DIGEST_TIMES: (TOPIC, lambda rows, choices, option, state_dir: (
        {'digest_times': val} if (val := butler_settings.parse_digest_times(option)) is not None else None)),
    QUIET_HOURS: (TOPIC, lambda rows, choices, option, state_dir: (
        {'quiet_hours': val} if (val := butler_settings.parse_quiet_hours(option)) is not None else None)),
    AUTO_UPGRADE: (TOPIC, lambda rows, choices, option, state_dir: (
        {'auto_upgrade': val} if (val := butler_settings.parse_auto_upgrade(option)) is not None else None)),
    ASSIST_PROVIDER: (ASSIST_SCOPE, pick_provider), ASSIST_MODEL: (ASSIST_SCOPE, pick_model),
    ASSIST_EFFORT: (ASSIST_SCOPE, pick_effort),
    BACKUP_PROVIDER: (BACKUP_SCOPE, pick_provider), BACKUP_MODEL: (BACKUP_SCOPE, pick_model),
    BACKUP_EFFORT: (BACKUP_SCOPE, pick_effort),
}


# The older page's 托管模式 rows as core/night_auto_advance.py ``from_v1`` names them.
OLDER_ROWS = {AUTONOMY_MODE: "mode", NIGHT_AUTO_ADVANCE: "night", BUSY_WAIT: "busy_wait", AUTO_CAP: "cap"}


def autonomy_changes(saved, kind, option, now):
    """The settings fields a choice on 托管模式's rows, 夜间自动推进's own (its minutes) or 超时提醒's sets at ``now``, from the settings
    ``saved``: what they set depends on the mode now (core/night_auto_advance.py ``switch``, ``night_switch``) or on whether 超时提醒
    was on (core/wait_remind.py ``switch``: when it was turned on), so the page's
    write works them out under the settings' lock from the file as it is then (app/web/web_settings.py ``apply_autonomy``),
    never from a read that 忙碌托管's end (the watcher's write) went past. Once ``autonomy_v2`` is written, what the 托管模式 rows
    say is made on it as the owner meant it, and the fields written from it (core/night_auto_advance.py ``from_v1``; ValueError
    when it cannot be). {} for none, None for a choice not offered."""
    if kind == WAIT_REMIND:
        minutes = butler_settings.parse_wait_remind(option)
        return None if minutes is None else wait_remind.switch(saved, minutes, now)
    value = option if kind == AUTONOMY_MODE else {NIGHT_AUTO_ADVANCE: butler_settings.parse_night_auto_advance,
                                                  BUSY_WAIT: butler_settings.parse_busy_wait,
                                                  AUTO_CAP: butler_settings.parse_max_per_topic}[kind](option)
    if value is None:
        return None
    if saved.autonomy_v2 is not None:  # compat: the 托管模式 rows of a page before contract 101, until it is gone
        return night_auto_advance.from_v1(saved, OLDER_ROWS[kind], value, now)
    if kind == AUTONOMY_MODE:
        return night_auto_advance.switch(saved, value, now)
    if kind == NIGHT_AUTO_ADVANCE:
        return night_auto_advance.night_switch(saved, value, now)
    field = {BUSY_WAIT: 'busy_wait_minutes', AUTO_CAP: 'max_per_topic'}[kind]
    return {} if getattr(saved, field) == value else {field: value}


def assist_pick(saved, picked, choices):
    """The 辅助模型 a click on its Harness row saves: 自动 and 不用模型 as they are; a Harness other than the one named
    takes its first model by name and that model's budget, as the butler's (pick_butler_harness), so the rows say what the
    background calls run on; the one named already, nothing new."""
    if not picked.harness or picked.off:
        return picked
    if picked.harness == saved.harness and not saved.off:
        return saved
    first = next(iter(models_of(explicit(choices), picked.harness)), '')
    entry = entry_of(choices, picked.harness, first)
    return dataclasses.replace(picked, model=first,
                               effort=budget_effort(entry, plain_budget(entry, saved.effort)) if entry else '')


def _native_claude(model):
    """Whether ``model`` on Claude Code runs on Anthropic's own tiers (where Sonnet/Haiku subagents apply),
    rather than an external prefixed provider."""
    if not model:
        return True
    provider = provider_of(CLAUDE, model)
    return provider is None or not provider.prefix or provider.own_login


class SettingsRules:
    """The rules that need the Bridge's Harnesses: what a new topic resolves to now (``follows``, ``fallback``), whether 子 Agent is
    worth a row (``claude_used``), 辅助模型's row (``assist_row``) and what a choice saves (``changes``)."""

    def __init__(self, topics):
        """``topics`` (app/topics.py Topics) gives the model catalog's apps and the owner's chat."""
        self.topics = topics

    def claude_used(self, ctx, settings, choices, chat=''):
        """Whether 子 Agent (bot-wide, only native Claude Code models have Sonnet/Haiku subagents:
        backends/claude/subagents.py) is worth a row on 配置: the butler and the leads run on a native
        Claude Code model (``settings`` drawn, app/butler_harness.py), or a new topic does (its own Harness/model
        or, empty, the one it resolves to now). External prefixed providers (whose turns pin subagents to the
        turn's own model rather than Sonnet/Haiku) do not show it. True when the new topic's cannot be told."""
        if (butler.enabled() or projects.enabled()) and settings.butler_harness == CLAUDE and _native_claude(settings.model):
            return True
        defaults = settings.topic_defaults
        if defaults.harness:
            if defaults.harness != CLAUDE:
                return False
            if defaults.model:
                return _native_claude(defaults.model)
            found = self.resolved(ctx, defaults, choices, chat)
            return found is None or _native_claude(found.get('model') or '')
        found = self.resolved(ctx, defaults, choices, chat)
        return found is None or (found.get('harness') == CLAUDE and _native_claude(found.get('model') or ''))

    def assist_row(self, ctx, settings):
        """辅助模型's row on 配置 (app/assist.py): its choices, the one saved, what it runs on now."""
        from covey.app import assist
        return {'options': assist.offered(self.topics, state=ctx.state_dir), 'current': assist.current(settings),
                'words': assist.describe(self.topics, state=ctx.state_dir)['words']}

    def resolved(self, ctx, defaults, choices, chat=''):
        """What a topic the butler of ``chat`` opens now runs with over ``defaults`` (app/butler/butler_topics.py resolve,
        that chat's last launch; '' the owner's private chat); None when it cannot say."""
        found = resolve(self.topics, ctx.state_dir, chat or self.topics.runtime.access.owner_space(), defaults,
                        choices=choices)
        return None if isinstance(found, str) else found

    def fallback(self, ctx, defaults, choices, chat=''):
        """The menu entry a new topic runs with its Harness chosen and its 模型 empty (resolve: the last launch's or
        the Bridge's model), whose budgets the 思考预算 row offers; None with a model or no Harness chosen."""
        if not defaults.harness or defaults.model:
            return None
        found = self.resolved(ctx, defaults, choices, chat)
        return choices.get(found['model_key']) if found and found['harness'] == defaults.harness else None

    def follows(self, ctx, defaults, choices, chat=''):
        """{row key: text} of what each 新话题 row's empty option sets (ACCEPT-325 问题 2): ``defaults`` with the
        row and those under it empty (a click on it empties them: changes), resolved now: '不固定（跟上次：opus · max）',
        '不固定（系统默认：high）'; a model of a provider not its Harness's own with that provider, as the selects name it
        (不固定（跟上次：Antigravity · Flux · Gemini 4 Neon · max）). A row whose text cannot be said is left out (默认)."""
        empty = {'t_harness': dict(harness='', model='', effort=''), 't_model': dict(model='', effort=''),
                 't_effort': dict(effort='')}
        found = {key: self.resolved(ctx, dataclasses.replace(defaults, **fields), choices, chat)
                 for key, fields in empty.items()}
        texts = {}
        if found['t_harness']:
            whole = found['t_harness']
            sources = whole['sources']
            title = tiers(choices, whole['harness'])[0].get(whole['harness']) or whole['app'].spec.title
            named = provider_name(choices, whole['harness'], whole['model'])
            texts['t_harness'] = follow_text([(title, sources['harness']), *([(named, sources['model'])] if named else []),
                                              (whole['label'], sources['model']), (whole['effort'] or '模型默认', sources['effort'])])
        if found['t_model']:
            model = (found['t_model']['label'], found['t_model']['sources']['model'])
            provider = choices.get(found['t_model']['model_key'], {}).get('provider_title') or ''
            texts['t_model'] = follow_text([model], MODEL_FOLLOW)
            texts['t_provider'] = follow_text([(provider, model[1]), model] if provider else [model])
        if found['t_effort']:
            effort = found['t_effort']
            texts['t_effort'] = follow_text([(effort['effort'] or '模型默认', effort['sources']['effort'])])
        return texts

    def changes(self, ctx, event, value, saved=None, choices=None):
        """The settings fields a choice ``value`` ({kind, option}) sets: {} when nothing changes, None when its choice is no longer
        offered. ``saved``: the settings to start from instead of main-thread.json, ``choices`` the model menu already read (the page
        works out what each Harness pick would set without saving it, app/web/web_settings.py ``harness_next``). ``event`` is unused
        here: a page's change has none."""
        saved = butler_settings.load(ctx.state_dir) if saved is None else saved
        menu = (lambda: available_models(self.topics, ctx)) if choices is None else (lambda: choices)
        settings = butler_harness.drawn(saved, self.topics.apps)
        defaults = settings.topic_defaults
        kind, option = value['kind'], value.get('option')
        if kind in RETIRED_KINDS or kind in MODE_KINDS or kind in LEAD_KINDS or kind == REPLY_DOC:
            # 直接开工, 私聊顶层的消息, 专项负责人's own rows and 长回答 are gone: a page drawn before that names one changes nothing.
            return {}
        if not isinstance(option, str):
            return None
        if kind == ASSIST:  # 辅助模型 (app/assist.py): bot-wide, whether the butler is on or not.
            from covey.app import assist
            picked = assist.chosen(option, assist.offered(self.topics, state=ctx.state_dir))
            if picked is None:
                return None
            picked = assist_pick(saved.assist, picked, menu() if picked.harness else {})
            return {} if picked == saved.assist else {'assist': picked}
        choices = menu()
        if kind == BACKUP_HARNESS:
            if option in ('', BACKUP_OFF):
                picked = FallbackChoice()
                return {} if picked == saved.fallback else {'fallback': picked}
            if option not in butler_harnesses(choices):
                return None
            if option == saved.fallback.harness:
                return {}
            first = next(iter(models_of(explicit(choices), option)), '')
            entry = entry_of(choices, option, first)
            picked = FallbackChoice(
                harness=option,
                model=first,
                effort=budget_effort(entry, plain_budget(entry, saved.fallback.effort)) if entry else '',
            )
            return {'fallback': picked}
        page, change = ROW_CHANGES.get(kind, (None, None))
        if change is None:
            return None
        if page == BACKUP_SCOPE:
            chosen = saved.fallback
            if not chosen.harness:
                return None
            rows = Rows(chosen.harness, chosen.model, chosen.effort, False,
                        lambda: (entry_of(choices, chosen.harness, chosen.model) if chosen.model
                                 else default_entry(choices, chosen.harness)),
                        lambda entry, option: budget_effort(entry, option) if option else '',
                        lambda **fields: {'fallback': dataclasses.replace(chosen, **fields)})
        elif page == ASSIST_SCOPE:
            # 辅助模型's: as the butler's, a model named once a Harness is chosen; none under 自动 or 不用模型.
            chosen = saved.assist
            if not chosen.harness or chosen.off:
                return None
            rows = Rows(chosen.harness, chosen.model, chosen.effort, False,
                        lambda: (entry_of(choices, chosen.harness, chosen.model) if chosen.model
                                 else default_entry(choices, chosen.harness)),
                        lambda entry, option: budget_effort(entry, option) if option else '',
                        lambda **fields: {'assist': dataclasses.replace(chosen, **fields)})
        elif page == BUTLER:
            # The butler's own Harness; no model is its default model (default_entry), whose budgets the 思考预算 row
            # offers and the turn runs with. Its topic.json takes a budget as it is (app/butler/butler.py keep_topic): 推荐 is
            # saved as the level it names now.
            harness = settings.butler_harness
            # A model or budget picked while the settings name no Harness is that Harness's (the one it runs on now,
            # ``drawn``): it is saved with it, so Claude Code enabled later does not take a model id it does not know.
            # The first of the butler order is saved as '', the model's Harness named with it (``model_harness``).
            pinned = ({} if saved.harness else {'model_harness': harness} if harness == butler_harness.preferred()
                      else {'harness': harness})
            rows = Rows(harness, settings.model, settings.effort, False,
                        lambda: (entry_of(choices, harness, settings.model) if settings.model
                                 else default_entry(choices, harness)),
                        lambda entry, option: budget_effort(entry, option) if option else '',
                        lambda **fields: {**pinned, **fields} if fields else fields)
        else:
            rows = Rows(defaults.harness, defaults.model, defaults.effort, True,
                        lambda: (entry_of(choices, defaults.harness, defaults.model) if defaults.model
                                 else self.fallback(ctx, defaults, choices)),
                        lambda entry, option: option,
                        lambda **fields: {'topic_defaults': dataclasses.replace(defaults, **fields)})
        return change(rows, choices, option, ctx.state_dir)

    @staticmethod
    def notes(settings, value, fields):
        """A workspace's 用途 line from its input (note_<i>), empty removes it: what the web page's old 工作区 page's 用途 saves
        (app/web/web_settings.py change_note)."""
        named = value.get('workspaces')
        if not isinstance(named, list) or not isinstance(fields, dict):
            return None
        notes = dict(settings.workspace_notes)
        for i, name in enumerate(named):
            text = fields.get(f'note_{i}')
            if not isinstance(name, str) or not isinstance(text, str):
                continue
            text = ' '.join(text.split())[:NOTE_LENGTH]
            if text:
                notes[name] = text
            else:
                notes.pop(name, None)
        return {'workspace_notes': tuple(notes.items())}
