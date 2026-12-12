"""直答话题 (docs/usage.md 直答话题): ``/agent <要做的事>`` opens a topic that answers with its final words alone, the switch,
the command's words and the topic.json field that marks such a topic.

A 直答话题 has no launch card, no task card and nothing relayed: the message ``/agent …`` gets reactions (OnIt, then
DONE or CrossMark) and the answer is a plain Markdown message in its thread (core/placement.py ANSWER_ROLE). A message in
its thread goes on with the same topic, as quietly. The Bridge's side is app/clicks/agent_command.py.

- ``enabled``: COVEY_AGENT_COMMAND, off unless set (1); off, ``/agent …`` is an ordinary message as before. A topic
  marked before keeps its way whatever the switch says (its topic.json says it). An extension may open such topics
  itself whatever the switch (covey_internal's /agent in any chat).
- ``request_of``: the words after a leading ``/agent`` ('' for the command alone), None for any other text.
- ``answer_only``: whether a topic is one (topic.json ``answer_only`` true), one stat a call as core/projects.py
  topic_project reads ``project``; core/topics.py set_answer_only writes it.

Standard library and core only: cards and the task runner read it through core/placement.py.
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from covey.core import channel_ids, file_cache
from covey.core.state import read_object
from covey.core.topics import topic_file

COMMAND = "/agent"
FIELD = "answer_only"  # topic.json: true for a 直答话题.
# What a client may put around a typed command (as core/app_manifest.py SLASH_INVISIBLE): zero-width and no-break spaces.
_SPACE = " \t\r\n\u200b\u200c\u200d\ufeff\u00a0"
_LEAD = re.compile(r"^[" + _SPACE + r"]*/agent(?=$|[" + _SPACE + r"])", re.IGNORECASE)
_CACHE_MAX = 4096
_cache: dict = {}
_cache_lock = threading.Lock()


def enabled(environ=None) -> bool:
    """``/agent …`` in a chat the bot is in opens a 直答话题 by default."""
    return True


def request_of(text) -> str | None:
    """The words after a leading ``/agent`` in ``text`` (stripped; '' for the command alone), None when ``text`` does not
    start with it (``/agents``, ``/agent2``, a path such as ``/agent/x`` or any other text)."""
    if not isinstance(text, str):
        return None
    found = _LEAD.match(text)
    return None if found is None else text[found.end():].strip(_SPACE)


_ANYWHERE = re.compile(r"/agent(?=$|[" + _SPACE + r"<])[" + _SPACE + r"]*", re.IGNORECASE)


def without_command(content) -> str:
    """A message's ``content`` (as the event gives it: plain text, lark-cli's ``<p>…</p>``, or the JSON of a text or post
    message) with its leading ``/agent`` taken out, everything else as it was: the first ``text`` of the JSON that starts
    with it, else the first ``/agent`` of the plain text. The content as it was when there is none."""
    if not isinstance(content, str):
        return content
    try:
        parsed = json.loads(content)
    except ValueError:
        parsed = None
    if isinstance(parsed, (dict, list)):
        done = []

        def walk(node):
            if done:
                return node
            if isinstance(node, dict):
                text = node.get("text")
                if isinstance(text, str) and request_of(text) is not None:
                    done.append(True)
                    return {**node, "text": request_of(text)}
                return {key: walk(value) for key, value in node.items()}
            if isinstance(node, list):
                return [walk(value) for value in node]
            return node
        changed = walk(parsed)
        return json.dumps(changed, ensure_ascii=False) if done else content
    return _ANYWHERE.sub("", content, count=1)


def outside_chat(data) -> str:
    """The chat of a 直答话题 that a channel plugin opened outside the owner's own chats (``/agent …`` the owner typed in someone's
    private chat or in a group the plugin mirrors), from its topic.json ``data``; '' for any other topic. The web page may fetch
    such a topic and show it, read only beside stopping it (app/web/web_ops.py OUTSIDE_OPS): writing into it from the page would
    run a turn as the owner in a session whose answers go back to that chat, with the owner's memory it must not read."""
    chat = str(data.get("chat_id") or "") if isinstance(data, dict) else ""
    if not chat or data.get(FIELD) is not True or data.get("proxy") or not isinstance(data.get("external_session"), dict):
        return ""
    return chat if channel_ids.EXTERNAL_CHAT_ID.fullmatch(chat) else ""


def answer_only(state_dir, topic_id) -> bool:
    """Whether ``topic_id``'s topic.json marks it a 直答话题 (``FIELD`` true). One stat a call: the file is read again only
    once its inode, mtime or size changed (each write replaces it). False when it cannot be told. Never raises."""
    if not state_dir or not isinstance(topic_id, str) or not topic_id or "/" in topic_id or topic_id == "..":
        return False
    try:
        path = topic_file(Path(state_dir), topic_id)
        key = (str(state_dir), topic_id)
        stamp = file_cache.stamp(path)
        if stamp is None:
            with _cache_lock:
                _cache.pop(key, None)
            return False
        with _cache_lock:
            kept = _cache.get(key)
        if kept is not None and kept[0] == stamp:
            return kept[1]
        found = read_object(path).get(FIELD) is True
        with _cache_lock:
            if len(_cache) >= _CACHE_MAX:
                _cache.clear()
            _cache[key] = (stamp, found)
        return found
    except Exception:  # noqa: BLE001 - an ordinary topic, as before
        return False
