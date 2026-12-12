"""The group records (app/access.py says what they decide): one per group, ``<state>/groups/<sha256(chat_id)>.json``,
with ``chat_id``, ``active``, ``external`` and the fields app/access.py lists. Read and written here only; a change
happens under the record's lock and makes no Feishu call (the chat lookup runs before it is taken)."""
from __future__ import annotations

import hashlib

from covey.core.locks import resource_lock
from covey.core.state import read_object, utc_now_iso, write_json

GROUPS_DIR = 'groups'
# What an older release wrote while a group waited for the owner's word on its confirmation card (T987 took the card
# out): dropped once the group opens.
WAITING = ('pending_at', 'pending_by', 'asking_at')


def group_path(state_dir, chat_id):
    return state_dir / GROUPS_DIR / (hashlib.sha256(chat_id.encode()).hexdigest() + '.json')


def read_group(state_dir, chat_id) -> dict:
    """The group's record; {} for a direct chat or a group no message was served in yet."""
    if not chat_id or state_dir is None:
        return {}
    record = read_object(group_path(state_dir, str(chat_id)))
    return record if record.get('chat_id') == chat_id else {}


def list_groups(state_dir) -> list:
    """Every group record (``read_group``'s, each naming its own ``chat_id``), in no order; [] without the folder. Read only:
    the web page's groups (app/access.py web_groups) list them, no decision does."""
    if state_dir is None:
        return []
    try:
        names = sorted(path.name for path in (state_dir / GROUPS_DIR).iterdir() if path.name.endswith('.json'))
    except OSError:
        return []
    found = []
    for name in names:
        record = read_object(state_dir / GROUPS_DIR / name)
        chat_id = record.get('chat_id')
        if isinstance(chat_id, str) and chat_id and name == hashlib.sha256(chat_id.encode()).hexdigest() + '.json':
            found.append(record)
    return found


def save_group(state_dir, chat_id, change) -> dict:
    """Apply ``change(record)`` to the group's record under its lock (a new group's: inactive, external unknown) and
    write it when it changed; the record as it is now. ``change`` returns None to leave it."""
    path = group_path(state_dir, chat_id)
    with resource_lock('group', path):
        record = read_group(state_dir, chat_id) or {'chat_id': chat_id, 'active': False, 'external': None}
        updated = change(dict(record))
        if updated is not None and updated != record:
            write_json(path, updated, ensure_ascii=False, indent=2)
        return updated or record


def decided(record):
    """``record`` without an older release's wait for the owner's word (WAITING dropped)."""
    for key in WAITING:
        record.pop(key, None)
    return record


def activated(record, owner, external):
    """``record`` as the lookup's ``external`` decides it: active unless external, and then activated by ``owner`` (the
    owner's open_id, also when a member's @ opened it: app/access.py member_message)."""
    record.update(external=external, active=not external)
    if not external:
        record.update(activated_by=owner, activated_at=utc_now_iso())
        record.pop('deactivated_at', None)
        record.pop('deactivated_by', None)
        decided(record)
    return record
