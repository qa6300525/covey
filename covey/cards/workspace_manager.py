"""What is left of the retired 工作区 card, which no entry sends any more (an older card's buttons say 已下线,
app/launch/workspace_manager.py): the shape of its buttons (``MANAGER_PREFIX``, ``row_key``) and what the web page's old 工作区
page takes (``list_entries``, ``tag_words``, ``tail``)."""
from __future__ import annotations

import hashlib

from covey.core import devices

# The retired card's buttons: bridge_wsm_<token>:<revision>:<verb>-<key>, the key naming the workspace (row_key).
MANAGER_PREFIX = 'bridge_wsm_'


def row_key(name):
    """A row button's key: the name's hash, so a click acts on its row's workspace however the list
    moved since it was drawn (a task's start reorders it)."""
    return hashlib.sha256(name.encode('utf-8')).hexdigest()[:12]


def ordered_names(config):
    """The launch card's menu order: most recently used first."""
    return sorted(config['workspaces'], key=lambda name: -config.get('recent', {}).get(name, 0))


def list_entries(config, status):
    """The card's order: the default first, then the launch card's."""
    names = sorted(ordered_names(config), key=lambda name: name != config['default'])
    return [{'name': name, 'path': config['workspaces'][name], 'state': status.get(config['workspaces'][name]),
             'used': config.get('recent', {}).get(name),
             # A device's workspace (alias:path) says so; none exist unless devices are on.
             **({'device': config['workspaces'][name].partition(':')[0]}
                if devices.is_device_value(config['workspaces'][name]) else {})} for name in names]


def tail(path, size=120):
    return path if len(path) <= size else '…' + path[-(size - 1):]


def tag_words(entry, default):
    """The row's tags as (text, colour), for the web page's old 工作区 page."""
    return ([('兜底', 'neutral')] if entry['name'] == default else []) + (
        [('设备 ' + entry['device'], 'blue')] if entry.get('device') else []) + (
        [('目录不存在', 'red')] if entry['state'] is False else [('未确认', 'neutral')] if entry['state'] is None else [])
