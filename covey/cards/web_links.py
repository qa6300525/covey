"""The web page's addresses the cards link to, and the button that opens one: the 设置 pages (``settings_url``), 记忆
(``center_url``), 工作空间 (``workspace_url``) and a topic's conversation (``conversation_url``). Each is ``page_url``
(core/web_sync.py) and the page's path; '' without the web page, or with a ``page_url`` that has a query or a fragment (then
it is given as it is, but for a topic's conversation, which it would not open). A card may not import app/, so the
rule lives here and app/ reads it from here (app/web/web_memory.py center_url).
"""
from __future__ import annotations

from covey.cards.elements import plain
from covey.core import web_sync

MEMORY_PATH = "/settings/memory"  # The web page's 记忆, under its 设置 (web/client/src/cv/pathsDevices.ts MEMORY_TO).
WORKSPACE_PATH = "/settings/workspace"  # The web page's 工作空间, under its 设置 too (pathsDevices.ts WORKSPACE_TO): the home, paths, devices.
PROJECT_MEMORY = "/projects/{}/memory"  # A project page's 记忆 tab, where a project's memory is.
TOPIC_PATH = "/topics/{}"  # A topic's page on the web (web/client/src/cv/pages.tsx).
PROJECT_PATH = "/projects/{}"  # A project's page, its 对话 with the lead first (cards/project_card.py WEB_PATH).
BROWSER_TAB = "browser"  # ``?tab=browser``: the topic's page with its 网页签 open (docs/web.md 数据约定 v93).
SETTINGS_PAGES = {"config": "/settings/config", "proxy": "/settings/proxy", "about": "/settings/about"}  # The 设置 pages a card opens.
WEB_GO = "去网页改"  # The button of a card that sends the rest of its settings to the web page.


def settings_url(page) -> str:
    """The web page's 设置 page ``page`` (SETTINGS_PAGES: 模型 ``config``, 代答 ``proxy``, 能做什么 ``about``); '' without the page."""
    url = web_sync.page_url()
    if not url or "?" in url or "#" in url:
        return url
    return web_sync.page_link(url, SETTINGS_PAGES[page].lstrip("/"))


def center_url(code="", scope="") -> str:
    """The web page's 记忆 (app/web/web_memory.py center_url, the same rule): ``page_url`` + /settings/memory, with
    ``?code=<short code>`` opening that entry or ``?scope=<global|topics>`` that group; a project's (``scope`` p:<id>, no ``code``) is
    that project page's 记忆 tab, /projects/<id>/memory (the old ?scope=p:<id> the cards sent still gets there); '' without the page."""
    from urllib.parse import quote
    url = web_sync.page_url()
    if not url or "?" in url or "#" in url:
        return url
    if scope.startswith("p:") and scope[2:] and not code:
        return web_sync.page_link(url, PROJECT_MEMORY.format(quote(scope[2:], safe="")).lstrip("/"))
    query = f"?code={quote(code)}" if code else f"?scope={quote(scope)}" if scope else ""
    return web_sync.page_link(url, MEMORY_PATH.lstrip("/") + query)


def workspace_url(at="", **query) -> str:
    """The web page's 工作空间: ``page_url`` + /settings/workspace, ``?at=<home|agents|skills|devices|suggest>`` scrolling to that
    part, or the other keys of ``query`` (path=<name>, device=<alias>) as they are; '' without the web page."""
    from urllib.parse import urlencode
    url = web_sync.page_url()
    if not url or "?" in url or "#" in url:
        return url
    found = {**({"at": at} if at else {}), **{k: v for k, v in query.items() if v}}
    return web_sync.page_link(url, WORKSPACE_PATH.lstrip("/") + (f"?{urlencode(found)}" if found else ""))


def browser_url(topic) -> str:
    """The topic's 网页签 on the web page: ``page_url`` + /topics/<topic>?tab=browser; '' without the web page or a topic."""
    from urllib.parse import quote
    url = web_sync.page_url()
    if not url or not topic or "?" in url or "#" in url:
        return url if topic else ""
    return web_sync.page_link(url, TOPIC_PATH.format(quote(str(topic), safe="")).lstrip("/") + f"?tab={BROWSER_TAB}")


def conversation_url(topic, project="") -> str:
    """Where the web page shows ``topic``'s conversation: the page of ``project`` for the topic of that project's lead (the
    page sends a lead there too, web/client/src/cv/topicsList.ts topicPath), else ``page_url`` + /topics/<topic>; '' without
    the web page, a topic, or with a ``page_url`` that has a query or a fragment."""
    from urllib.parse import quote
    url = web_sync.page_url()
    if not url or not topic or "?" in url or "#" in url:
        return ""
    path = PROJECT_PATH.format(quote(str(project), safe="")) if project else TOPIC_PATH.format(quote(str(topic), safe=""))
    return web_sync.page_link(url, path.lstrip("/"))


def url_button(label, url):
    """A small borderless button that opens ``url`` (it carries no kind: a click never reaches the Bridge)."""
    return {"tag": "button", "text": plain(label), "type": "text", "size": "small",
            "behaviors": [{"type": "open_url", "default_url": url}]}
