"""The tests' check that nothing changes a record a readonly read handed out (core/store.py JsonDirectoryStore.query, and
core/file_cache.py read_object_cached without a copy: core/projects.py read_record, lead_record and records ``readonly``).

``install`` (from this package's ``__init__``, before any test module loads covey) wraps ``JsonDirectoryStore.query``
and ``file_cache.read_object_cached``: with ``readonly=True`` (``copy_result=False``) each record comes as a ``Frozen``
view of the cached one, a dict (its lists ``FrozenList``) that raises ``RecordChanged`` on any change, nested ones
included. In the Bridge such a record is the one every other reader gets too, so a reader that changes it fails the
test it runs in instead of what the others see.

What a copy of one gives is as in the Bridge: ``copy.deepcopy`` gives plain dicts and lists, free to change; ``dict(view)``
and ``copy.copy`` a plain dict whose nested values are still the shared ones, so still views.
"""
from __future__ import annotations

import copy


class RecordChanged(TypeError):
    """A record of a readonly query was changed."""


def _refuse(self, *args, **kwargs):
    raise RecordChanged("a record a readonly query handed out was changed (core/store.py JsonDirectoryStore.query)")


def frozen(value):
    """``value`` as a view that refuses changes: dicts and lists, all the way down."""
    if isinstance(value, dict) and not isinstance(value, Frozen):
        return Frozen(value)
    if isinstance(value, list) and not isinstance(value, FrozenList):
        return FrozenList(value)
    return value


def thawed(value):
    """A plain copy of ``value``, views and all, free to change."""
    if isinstance(value, dict):
        return {key: thawed(item) for key, item in value.items()}
    if isinstance(value, list):
        return [thawed(item) for item in value]
    return copy.deepcopy(value)


class Frozen(dict):
    __slots__ = ()

    def __init__(self, *args, **kwargs):
        super().__init__()
        dict.update(self, {key: frozen(item) for key, item in dict(*args, **kwargs).items()})

    __setitem__ = __delitem__ = __ior__ = clear = pop = popitem = setdefault = update = _refuse

    def __copy__(self):
        return dict(self)

    def __deepcopy__(self, memo):
        return thawed(self)

    def __reduce_ex__(self, protocol):
        return dict, (thawed(self),)


class FrozenList(list):
    __slots__ = ()

    def __init__(self, items=()):
        super().__init__(frozen(item) for item in items)

    __setitem__ = __delitem__ = __iadd__ = __imul__ = _refuse
    append = extend = insert = pop = remove = clear = sort = reverse = _refuse

    def __copy__(self):
        return list(self)

    def __deepcopy__(self, memo):
        return thawed(self)

    def __reduce_ex__(self, protocol):
        return list, (thawed(self),)


def install() -> None:
    from covey.core import store

    real = store.JsonDirectoryStore.query
    if getattr(real, "readonly_checked", False):
        return

    def query(self, where=None, readonly=False, **kwargs):
        if not readonly:
            return real(self, where, **kwargs)
        return [(path, frozen(record)) for path, record in real(self, where, readonly=True, **kwargs)]

    query.readonly_checked = True
    query.unchecked = real
    store.JsonDirectoryStore.query = query

    from covey.core import file_cache

    read = file_cache.read_object_cached

    def read_object_cached(path, copy_result=True):
        found = read(path, copy_result=copy_result)
        return found if copy_result else frozen(found)

    read_object_cached.unchecked = read
    file_cache.read_object_cached = read_object_cached

    from covey.core import memstore

    review = memstore.review_items

    def review_items(state_dir, *, states=("open",)):
        return [frozen(item) for item in review(state_dir, states=states)]

    review_items.unchecked = review
    memstore.review_items = review_items
