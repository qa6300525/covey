"""What a butler tool handler gets besides its request (docs/butler.md): the Bridge's runtime, topic
routes, messenger and state, built once in app/unified.py. A handler is ``handler(env, request) -> dict`` with
request a core/butler_requests.py Request and the answer {"ok": bool, "text": str, "data": dict}; each module that
has handlers names them in a module-level ``TOOLS`` dict (tool name -> handler), the names of
core/butler_tool_specs.py."""
from __future__ import annotations

import contextlib
import dataclasses
import threading
from pathlib import Path
from typing import Any

_serving = threading.local()  # The chat of the butler whose call this thread runs (ButlerEnv.serving).


@dataclasses.dataclass
class ButlerEnv:
    runtime: Any  # app/runtime.py Runtime: log, access (owner_space(), owner_chat(), is_owner()).
    topics: Any  # app/topics.py Topics: apps by Harness name, default, target(), route().
    messenger: Any  # feishu/messenger.py Messenger.
    voice: Any  # The Bridge's own notices' voice (topics.voice).
    state_dir: Path
    profile: str
    settings: Any = None  # app/web/web_settings.py Parts: what the web page's 设置 reads and changes through.
    projects: Any = None  # app/project/projects.py Projects (COVEY_PROJECTS=1): topic_start's ``project`` and the 派发卡's upgrade.
    tidy: Any = None  # app/project/project_tidy.py ProjectTidy (COVEY_PROJECT_TIDY): projects_tidy and the web page's ``tidy``.
    collab: Any = None  # app/collab/collab_flow.py Collaboration (COVEY_COLLAB): what the web page's ``say`` and ``stop`` start and stop (app/web/web_ops.py).
    owner_send: Any = None  # app/proxy/owner_send.py OwnerSend: what the web page's ``owner_send_act`` calls (app/web/web_ops.py).
    # The enabled extensions' feature objects (core/extensions.py features): a section of the 设置 page's 配置 each may add and change
    # (app/web/web_settings.py ``extensions``, ``change_extension``).
    features: tuple = ()
    web_client: Any = None
    council_cards: Any = None
    council_start: Any = None
    revisits: Any = None

    def chat(self) -> str:
        """The chat of the butler whose call this thread runs (``serving``: each chat with a butler has its
        own, Access.agent_chat); else the owner's private chat with the bot, '' before the owner has written there."""
        return getattr(_serving, "chat", "") or self.runtime.access.owner_space() or ""

    @staticmethod
    @contextlib.contextmanager
    def serving(chat):
        """``chat()`` is ``chat`` in this thread while the block runs ('' leaves the owner's)."""
        before, _serving.chat = getattr(_serving, "chat", ""), str(chat or "")
        try:
            yield
        finally:
            _serving.chat = before


def reply(ok: bool, text: str, **data) -> dict:
    return {"ok": bool(ok), "text": str(text), "data": data}


def arg_text(value, limit=0) -> str:
    """A tool call's text argument: ``value`` stripped when it is a str ("" for anything else), cut to ``limit``
    characters when ``limit`` is given (no ellipsis)."""
    text = value.strip() if isinstance(value, str) else ""
    return text[:limit] if limit else text
