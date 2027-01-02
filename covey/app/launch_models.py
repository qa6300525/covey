"""Local launch choices; slow native catalog probes never run on card clicks."""
from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import NamedTuple

from covey.core.harness import backend_capabilities
from covey.core.model_names import claude_version_name, readable_model
from covey.core import gateways, model_health
from covey.core.providers import RETIRED_PREFIXES, menu_name, provider_of
from covey.core.roster import NAMES
from covey.core.state import read_json, read_object, write_json

def spelled(text):
    return re.sub('[-_ ]+', ' ', text.lower())


def readable_name(model, name):
    """A name that only spells out its id (gpt 6 astra, ali-deepseek-v4.1-flash) reads like the Codex and
    Claude entries (GPT-6 Astra, DeepSeek V4.1 Flash); a name of its own (DeepSeek V4 Pro) is kept."""
    return readable_model(model) if spelled(name) == spelled(model) else name


def readable_names(models):
    return {model: {**row, 'display_name': readable_name(model, str(row.get('display_name') or model))}
            for model, row in models.items()}


def codex_names(models):
    """Codex's models read like the others: its gateways' ones ("gpt-6-astra (Acme)") and its own ones that only spell
    out their id ("GPT-6-Luna", which reads oddly next to the same model from another gateway) as "GPT-6 Astra", "GPT-6 Luna"."""
    rows = {}
    for model, row in models.items():
        gateway = gateways.for_model('codex', model) or gateways.for_model('pi', model)
        bare = model.removeprefix(gateway.prefix) if gateway else model
        name = str(row.get('display_name') or bare)
        if gateway:
            name = name.removesuffix(f' ({gateway.display})')
        rows[model] = {**row, 'display_name': readable_name(bare, name)}
    return rows


CLAUDE_TIER_ALIASES = frozenset({'default', 'opus', 'sonnet', 'haiku', 'fable'})


def claude_names(models):
    """Format Claude Code's catalog entries:
    - When multi-route ``modelPicker`` entries (``Model · Route``) are present, hide duplicate built-in tier aliases
      (``default``, ``opus``, ``sonnet``, ``haiku``, ``fable``) and keep full model + route names aligned with Codex/AGY
      (normalizing bare hyphenated model prefixes like ``GPT-6.2-Sol · Codex`` → ``GPT-6.2 Sol · Codex``).
    - For gateway models (e.g. ``ark/<model>``), strip the trailing `` (<display>)`` suffix since ``model_label``
      already prefixes ``Harness · provider · ...``.
    - For plain single-gateway catalogs without ``·`` route labels, keep ``Claude Opus 5`` → ``Opus 5`` while never
      truncating compound brand names such as ``Claude Share ...`` or ``Claude Code ...``."""
    has_routed = any(' · ' in str(row.get('display_name') or '') for row in models.values())
    rows = {}
    for model, row in models.items():
        if has_routed and model in CLAUDE_TIER_ALIASES:
            continue
        gateway = gateways.for_model('claude', model)
        name = str(row.get('display_name') or model)
        bare = re.sub(r'\[[^\]]*\]$', '', model.removeprefix(gateway.prefix) if gateway else model.rsplit('/', 1)[-1])
        if gateway:
            name = name.removesuffix(f' ({gateway.display})')
            rows[model] = {**row, 'display_name': readable_name(bare, name)}
        elif ' · ' in name:
            head, sep, tail = name.partition(' · ')
            rows[model] = {**row, 'display_name': readable_name(bare, head) + sep + tail}
        elif not has_routed and name.startswith('Claude ') and not name.startswith(('Claude Share ', 'Claude Code ')):
            rows[model] = {**row, 'display_name': name.removeprefix('Claude ')}
        else:
            rows[model] = {**row, 'display_name': readable_name(bare, name)}
    return rows


def catalog_changed(choice, live):
    """Whether a card's menu entry is gone from the live catalogue or offers other budgets there."""
    return not live or any(live.get(k) != choice.get(k) for k in ('levels', 'recommended', 'presets'))


def run_choice(choice, effort):
    """(model, effort) a menu entry starts with for a budget ('' the native default): a budget-preset model the
    preset of that budget, with that budget, so the runtime's exact preset check holds."""
    presets = choice.get('presets')
    if presets is None:
        return choice['model'], effort
    if effort not in presets:
        raise ValueError('该模型不支持此思考预算，可选：' + ' / '.join(choice['levels']))
    return presets[effort], (choice.get('run_efforts') or {}).get(effort, effort)


# The model selects' Harness blocks, the owner's most used first; a Harness not
# listed follows in roster order (an extension's Harness where its manifest puts it). The models a chat chose lately come before these blocks (app/model_usage.py).
MENU_ORDER = ('claude',)


def harness_rank(name):
    return MENU_ORDER.index(name) if name in MENU_ORDER else len(MENU_ORDER) + (NAMES.index(name) if name in NAMES else len(NAMES))


def first_models(models, first):
    """``models`` with those ``first`` names (harnesses.json's ``models_first`` for the Harness) first, in that
    order, the rest as they were. A name is an entry's model id (with or without ``[1m]``) or one of its presets."""
    if not first:
        return models
    def rank(item):
        model, row = item
        bare = re.sub(r'\[[^\]]*\]$', '', model)
        names = {model, bare, *(row.get('presets') or {}).values()}
        return next((i for i, name in enumerate(first) if name in names or re.sub(r'\[[^\]]*\]$', '', name) in names),
                    len(first))
    return dict(sorted(models.items(), key=rank))


class CatalogFilter(NamedTuple):
    """How a Harness's cached catalog becomes its part of the menu (available_models)."""
    hidden: tuple = ()  # Model id prefixes never offered, matched on the id after any "<gateway>/" in front.
    live: object = None  # (models, app) → the models still served, or None.
    view: object = dict  # The catalog as the model selects show it, where its own names or order are not readable.

    def apply(self, models, app):
        # Nor a removed provider's model from a catalog saved before it was removed.
        models = {model: row for model, row in models.items()
                  if not model.startswith(tuple(RETIRED_PREFIXES)) and not model.rsplit('/', 1)[-1].startswith(self.hidden)}
        return self.view(self.live(models, app) if self.live else models)


# Harness name → its catalog filter; a Harness not listed offers its catalog as it is, but for RETIRED_PREFIXES, or
# as its backend says (``catalog_filter``). Claude offers Opus 5 and up, and Sonnet 5.5
# and Haiku 5.5 by their aliases sonnet and haiku (nothing below Opus 5): no
# claude-sonnet-*, claude-haiku-* or 4.x id, the older versions.
CATALOG_FILTERS = {
    'claude': CatalogFilter(hidden=('claude-sonnet-', 'claude-haiku-', 'claude-opus-4-'),
                            view=claude_names),
    'dsh': CatalogFilter(view=readable_names),
    'codex': CatalogFilter(view=codex_names),
    'pi': CatalogFilter(view=codex_names),
}


def catalog_filter(app):
    """How ``app``'s catalog becomes its part of the menu: CATALOG_FILTERS' entry for its Harness, else what its
    backend declares (``catalog_hidden``, ``catalog_live(models, state_dir)``, ``catalog_view(models)``; a backend
    must not import this module), else the catalog as it is."""
    known = CATALOG_FILTERS.get(app.spec.name)
    if known:
        return known
    backend = app.backend
    live = getattr(backend, 'catalog_live', None)
    state_dir = getattr(getattr(app.harness, 'context', None), 'state_dir', None)
    return CatalogFilter(hidden=tuple(getattr(backend, 'catalog_hidden', ())),
                         live=(lambda models, _app: live(models, state_dir)) if callable(live) else None,
                         view=getattr(backend, 'catalog_view', dict))


FRESH = 900  # Seconds a catalog its Harness last answered with is offered.
# A refresh that got no answer at all (RuntimeError: the Claude probe or a backend's helper timed out on a
# loaded machine, and the launch and 换配置 cards would lose both Harnesses for minutes) keeps the
# last answer offered this long after it; one answered without models (ValueError) does not.
KEEP_UNANSWERED = 3600


_UNSET = object()


def _clear_skipped_catalog(ctx, harness_name: str) -> None:
    """Remove stale launch-models cache when a backend skips background refresh (e.g. unconfigured dsh or unsigned-in agy)."""
    path = ctx.state_dir / 'launch-models' / (harness_name + '.json')
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        logging.getLogger(__name__).warning(
            'launch catalog cleanup failed harness=%s: %s', harness_name, type(exc).__name__,
        )


def refresh_catalog(app, ctx, background: bool = False):
    bg_refresh = getattr(app.backend, 'refresh_model_catalog_background', None) if background else None
    refresh = bg_refresh if callable(bg_refresh) else getattr(app.backend, 'refresh_model_catalog', None)
    catalog = refresh(ctx) if callable(refresh) else app.models.backend_model_catalog(ctx)
    if not isinstance(catalog, dict) or not catalog:
        raise ValueError('模型目录暂不可用')
    clean = {}
    for model, row in catalog.items():
        if row.get('status') in ('deprecated', 'removed') or row.get('hidden'):
            continue
        # A level served by another provider (a budget preset) is that model, not
        # a budget of this one; offering it would pair the model with a foreign preset.
        levels = [r['effort'] for r in row.get('supported_reasoning_levels', [])
                  if isinstance(r.get('effort'), str) and r['effort'] and r.get('provider', model) == model]
        # Every budget a catalog maps a preset to, each the preset that serves it: a backend's catalog_view lists the model once.
        family = {r['effort']: r['provider'] for r in row.get('supported_reasoning_levels', [])
                  if isinstance(r.get('effort'), str) and r['effort'] and isinstance(r.get('provider'), str)}
        recommend = getattr(app.backend, 'recommended_reasoning_effort', None)
        recommendation = recommend(ctx, model, levels) if callable(recommend) else ''
        clean[model] = {'display_name': row.get('display_name') or model,
                        'levels': levels, 'default': row.get('default_reasoning_level') or '', 'recommended': recommendation,
                        **({'family': family} if family else {}),
                        **({'resolved_model': row['resolved_model']} if row.get('resolved_model') else {}),
                        **({'override_pinned': True} if row.get('override_pinned') else {})}
    write_json(ctx.state_dir / 'launch-models' / (app.spec.name + '.json'), {'updated_at': time.time(), 'models': clean},
               ensure_ascii=False)
    model_health.clear_unavailable_if_listed(ctx.state_dir, app.spec.name, clean.keys())
    return clean


def available_models(topics, ctx):
    """Launchable models by route key in a fixed order: in ``enabled_harnesses`` order when explicitly configured in
    harnesses.json, else MENU_ORDER, each in its catalog's order with ``models_first`` ahead."""
    result = {}
    order = list(topics.apps) if getattr(topics, 'explicit_order', False) else sorted(topics.apps, key=harness_rank)
    for name in order:
        app = topics.apps[name]
        # A Harness with work modes offers them with each model, its default first.
        modes = {'work_modes': list(app.backend.work_modes)} if getattr(app.backend, 'work_modes', ()) else {}
        # A Harness that can redact offers the 敏感词脱敏 choice with each model (core/redaction.py).
        capabilities = backend_capabilities(app.backend, ctx)
        modes = {**modes, 'redaction': True} if capabilities.redaction else modes
        # A Harness that can run the butler (its Bridge tools), on the 设置 card's 管家 tab (cards/butler_panel.py).
        modes = {**modes, 'bridge_tools': True} if capabilities.bridge_tools else modes
        # One the Bridge compacts: the 管家 tab's 压缩阈值 counts only there.
        modes = {**modes, 'compaction': True} if capabilities.compaction else modes
        try:
            cached = read_json(ctx.state_dir / 'launch-models' / (name + '.json'))
            # A failed background probe must not keep removed models forever; one that got no answer keeps the
            # last answer an hour (KEEP_UNANSWERED).
            keep = KEEP_UNANSWERED if cached.get('unanswered_at', 0) > cached['updated_at'] else FRESH
            if not 0 <= time.time() - cached['updated_at'] <= keep:
                continue
            models = catalog_filter(app).apply(cached['models'], app)
            models = first_models(models, (getattr(app.harness.context, 'options', None) or {}).get('models_first'))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue  # Only freshly verified native catalogs are launchable.
        for model, row in models.items():
            # The route is part of the model choice, never inferred from a name.
            provider = provider_of(name, model)
            source = {'source': provider.name} if provider and provider.name else {}
            # The 换配置 card's Harness and provider selects group the entries by these (cards/switch_form.py).
            route = {'title': app.spec.title, 'provider': provider.key if provider else '',
                     'provider_title': menu_name(provider, app.spec.title)}
            health = model_health.badge(ctx.state_dir, name, model) if getattr(ctx, 'state_dir', None) else None
            extra = {'health': health} if isinstance(health, dict) and health.get('state') != 'unknown' else {}
            result[name + ':' + model] = {**row, **source, 'harness': name, 'model': model,
                                          'label': model_label(app.spec.title, {**row, **source}), **route, **modes, **extra}
    return result


def model_label(title, row):
    """A model as every model select, receipt and task card names it: Harness · provider · model, the Harness's
    own provider left out (Codex · Acme · GPT-6 Astra, Claude · Opus 5.5; core/providers.py). What tells two apart
    comes before the model's name, as a topic's side panel shows only about 20 characters of an
    option."""
    return ' · '.join([title, *([str(row['source'])] if row.get('source') else []), str(row['display_name'])])


def gateway_free(name):
    """``name`` without a gateway's " (display name)" suffix."""
    return next((name.removesuffix(f' ({g.display})') for g in gateways.all_gateways() if name.endswith(f' ({g.display})')),
                name)


def shown_model(state_dir, harness, model):
    """How the answer card's 输入 names the model ``model`` (an id a backend reported it ran, such as Claude's
    claude-opus-5-5[1m]) of the Harness ``harness``: its cached catalog's name (the launch card's), else Claude's
    family and version (Opus 5.5), else the id; "" without one. Reads the cache only, never asks the backend."""
    model = str(model or "").strip()
    if not model:
        return ""
    bare = re.sub(r"\[[^\]]*\]$", "", model)
    rows = read_object(Path(state_dir) / 'launch-models' / (str(harness) + '.json')).get('models')
    rows = rows if isinstance(rows, dict) else {}
    for key in (model, bare):
        row = rows.get(key)
        if isinstance(row, dict) and row.get('display_name'):
            disp = gateway_free(str(row['display_name']))
            if ' · ' not in disp and disp.startswith('Claude ') and not disp.startswith(('Claude Share ', 'Claude Code ')):
                disp = disp.removeprefix('Claude ')
            return disp
    if claude_name := claude_version_name(bare):
        return claude_name
    return bare.rsplit('/', 1)[-1]


def note_unanswered(ctx, name):
    """Mark ``name``'s cached catalog as not renewed for want of an answer: offered on (KEEP_UNANSWERED)."""
    path = ctx.state_dir / 'launch-models' / (name + '.json')
    cached = read_object(path)
    if 'updated_at' in cached:
        write_json(path, {**cached, 'unanswered_at': time.time()}, ensure_ascii=False)


def end_unanswered(ctx, name):
    """A definite refusal or an empty catalog ends the grace from an earlier unanswered probe."""
    path = ctx.state_dir / 'launch-models' / (name + '.json')
    cached = read_object(path)
    if 'unanswered_at' in cached:
        del cached['unanswered_at']
        write_json(path, cached, ensure_ascii=False)


def refresh_once(topics, app, ctx):
    """One background refresh of ``app``'s catalog; a failure is logged with its reason, none while the Bridge
    stops (its helper dies with it: <Backend>Catalog_helper_failed). An unexpected one is
    logged too: raised, it would end the refresh and the Harness would leave the launch card until a restart."""
    skip = getattr(getattr(app, 'backend', None), 'catalog_refresh_skip', None)
    if callable(skip) and skip(ctx):
        app._catalog_transient_failures = 0
        _record_valid_credential_fp(app, _safe_credential_fingerprint(app, ctx))
        fp = _safe_fingerprint(app, ctx)
        if getattr(app, '_catalog_skipped_fp', _UNSET) != fp:
            _clear_skipped_catalog(ctx, app.spec.name)
            app._catalog_skipped_fp = fp
        return
    if getattr(app, '_catalog_skipped_fp', _UNSET) is not _UNSET:
        app._catalog_skipped_fp = _UNSET
    _record_valid_credential_fp(app, _safe_credential_fingerprint(app, ctx))
    try:
        refresh_catalog(app, ctx, background=True)
    except Exception as exc:
        if topics.runtime.shutdown.is_set():
            return
        suffix = ''
        if isinstance(exc, RuntimeError):
            note_unanswered(ctx, app.spec.name)
            failures = int(getattr(app, '_catalog_transient_failures', 0) or 0) + 1
            app._catalog_transient_failures = failures
            suffix = f' backoff={int(_refresh_wait_seconds(failures))}s failures={failures}'
        elif isinstance(exc, ValueError):
            end_unanswered(ctx, app.spec.name)
            app._catalog_transient_failures = 0
        topics.runtime.log(f'launch catalog unavailable harness={app.spec.name} error={type(exc).__name__} '
                           f'detail={" ".join(str(exc).split())[:80]}{suffix}')
        return
    app._catalog_transient_failures = 0
    _record_valid_credential_fp(app, _safe_credential_fingerprint(app, ctx))


STARTUP_STAGGER = 35  # Delay initial CLI catalog probe on multi-harness startup when a fresh cache already exists.
CATALOG_REFRESH_SECONDS = 300
CATALOG_BACKOFF_MAX_SECONDS = 1800  # 30 minutes cap for consecutive transient catalog refresh failures.
FINGERPRINT_POLL_SECONDS = 5
FINGERPRINT_MIN_GAP = 10.0


def _refresh_wait_seconds(failures: int) -> float:
    """Next background refresh interval: CATALOG_REFRESH_SECONDS normally, doubling per consecutive transient
    failure up to CATALOG_BACKOFF_MAX_SECONDS (30 minutes)."""
    base = CATALOG_REFRESH_SECONDS
    if failures <= 0:
        return base
    cap = max(base, CATALOG_BACKOFF_MAX_SECONDS)
    return min(base * (2 ** min(failures, 10)), cap)


def _safe_fingerprint(app, ctx):
    probe = getattr(getattr(app, 'backend', None), 'catalog_fingerprint', None)
    if not callable(probe):
        return None
    try:
        return probe(ctx)
    except Exception as exc:  # noqa: BLE001 - fingerprint failure falls back to timed polling
        logging.getLogger(__name__).warning('catalog fingerprint check failed harness=%s: %s', app.spec.name, exc)
        return None


def _safe_credential_fingerprint(app, ctx):
    probe = getattr(getattr(app, 'backend', None), 'catalog_credential_fingerprint', None)
    if not callable(probe):
        return None
    try:
        return probe(ctx)
    except Exception as exc:  # noqa: BLE001 - credential check failure falls back to timed polling
        logging.getLogger(__name__).warning('catalog credential check failed harness=%s: %s', app.spec.name, exc)
        return None


def _record_valid_credential_fp(app, cred_fp):
    """Remember the latest valid non-empty credential fingerprint; never overwrite a valid one with None."""
    if cred_fp is not None:
        app._catalog_last_valid_cred_fp = cred_fp
    elif getattr(app, '_catalog_last_valid_cred_fp', _UNSET) is _UNSET:
        app._catalog_last_valid_cred_fp = None


def _wait_for_next_refresh(topics, name, app, ctx, last_fp, last_at: float) -> bool:
    """Wait up to CATALOG_REFRESH_SECONDS (or exponential backoff up to CATALOG_BACKOFF_MAX_SECONDS after
    consecutive transient failures). While in backoff, ordinary fingerprint changes never puncture backoff;
    only valid non-empty new credentials (``catalog_credential_fingerprint``) clear backoff and wake immediately.
    Returns True on stop."""
    backend = getattr(app, 'backend', None)
    probe = getattr(backend, 'catalog_fingerprint', None)
    cred_probe = getattr(backend, 'catalog_credential_fingerprint', None)
    failures = int(getattr(app, '_catalog_transient_failures', 0) or 0)
    in_backoff = failures > 0
    wait_seconds = _refresh_wait_seconds(failures)
    if in_backoff and not callable(cred_probe):
        return topics.runtime.shutdown.wait(wait_seconds)
    if not callable(probe) and not callable(cred_probe):
        return topics.runtime.shutdown.wait(wait_seconds)
    if callable(cred_probe) and getattr(app, '_catalog_last_valid_cred_fp', _UNSET) is _UNSET:
        _record_valid_credential_fp(app, _safe_credential_fingerprint(app, ctx))
    baseline_cred = getattr(app, '_catalog_last_valid_cred_fp', _UNSET)
    deadline = time.monotonic() + wait_seconds
    while True:
        if topics.runtime.shutdown.is_set():
            return True
        if topics.apps.get(name) is not app:
            return True
        if callable(cred_probe):
            current_cred = _safe_credential_fingerprint(app, ctx)
            if current_cred is not None and current_cred != baseline_cred:
                app._catalog_last_valid_cred_fp = current_cred
                if in_backoff:
                    app._catalog_transient_failures = 0
                    topics.runtime.log(
                        f'launch catalog credentials updated harness={name}; clearing backoff and refreshing now'
                    )
                else:
                    topics.runtime.log(f'launch catalog credentials updated harness={name}; refreshing early')
                return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if topics.runtime.shutdown.wait(min(FINGERPRINT_POLL_SECONDS, remaining)):
            return True
        if topics.apps.get(name) is not app:
            return True
        if in_backoff:
            continue
        if time.monotonic() - last_at < FINGERPRINT_MIN_GAP:
            continue
        if callable(probe):
            current = _safe_fingerprint(app, ctx)
            if current is not None and current != last_fp:
                topics.runtime.log(f'launch catalog fingerprint changed harness={name}; refreshing early')
                return False


def _has_fresh_catalog(ctx, name: str) -> bool:
    try:
        cached = read_json(ctx.state_dir / 'launch-models' / (name + '.json'))
        return bool(cached.get('models')) and 0 <= time.time() - cached['updated_at'] <= FRESH - 60
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def start_catalog_refresh(topics):
    stagger = len(topics.apps) > 1

    def refresh(name, app, ctx, wait):
        if wait > 0 and topics.runtime.shutdown.wait(wait):
            return
        while not topics.runtime.shutdown.is_set() and topics.apps.get(name) is app:
            refresh_once(topics, app, ctx)
            last_at = time.monotonic()
            last_fp = _safe_fingerprint(app, ctx)
            if _wait_for_next_refresh(topics, name, app, ctx, last_fp, last_at):
                break

    for idx, (name, app) in enumerate(topics.apps.items()):
        ctx = app.harness.context
        wait = (STARTUP_STAGGER + idx * 5) if (stagger and _has_fresh_catalog(ctx, name)) else 0
        threading.Thread(target=refresh, args=(name, app, ctx, wait), daemon=True).start()
