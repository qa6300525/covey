"""Several accounts of one Harness and their quotas (core/gates.py ACCOUNT_POOL: Antigravity's Google accounts): the one
way the app reaches them, through the backend that declares the pool (``backend.account_pool()``), never by importing a
backend. The quota watch, the web's 账号与额度, the 额度恢复 line and the 辅助模型's readiness read them here.

A pool is what its backend gives: ``configured(environ=None)``, ``snapshots(state_dir, environ=None)`` (the panel's
snapshots, one a model group, core/quota.py), ``probe_accounts(state_dir, command, environ, which)`` (asks each account),
``label_of(group)``, ``GROUP_ID``, ``GROUPS`` and ``GROUP_LABELS`` (backends/agy/accounts.py has them).

A Harness that reads its own sign-in's limits with no turn (core/gates.py QUOTA_SOURCE: Codex) gives a quota source
instead (``backend.quota_source(command)``, core/quota_sources.py Source), read with the others: ``sources``.
"""
from __future__ import annotations

import threading

from covey.app.harnesses import backend_of, declared, title_of
from covey.core import gates, quota_sources
from covey.core.roster import NAMES

_LOCK = threading.Lock()
_BACKENDS: dict = {}


def pooled() -> tuple:
    """The Harnesses that declare a pool of accounts, in the roster's order."""
    found = declared(gates.ACCOUNT_POOL)
    return tuple(name for name in NAMES if name in found)


def _backend(name):
    with _LOCK:
        backend = _BACKENDS.get(name)
        if backend is None:
            backend = _BACKENDS[name] = backend_of(name)
        return backend


def pool(name=None):
    """The pool of the Harness ``name`` (None: the first that has one), or None when it has none."""
    names = pooled()
    found = name if name is not None else (names[0] if names else None)
    return _backend(found).account_pool() if found in names else None


def title(name) -> str:
    """The name the owner reads for the pool of the Harness ``name``: the Harness's title (its spec's)."""
    return title_of(name)


def pools() -> list:
    """(Harness name, its pool) of each Harness that has one."""
    return [(name, _backend(name).account_pool()) for name in pooled()]


def sources(apps, environ=None) -> tuple:
    """(sources, problem) the quota watch and 刷新 read: one a Harness of ``apps`` (name -> the Bridge's app of each
    enabled Harness) that declares QUOTA_SOURCE, with the command its turns run, then core/quota_sources.py ``sources``
    (an extension's, a plugin's, quota-sources.json's) but one of the same id."""
    if not quota_sources.enabled(environ):
        return [], ""
    found = [_backend(name).quota_source(list(app.harness.context.backend_cmd))
             for name, app in sorted((apps or {}).items()) if name in declared(gates.QUOTA_SOURCE)]
    others, problem = quota_sources.sources(environ)
    ids = {source.id for source in found}
    return found + [source for source in others if source.id not in ids], problem
