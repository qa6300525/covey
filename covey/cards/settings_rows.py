"""The rows of 配置 on the web page's 设置 (app/web/web_settings.py): what each row of the butler's settings
(core/butler_settings.py) is called, what it offers and what it shows chosen. The sections are 新话题 (what every new topic is
preselected with, the launch card's and the topics the butler opens alike: Harness, 供应商, 模型, 思考预算), 管家 (the same four
and when to compact; titled 管家和负责人 with COVEY_PROJECTS=1: a project's lead runs on the same, app/project/lead_harness.py),
辅助模型, 管家与负责人备用 and the bot-wide rows (子 Agent, 早晚汇总, 夜间免打扰, 夜间自动推进, 定时自动升级). The Harness, 供应商, 模型 and 思考预算
rows offer what the launch card's do (core/menu_choice.py tiers, budget_options), so they are cards/launch_config.py Settings.

Each row's ``kind`` is how the page names the row it changes (app/web/web_settings.py ``change_row``): the names the Feishu 设置
card's buttons once carried, kept so a page drawn before still names the same rows. What a choice on a row saves is
app/web/web_rules.py. The Feishu 设置 card itself was taken out: a click on an older one gets app/card_actions.py
SETTINGS_RETIRED and changes nothing.
"""
from __future__ import annotations

from covey.cards.launch_config import DEFAULT, Setting, harness_setting, known, tier_rows
from covey.core.menu_choice import butler_harnesses, default_entry, entry_of, models_of, tiers
from covey.core import night_auto_advance
from covey.core.progress import minutes_words
from covey.core.butler_settings import (BUSY_WAIT_MINUTES, MAX_PER_TOPIC, NIGHT_AUTO_MINUTES,
                                        SUBAGENTS as SUBAGENT_MODES, WAIT_REMIND_MINUTES)

ENABLE = 'bridge_main_enable'  # Retired (MODE_KINDS): an older card's 开启/关闭 of the butler and the mode's 确定改.
MODEL = 'bridge_main_model'
EFFORT = 'bridge_main_effort'
PROVIDER = 'bridge_main_provider'
COMPACT = 'bridge_main_compact'
HARNESS = 'bridge_main_harness'  # The butler's own Harness (core/butler_settings.py Settings.harness).
TOPIC_HARNESS = 'bridge_main_topic_harness'
TOPIC_PROVIDER = 'bridge_main_topic_provider'
TOPIC_MODEL = 'bridge_main_topic_model'
TOPIC_EFFORT = 'bridge_main_topic_effort'
SUBAGENTS = 'bridge_main_subagents'
# Bot-wide personal preferences in main-thread.json.
DIGEST_TIMES = 'bridge_main_digest_times'
QUIET_HOURS = 'bridge_main_quiet_hours'
AUTO_UPGRADE = 'bridge_main_auto_upgrade'
NIGHT_AUTO_ADVANCE = 'bridge_main_night_auto_advance'  # 夜间自动推进 (core/night_auto_advance.py): 'off' or its minutes.
# 托管模式 (core/night_auto_advance.py): the mode row (``switch``: manual, night, or a busy span: busy_2h, busy_4h, busy_today),
# 忙碌托管's wait in minutes, and how many cards of one topic may go on by themselves in one window (1..3).
AUTONOMY_MODE = 'bridge_main_autonomy_mode'
BUSY_WAIT = 'bridge_main_busy_wait'
AUTO_CAP = 'bridge_main_auto_max_per_topic'
AUTONOMY_KINDS = frozenset({AUTONOMY_MODE, BUSY_WAIT, AUTO_CAP})
# 超时提醒 (core/wait_remind.py): a card waiting for the owner that will not go on by itself is told of once after these minutes
# ('off' or 15..480); on the 托管与等待 page beside 托管模式's rows (app/web/web_settings.py ``autonomy``).
WAIT_REMIND = 'bridge_main_wait_remind'
# Optional backup scheduler model for butler and project leads (default off).
BACKUP_HARNESS = 'bridge_main_backup_harness'
BACKUP_PROVIDER = 'bridge_main_backup_provider'
BACKUP_MODEL = 'bridge_main_backup_model'
BACKUP_EFFORT = 'bridge_main_backup_effort'
BACKUP_RESTORE = 'bridge_main_backup_restore'
BACKUP_TITLE = '管家与负责人备用'
BACKUP_OFF = 'off'
BACKUP_OFF_LABEL = '不设（关闭）'
BACKUP_NOTE = ('仅对管家和专项负责人生效：主力模型撞限流或额度耗尽且确认命中当前活跃子池时，自动切到这里继续处理；'
               '普通话题看下方「普通话题自动备用」。默认不设。')
# 普通话题自动备用 (core/butler_settings.py WorkerFailover, app/turns/worker_failover.py; off by default): the page's own section
# (app/web/web_settings.py ``worker_failover``), changed through these rows: its two switches (option on or off), its rules
# (option: the whole list as JSON, [{from: {harness, model}, to: {harness, model, effort}}], at most WORKER_RULES_MAX) and
# 切回原模型 of a topic on a backup model (option: the topic's key).
WORKER_BACKUP = 'bridge_worker_backup'
WORKER_BACKUP_REFUSAL = 'bridge_worker_backup_refusal'
WORKER_BACKUP_RULES = 'bridge_worker_backup_rules'
WORKER_BACKUP_RESTORE = 'bridge_worker_backup_restore'
WORKER_KINDS = frozenset({WORKER_BACKUP, WORKER_BACKUP_REFUSAL, WORKER_BACKUP_RULES, WORKER_BACKUP_RESTORE})
WORKER_TITLE = '普通话题自动备用'
WORKER_NOTE = ('默认关。开启后，普通话题撞上持续限流、额度用完或上游连续出错（404、5xx）时，按规则自动换到等效的备用模型，'
               '带上交接摘要接着做这一轮；同一轮最多换一次，跨引擎且写仓有未提交改动时不自动换，只在卡上提醒核对。'
               '开启后，失败卡和安全拒答卡会提供「用备用模型接着做」按钮。')
# Retired (docs/legacy.md 直接开工): a page drawn before that still names one changes nothing (app/web/web_rules.py changes).
START = 'bridge_main_start'
START_ROW = 'bridge_main_start_row'
RETIRED_KINDS = frozenset({START, START_ROW})
# Retired (docs/legacy.md 私聊顶层的消息): the private chat mode's row and its 确定改 (an older card's 开启/关闭 too). A page drawn
# before that sends one is told MODE_RETIRED and nothing changes: whether the butler serves the chat is COVEY_BUTLER's alone.
MODE = 'bridge_main_mode'
MODE_KINDS = frozenset({MODE, ENABLE})
# Retired: 专项负责人's own rows. A lead runs on the butler's setting, one for both (app/project/lead_harness.py): a page drawn
# before that sends one is told LEAD_RETIRED and nothing changes.
LEAD_HARNESS = 'bridge_main_lead_harness'
LEAD_PROVIDER = 'bridge_main_lead_provider'
LEAD_MODEL = 'bridge_main_lead_model'
LEAD_EFFORT = 'bridge_main_lead_effort'
LEAD_KINDS = frozenset({LEAD_HARNESS, LEAD_PROVIDER, LEAD_MODEL, LEAD_EFFORT})
# Retired (docs/legacy.md 长回答): a long reply went into a cloud document with its conclusion on the card. Its digest goes out
# beside the full draft now (app/turns/reply_polish.py): a page drawn before that sends this row is told REPLY_DOC_RETIRED.
REPLY_DOC = 'bridge_main_reply_doc'
# 辅助模型 (core/butler_settings.py AssistChoice, app/assist.py): which Harness the background model calls go through.
ASSIST = 'bridge_main_assist_harness'
# With a Harness named there, its 供应商, 模型 and 思考预算 as the sections above (one setting for every background call).
ASSIST_PROVIDER = 'bridge_main_assist_provider'
ASSIST_MODEL = 'bridge_main_assist_model'
ASSIST_EFFORT = 'bridge_main_assist_effort'
ASSIST_AUTO, ASSIST_NONE = 'auto', 'none'  # app/assist.py AUTO, NONE: the row's two choices that are not a Harness.
ASSIST_WORDS = {ASSIST_AUTO: '自动（跟随管家）', ASSIST_NONE: '不用模型（只按规则）'}
TOPIC_PART, BUTLER_PART, ASSIST_PART = 'topic', 'butler', 'assist'
SECTIONS = {TOPIC_PART: '新话题', BUTLER_PART: '管家', ASSIST_PART: '辅助模型'}
# The 管家 section's title by who runs on it (``section_title``): the butler, the projects' leads, or both.
ROLES, LEAD_ONLY = '管家和负责人', '负责人'
CLAUDE = 'claude'  # Claude Code: the 子 Agent row is its alone (its subagents' model, app/web/web_rules.py claude_used).
COMPACT_CHOICES = (0, 100_000, 200_000, 300_000)
SUBAGENT_LABELS = {'light': '轻量（Sonnet，搜索用 Haiku）', 'same': '跟主模型'}  # core/butler_settings.py SUBAGENTS.
FOLLOW = {'last': '跟上次', 'bridge': '系统默认'}  # app/butler/butler_topics.py LAST, BRIDGE.
# An empty 新话题 option pins nothing and says so, what it runs now in brackets: written as the model it runs, it read as one
# more choice beside the pinned ones under it (跟上次一样：Flux · Gemini 4 Neon above Flux, the same Flux twice).
UNPINNED = '不固定（{}）'
# The 模型 row's: no 默认 beside the catalog's own "Default (recommended)" (ACCEPT-325 问题 2).
MODEL_FOLLOW = FOLLOW
NOTE_LENGTH = 100  # Characters of a workspace's line.
# The web page's old 工作区 page's last line (app/web/web_settings.py, for a page that still draws it).
WORKSPACE_NOTE = '管家按用途挑工作区。'
# 新话题's first line: the page preselects every new topic (app/launch/preselection.py, app/butler/butler_topics.py).
TOPIC_NOTE = '你自己开的、管家开的话题都照这些预选；启动卡上还能改。'
# The line under the 子 Agent row: what it is (its label names Claude Code; when it takes effect is the row's own line, app/web/web_rules.py
# takes_effect, and the page's receipt).
SUBAGENT_NOTE = '主模型派出去分头搜代码、查资料的子 Agent 用哪个模型；改文件和拿主意仍由主模型做。'
SUBAGENT_LABEL = 'Claude Code 子 Agent'  # Only Claude Code turns have them (backends/claude/subagents.py).
# The line under the 管家和负责人 section's rows with COVEY_PROJECTS=1 (app/project/lead_harness.py follow).
ROLES_NOTE = ('管家和各专项的负责人都用这一套，改了下一轮起生效（换 Harness 等手上那一轮做完、开新会话）；'
              '专项卡上单独「换配置」过的负责人，下次改这里时一起跟上。')
LEAD_RETIRED = '「专项负责人」一段已并进「管家和负责人」：负责人和管家用同一套配置，这次点击没有改设置。'
# 辅助模型's line under its rows (app/assist.py), then what it runs on now (app/assist.py describe).
ASSIST_NOTE = ('分流、整理专项、自动记记忆共用此配置；选“自动”则跟随管家（Harness、模型、思考预算），'
               '手动指定后仅使用所选模型，不可用时不调模型并说明原因。')
MODE_RETIRED = '「私聊顶层的消息」这一项已下线：私聊顶层的消息一律交给管家，这次点击没有改设置。'
REPLY_DOC_RETIRED = ('「长回答」这一项已下线：长回答在飞书上先发一屏简版，完整原稿到网页工作台看；'
                     '要存成飞书文档，用网页回答下方的「分享这条对话」。这次点击没有改设置。')
# The pages' last line where the butler cannot change them (ACCEPT-325 问题 3), once a page.
LOCKED = '这些只有你能改，管家自己改不了。'


def compact_text(tokens):
    return '关' if tokens == 0 else f'{tokens / 10000:g} 万'


def follow_text(parts, names=FOLLOW):
    """What an empty 新话题默认 row resolves to: ``parts`` (text, source) as app/butler/butler_topics.py resolve found them
    with the row and the rows under it empty, each run of one source after its name (``names``), in UNPINNED:
    '不固定（跟上次：opus · max）' or '不固定（跟上次：opus · 系统默认：medium）'."""
    shown, head = [], ''
    for text, source in parts:
        name = names.get(source, '')
        shown.append(f'{name}：{text}' if name and name != head else text)
        head = name or head
    return UNPINNED.format(' · '.join(shown))


def butler_setting_list(settings, choices, limit, workspaces=()):
    """The butler's own rows: its Harness (those that can run it, butler_harnesses; the current one kept), then 供应商, 模型 and 思考预算 as a new topic's of that Harness (tier_rows without
    empty choices: each names what it runs; a model saved before, '', is drawn 未选 and its budgets are
    default_entry's) and 压缩阈值 where the Bridge compacts it. ``workspaces``
    is no row's any more (the 工作区 row is gone; the butler starts in the home); the argument stays for the callers."""
    harness, model = settings.butler_harness, settings.model
    offered = butler_harnesses(choices)
    rows = [Setting('harness', 'Harness', HARNESS, harness,
                    known(list(offered.items()), harness, tiers(choices, harness)[0].get(harness) or harness))]
    entry = entry_of(choices, harness, model) if model else default_entry(choices, harness)
    rows += tier_rows(choices, harness, model, settings.effort, entry, keys=('provider', 'model', 'effort'),
                      kinds=(PROVIDER, MODEL, EFFORT), limit=limit, empty=False)
    compact = settings.compact_tokens
    if compacts(choices, harness):
        rows.append(Setting('compact', '压缩阈值', COMPACT, str(compact),
                            known([(str(t), compact_text(t)) for t in COMPACT_CHOICES], str(compact), compact_text(compact))))
    return rows


def compacts(choices, harness):
    """Whether the Bridge compacts the butler's session on ``harness``: one of its menu entries says so
    (app/launch_models.py ``compaction``, set on every entry of a Harness whose capabilities have it). An entry without
    the field, or a Harness the menu does not list, does not: no Harness is taken to compact by its name."""
    entries = [entry for key, entry in choices.items() if (entry.get('harness') or key.partition(':')[0]) == harness]
    return any(entry.get('compaction') for entry in entries)


def topic_settings(defaults, choices, workspaces, limit, follows=None, models=None, fallback=None, butler=True):
    """``follows``: {row key: text} of what an empty row resolves to now (follow_text); 默认 without. ``models``: the
    模型 row's own limit (``limit`` without). ``fallback``: the menu entry an empty 模型 row runs now, whose budgets
    the 思考预算 row offers (none without, as with no Harness). ``workspaces`` and ``butler`` are no row's any more (no 工作区 or
    运行方式 row). The Harness row, then, with one chosen, tier_rows."""
    follows = follows or {}
    harness, model = defaults.harness, defaults.model
    rows = [harness_setting('t_harness', TOPIC_HARNESS, harness, choices,
                            first=[('', follows.get('t_harness') or DEFAULT)])]
    if harness:
        rows += tier_rows(choices, harness, model, defaults.effort, entry_of(choices, harness, model) if model else fallback,
                          keys=('t_provider', 't_model', 't_effort'), kinds=(TOPIC_PROVIDER, TOPIC_MODEL, TOPIC_EFFORT),
                          limit=models or limit, follows=follows)
    return rows


def subagent_setting(settings):
    """The 子 Agent row (core/butler_settings.py SUBAGENTS), bot-wide: every Claude Code turn's subagents."""
    return Setting('subagent', SUBAGENT_LABEL, SUBAGENTS, settings.subagents,
                   [(mode, SUBAGENT_LABELS[mode]) for mode in SUBAGENT_MODES])


DIGEST_CHOICES = (('09:30,21:30', '早晚 09:30、21:30（默认）'), ('09:30', '仅早上 09:30'), ('21:30', '仅晚上 21:30'), ('off', '关闭'))
QUIET_CHOICES = (('', '跟随早晚汇总（默认）'), ('22:00-09:00', '22:00–09:00'), ('23:00-08:30', '23:00–08:30'), ('off', '关闭'))
AUTO_UPGRADE_CHOICES = (('', '关闭'), ('04:00', '每天 04:00'), ('05:00', '每天 05:00'), ('06:00', '每天 06:00'))


def digest_times_setting(settings):
    """早晚汇总 schedule row for web settings, keeping any custom migrated time."""
    current = settings.digest_times
    label = f"自定义（{current.replace(',', '、')}）" if current != 'off' else '关闭'
    return Setting('digest_times', '早晚汇总', DIGEST_TIMES, current, known(list(DIGEST_CHOICES), current, label))


def quiet_hours_setting(settings):
    """夜间免打扰 window row for web settings, keeping any custom migrated window."""
    current = settings.quiet_hours
    label = f"自定义（{current.replace('-', '–')}）" if current not in ('', 'off') else current
    return Setting('quiet_hours', '夜间免打扰', QUIET_HOURS, current, known(list(QUIET_CHOICES), current, label))


NIGHT_AUTO_CHOICES = (('off', '关闭（默认）'), *((str(n), f'{n} 分钟没人回就按推荐项继续') for n in NIGHT_AUTO_MINUTES))


def night_auto_advance_setting(settings, now):
    """夜间自动推进 row for web settings: off, or how many minutes a question card that allows it waits in the 夜间免打扰 hours;
    a value a newer release or a hand edit wrote is kept. On while 夜间托管's part is on at ``now`` (core/night_auto_advance.py
    ``night_on``: its own mode, or 忙碌托管 that returns to it), whatever ``night_auto_advance`` alone says."""
    minutes = night_auto_advance.night_minutes(settings) if night_auto_advance.night_on(settings, now) else 0
    current = str(minutes) if minutes else 'off'
    return Setting('night_auto_advance', '夜间自动推进', NIGHT_AUTO_ADVANCE, current,
                   known(list(NIGHT_AUTO_CHOICES), current, f'{minutes} 分钟没人回就按推荐项继续'))


AUTONOMY_CHOICES = (('manual', '严格手动（默认）'), ('night', '夜间托管'), ('busy_2h', '忙碌 2 小时'),
                    ('busy_4h', '忙碌 4 小时'), ('busy_today', '忙碌到今天结束'))
# What the mode row takes beside its choices: ``busy`` (its current value under 忙碌托管, which changes nothing) and 「+1 小时」 of
# 忙碌托管 that is on (core/night_auto_advance.py BUSY_EXTEND, a button of the page, not a choice of the row).
AUTONOMY_OPTIONS = frozenset({*dict(AUTONOMY_CHOICES), night_auto_advance.BUSY, night_auto_advance.BUSY_EXTEND})


def autonomy_words(settings, now):
    """The 托管模式 at ``now`` in one line: "严格手动", "夜间托管", "忙碌托管中，到 16:00 回到夜间托管"."""
    current = night_auto_advance.mode(settings, now)
    if current != night_auto_advance.BUSY:
        return night_auto_advance.MODE_NAMES[current]
    back = night_auto_advance.MODE_NAMES[settings.busy_return_mode]
    return f'忙碌托管中，到 {night_auto_advance.clock(settings.busy_until)} 回到{back}'


def autonomy_setting(settings, now):
    """托管模式 row for web settings: 严格手动, 夜间托管, or 忙碌托管 for a while; under 忙碌托管 its current value is ``busy``
    (picking it again changes nothing), shown with when it is over."""
    current = night_auto_advance.mode(settings, now)
    return Setting('autonomy', '托管模式', AUTONOMY_MODE, current,
                   known(list(AUTONOMY_CHOICES), current, autonomy_words(settings, now)))


def busy_wait_setting(settings):
    """忙碌托管's wait row: how many minutes a card waits before it goes on; a hand-written value is kept."""
    minutes = night_auto_advance.busy_minutes(settings)
    choices = [(str(n), f'{n} 分钟没人回就按推荐项继续' + ('（默认）' if n == night_auto_advance.BUSY_WAIT_DEFAULT else ''))
               for n in BUSY_WAIT_MINUTES]
    return Setting('busy_wait', '忙碌托管等待', BUSY_WAIT, str(minutes),
                   known(choices, str(minutes), f'{minutes} 分钟没人回就按推荐项继续'))


def auto_cap_setting(settings):
    """How many cards of one topic may go on by themselves in one night or one 忙碌托管."""
    cap = night_auto_advance.cap(settings)
    choices = [(str(n), f'每个话题每段最多 {n} 次' + ('（默认）' if n == night_auto_advance.MAX_PER_TOPIC_DEFAULT else ''))
               for n in MAX_PER_TOPIC]
    return Setting('auto_cap', '单话题上限', AUTO_CAP, str(cap), known(choices, str(cap), f'每个话题每段最多 {cap} 次'))


WAIT_REMIND_CHOICES = (('off', '关闭（默认）'), *((str(n), f'等你超过 {minutes_words(n * 60)}就提醒一次') for n in WAIT_REMIND_MINUTES))


def wait_remind_setting(settings):
    """超时提醒's row (core/wait_remind.py): off, or how many minutes a card waits for the owner before he is told once; a value
    the page's own minutes or a hand edit wrote is kept."""
    minutes = settings.wait_remind_minutes or 0
    current = str(minutes) if minutes else 'off'
    return Setting('wait_remind', '超时提醒', WAIT_REMIND, current,
                   known(list(WAIT_REMIND_CHOICES), current, f'等你超过 {minutes_words(minutes * 60)}就提醒一次'))


def auto_upgrade_setting(settings):
    """定时自动升级 daily time row for web settings, keeping any custom migrated time."""
    current = settings.auto_upgrade
    label = f"每天 {current}" if current else '关闭'
    return Setting('auto_upgrade', '定时自动升级', AUTO_UPGRADE, current, known(list(AUTO_UPGRADE_CHOICES), current, label))


def assist_setting(assist):
    """辅助模型's Harness row (app/assist.py offered, current): 自动（跟随管家）, each Harness that answers one question by
    itself, 不用模型."""
    options = list(assist.get('options') or ())
    current = str(assist.get('current') or ASSIST_AUTO)
    return Setting('assist', 'Harness', ASSIST, current, known(options, current, ASSIST_WORDS.get(current, current)))


def assist_setting_list(settings, choices, limit, assist):
    """辅助模型's rows (core/butler_settings.py AssistChoice): its Harness row (``assist_setting``), and with a Harness named
    its 供应商, 模型 and 思考预算 as 专项负责人's (tier_rows without empty choices: each names what it runs)."""
    rows = [assist_setting(assist)]
    choice = settings.assist
    if choice.harness and not choice.off:
        entry = entry_of(choices, choice.harness, choice.model) if choice.model else default_entry(choices, choice.harness)
        rows += tier_rows(choices, choice.harness, choice.model, choice.effort, entry,
                          keys=('a_provider', 'a_model', 'a_effort'), kinds=(ASSIST_PROVIDER, ASSIST_MODEL, ASSIST_EFFORT),
                          limit=limit, empty=False)
    return rows


def backup_setting_list(settings, choices, limit):
    """Backup scheduler model rows for butler and project leads (default off; shows tier rows once a Harness is picked)."""
    choice = settings.fallback
    offered = butler_harnesses(choices)
    current = choice.harness if choice.harness else BACKUP_OFF
    options = [(BACKUP_OFF, BACKUP_OFF_LABEL), *offered.items()]
    fallback_label = tiers(choices, choice.harness)[0].get(choice.harness) or choice.harness if choice.harness else BACKUP_OFF_LABEL
    rows = [Setting('b_harness', 'Harness', BACKUP_HARNESS, current, known(options, current, fallback_label))]
    if choice.harness:
        entry = entry_of(choices, choice.harness, choice.model) if choice.model else default_entry(choices, choice.harness)
        rows += tier_rows(choices, choice.harness, choice.model, choice.effort, entry,
                          keys=('b_provider', 'b_model', 'b_effort'),
                          kinds=(BACKUP_PROVIDER, BACKUP_MODEL, BACKUP_EFFORT),
                          limit=limit, empty=False)
    return rows


# The model's rows of a section (Harness, 供应商, 模型, 思考预算), the page's first line of it (``lines``); the rest go on the second.
MODEL_KEYS = frozenset({'harness', 'provider', 'model', 'effort', 't_harness', 't_provider', 't_model', 't_effort',
                        'b_harness', 'b_provider', 'b_model', 'b_effort',
                        'assist', 'a_provider', 'a_model', 'a_effort'})


def lines(settings_):
    """``settings_`` as two lines, the web page's (app/web/web_settings.py rows_of): the model's rows, the others."""
    found = [[s for s in settings_ if s.key in MODEL_KEYS], [s for s in settings_ if s.key not in MODEL_KEYS]]
    return [line for line in found if line]


def section_title(part, butler_on=True, lead_on=False):
    """A section's heading: SECTIONS', but the 管家 section's says who runs on it, 管家和负责人 with the butler and projects
    on, 负责人 with projects alone (COVEY_BUTLER=0)."""
    if part == BUTLER_PART and lead_on:
        return ROLES if butler_on else LEAD_ONLY
    return SECTIONS[part]


def config_subtitle(settings, choices, butler_on, lead_on=False):
    """配置's title bar: each use's model in a word, '新话题 Claude Code · 管家和负责人 Opus' (the 管家 section's title,
    ``section_title``; none with COVEY_BUTLER=0 and projects off)."""
    def named(harness, model, empty):
        if model:
            return models_of(choices, harness).get(model, model)
        return tiers(choices, harness)[0].get(harness) or harness if harness else empty
    defaults = settings.topic_defaults
    parts = [f"新话题 {named(defaults.harness, defaults.model, '跟上次一样')}"]
    if butler_on or lead_on:
        parts.append(f"{section_title(BUTLER_PART, butler_on, lead_on)} {named(settings.butler_harness, settings.model, '')}".strip())
    return ' · '.join(parts)


