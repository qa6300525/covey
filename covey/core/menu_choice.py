"""A model menu's entries and the choices on them: the pure functions the launch card, 换配置, the 设置 card's pages and
代答 share (cards/ draws them, app/ records the clicks).

``choices`` is app/launch_models.py available_models: route key (``<harness>:<model>``) -> menu entry, in menu order
(the chat's latest first). An entry names its Harness (``harness``, else its key's), provider (``provider``, '' for an
entry from before the field, named 自带), ``display_name``, budgets (``levels``, ``recommended``, a budget-preset model's
``presets``) and work modes (``work_modes``).
"""
from __future__ import annotations

from covey.core import budgets
from covey.core.defaults import RECOMMENDED, WORK_MODES, stored_work_mode
from covey.core.providers import provider_of

AUTO_EFFORT_LABEL = '模型自动管理（无可选预算）'
NATIVE = 'default'  # Claude Code's catalog entry of the model it runs without --model (default_entry).


def harness_of(key, entry):
    """A menu entry's Harness: its own field, else its route key's (an entry from before that field)."""
    return entry.get('harness') or key.partition(':')[0]


def tiers(choices, harness, provider=None):
    """What the Harness → 供应商 → 模型 rows offer for ``harness``: (harnesses, providers, models), each value → name
    in menu order (the chat's latest first): every Harness, ``harness``'s providers and its models of ``provider``
    (all of them when None). The launch and 换配置 cards' rows and the 设置 card's 私聊默认, 新话题默认 and 代答 rows
    come from here (cards/launch_config.py tier_rows). An entry from before the provider fields has none,
    named 自带."""
    harnesses = {harness_of(key, entry): entry.get('title') or harness_of(key, entry) for key, entry in choices.items()}
    providers = {entry.get('provider', ''): entry.get('provider_title') or entry.get('provider') or '自带'
                 for key, entry in choices.items() if harness_of(key, entry) == harness}
    models = {key: entry.get('display_name') or entry.get('label') or key for key, entry in choices.items()
              if harness_of(key, entry) == harness and (provider is None or entry.get('provider', '') == provider)}
    return harnesses, providers, models


def model_tiers(choices, model):
    """What the Harness → 供应商 → 模型 selects of the launch and 换配置 cards offer around ``model``: (harness, provider,
    harnesses, providers, models), as ``tiers`` for its Harness and provider."""
    choice = choices.get(model, {})
    harness, provider = harness_of(model, choice), choice.get('provider', '')
    return (harness, provider, *tiers(choices, harness, provider))


def tier_pick(choices, selected, harness=None, provider=None, prefer=None):
    """The model a Harness or provider choice selects among that Harness's models, or the selected one's Harness's
    models of that provider (``harness`` given too: that Harness's); None when there is none. The launch card keeps
    ``selected`` where it is among them (None) and else takes the first in menu order. 换配置 gives ``prefer``, the
    topic's own model: that one where it is among them, else the first; None when that is ``selected``."""
    current = harness_of(selected, choices.get(selected, {}))
    pool = [key for key, entry in choices.items()
            if harness_of(key, entry) == (current if harness is None else harness)
            and (provider is None or entry.get('provider', '') == provider)]
    # Never Claude Code's "Default (recommended)" while the pool has a model that names itself (explicit).
    pool = [key for key in pool if key.partition(':')[2] != NATIVE] or pool
    if not pool:
        return None
    if prefer is None:
        return None if selected in pool else pool[0]
    key = prefer if prefer in pool else pool[0]
    return None if key == selected else key


def parse_budget(option, revision, choice):
    """The budget option (effort_options) a 思考预算 row's ``option`` chose: the rows' values are
    ``<revision>:<option>`` (model_settings), so a tap on a card drawn before the menu entry's revision ``revision``
    is None, as is an option the entry ``choice`` no longer offers."""
    prefix = f'{revision}:'
    if not option.startswith(prefix):
        return None
    option = option[len(prefix):]
    return option if option in dict(effort_options(choice)[0]) else None


def effort_options(choice):
    """Every 思考预算 option a card or the page may send for the menu entry ``choice``, and the one a choice nobody made
    takes: 推荐 (core/budgets.py's default, for a card sent before), the levels from the lowest up, 模型原生默认 for a
    budget-preset model with a plain preset; a model without levels only 模型自动管理. The levels and the default are
    core/budgets.py's: no card or page lists, orders or defaults them its own way."""
    registered = budgets.of(choice)
    if not registered.levels:
        return [('default', AUTO_EFFORT_LABEL)], 'default'
    options = [(RECOMMENDED, '推荐 · ' + registered.default), *((level, level) for level in registered.levels)]
    # A budget-preset model's native default is its plain preset; a model with budget presets only has none.
    options += [('default', '模型原生默认（不指定）')] if '' in choice.get('presets', {'': ''}) else []
    return options, RECOMMENDED


def budget_options(choice):
    """The 思考预算 row's (options, default): effort_options as the settings lists name them (推荐 high)."""
    options, default = effort_options(choice)
    return [(value, label.replace('推荐 · ', '推荐 ')) for value, label in options], default


def plain_budgets(choice):
    """The 思考预算 options of ``choice`` on every card (设置, 代答, the launch card, 换配置) and the web page: its levels
    from the lowest up (core/budgets.py), each by its name; not 推荐 or 模型原生默认, which do not say what they run (the
    owner asked them off the 设置 card, T615, then off the launch and 换配置 cards too). A model without levels keeps its
    one 模型自动管理. effort_options keeps the whole list: a card sent before may still send one of them."""
    return [(level, level) for level in budgets.of(choice).levels] or [('default', AUTO_EFFORT_LABEL)]


def plain_budget(choice, effort=''):
    """The level a 思考预算 row draws chosen for the saved ``effort`` on ``choice``, on every card and page alike: that
    level where the model offers it, else the one it runs (core/budgets.py ``runs``: 推荐 or 模型原生默认 of a card sent
    before its default, a level the model lacks the nearest one below); the default for none saved; 'default'
    (模型自动管理) for a model without levels."""
    registered = budgets.of(choice)
    return registered.runs(effort) if registered.levels else 'default'


def explicit(choices):
    """``choices`` without the entries that name no model of their own (NATIVE, Claude Code's "Default
    (recommended)": whichever model it picks), as the 设置 card's 模型 rows list them (T615)."""
    return {key: entry for key, entry in choices.items() if key.partition(':')[2] != NATIVE}


def offered_models(choices, keep=''):
    """The models a launch or 换配置 card lists: ``choices`` without Claude Code's "Default (recommended)" (explicit, as
    the 设置 card lists them, T615), but ``keep`` (the card's selected one: a topic bound to it, a card sent before) and
    the entry of a Harness that has no other."""
    named = explicit(choices)
    covered = {harness_of(key, entry) for key, entry in named.items()}
    return {key: entry for key, entry in choices.items()
            if key in named or key == keep or harness_of(key, entry) not in covered}


def effort_text(choice, selected):
    """How the summary names the budget ``selected`` (an effort_options value): by the level it runs (plain_budget), as
    the 思考预算 row draws it."""
    if not budgets.of(choice).levels:
        return '模型自动管理'
    return plain_budget(choice, selected)


def work_modes(choice, selected, *, known=True):
    """(modes, mode): the work modes of the menu entry ``choice`` (``known``: only those core/defaults.py WORK_MODES
    names) and the one ``selected`` keeps, else the first ('' for a model without modes)."""
    modes = [mode for mode in choice.get('work_modes') or () if not known or mode in WORK_MODES]
    return modes, selected if selected in modes else modes[0] if modes else ''


def chosen_work_mode(choice, selected):
    """The work mode a launch or switch binds for a menu entry: the card's choice ('' its first) where the
    model has modes, stored as core/defaults.stored_work_mode keeps it; '' for a model without modes."""
    modes = choice.get('work_modes') or ()
    if not modes:
        return ''
    mode = selected or modes[0]
    if mode not in modes:
        raise ValueError('该模型不支持此工作模式')
    return stored_work_mode(mode)


def budget_effort(choice, option):
    """The effort a budget option of the launch card's menu runs with: the level core/budgets.py runs it at ('' for
    模型原生默认: the model's own default)."""
    return '' if option == 'default' else budgets.of(choice).runs(option)


def preset_choice(choices, harness, model):
    """(key, budget) of the menu entry that runs ``harness``'s preset ``model``, 'default' for the plain
    preset, or None. A budget preset saved before one entry per model, or bound to a topic, is found this way."""
    for key, entry in choices.items():
        if entry.get('harness') == harness:
            budget = next((b for b, preset in (entry.get('presets') or {}).items() if preset == model), None)
            if budget is not None:
                return key, budget or 'default'
    return None


def find_choice(choices, key):
    """(key, budget) of a route key from a saved default, a draft or an older card: a menu entry, with the
    card's own default budget (''), or a budget preset with its budget; None when neither is on the menu."""
    if not isinstance(key, str):
        return None
    if key in choices:
        return key, ''
    harness, _, model = key.partition(':')
    return preset_choice(choices, harness, model)


def entry_of(choices, harness, model):
    """The menu entry of ``harness``'s ``model``, else None (none chosen, or gone from the catalog)."""
    return choices.get(f'{harness}:{model}') if harness and model else None


def default_entry(choices, harness):
    """The menu entry of the model ``harness`` runs with none chosen: the butler's topic.json then has no model
    and Claude Code runs without --model (backends/claude/argv.py), its catalog's NATIVE entry, "Default
    (recommended)"; else the one its catalog names recommended; None when there is neither."""
    entry = entry_of(choices, harness, NATIVE)
    return entry if entry is not None else next(
        (entry for key, entry in choices.items() if harness_of(key, entry) == harness
         and 'recommended' in str(entry.get('display_name') or '').lower()), None)


def provider_key(choices, harness, model):
    """The provider of ``harness``'s ``model``: its menu entry's, else the one its id's prefix names
    (core/providers.py provider_of: acme/gpt-6-astra is Acme's), so a saved model id says its provider."""
    entry = entry_of(choices, harness, model)
    if entry is not None:
        return entry.get('provider', '')
    found = provider_of(harness, model)
    return found.key if found else ''


def model_provider(harness, model, choices):
    """The 供应商 row's choice: ``model``'s provider; with no model, the Harness's one provider, or '' (as the last
    launch, the Bridge's or Claude Code's default) when it has several."""
    providers = tiers(choices, harness)[1]
    if model:
        return provider_key(choices, harness, model)
    return next(iter(providers)) if len(providers) == 1 else ''


def butler_harnesses(choices):
    """{name: title} of the Harnesses on the menu that can run the butler (their entries say ``bridge_tools``,
    app/launch_models.py), in menu order."""
    return {name: title for name, title in tiers(choices, '')[0].items()
            if any(entry.get('bridge_tools') for key, entry in choices.items() if harness_of(key, entry) == name)}


def models_of(choices, harness, provider=None):
    """{model id: name} of ``harness``'s models (of ``provider``, all when None) as the launch card's 模型 row lists
    them (tiers): the same filter, order and names."""
    return {key.partition(':')[2]: name for key, name in tiers(choices, harness, provider)[2].items()}
