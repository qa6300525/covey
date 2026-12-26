"""Links that open a topic from a card (docs/butler.md 话题链接). A T number on a card opens
the topic, at the card it speaks of.

Feishu's applinks open inside its clients: a message in a thread with ``client/thread/open`` (open_chat_id,
open_thread_id, thread_position: the message's thread_message_position), a place in a chat with ``client/chat/open``
(openChatId, position). A T number opens one card of its topic: a relay's, the card of the turn it relays (its
question card when it asks); any other, the topic's newest card. A threaded topic opens at that card in its thread;
a card that cannot be read opens the thread at its root message. Neither id is in topic.json
(topics were never told their thread_id): a message is read once through the messages API
(feishu/message_read.py fetch_message_detail, outside every lock, rules 1 and 2) and what it says is kept in
<state>/topic-links.json, under its topic (``messages``, the newest KEPT). A topic not found, or a read that fails,
gets no link: its T number stays plain text, as before.

``linkify`` turns the T numbers in a card's Markdown into links, outside code; only the butler's cards and the
relay's call it (app/butler_reply.py, app/butler_relay.py).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import quote

from covey.core.jobs import topic_job_records
from covey.core.locks import resource_lock
from covey.core.state import read_object, write_json
from covey.core.topics import retry_transient, topic_number_index

LINKS = "topic-links.json"
THREAD = "https://applink.feishu.cn/client/thread/open?open_chat_id={chat}&open_thread_id={thread}"
MESSAGE = "https://applink.feishu.cn/client/chat/open?openChatId={chat}&position={position}"
KEPT = 8  # Messages read for one topic that topic-links.json keeps (its newest cards and its root).
FETCHES = 12  # At most this many messages are read for one text; the rest of its T numbers stay plain.
BUDGET = 5.0  # Seconds one text may spend reading messages (in parallel).
# A T number on its own: not inside a word or a link, nor one continued by a dot or dash and a letter or digit
# ("T44·330", "T44.md", "T12-3": "T44·330 验收结束" is no link to T44); "T44 · 01:27" still is.
# A T number with a Chinese character right before or after it ("在T638里") links too: only an ASCII letter, digit or
# underscore beside it makes it part of another word.
_NUMBER = re.compile(r"(?<![A-Za-z0-9_\[/#])(\*\*)?T(\d{2,6})(\*\*)?(?![A-Za-z0-9_\]])(?!\**[·・.\-][0-9A-Za-z])")
_CODE = re.compile(r"```.*?```|`[^`\n]*`|\[[^\]\n]*\]\([^)\n]*\)", re.S)
_INDEX_LOCK = threading.Lock()
_INDEX_CACHE_MAX = 128
_ACTIVE_CACHE_MAX = 8192
_index_had_entries = False
_index_cache: OrderedDict = OrderedDict()
_active_cache: OrderedDict[tuple[str, str], tuple[float, bool]] = OrderedDict()
_ACTIVE_TTL = 600.0
_LINKS_LOCK = threading.Lock()
_LINKS_CACHE_MAX = 16
# str(topic-links.json) -> ((ino, mtime_ns, size), parsed_dict)
_LINKS_CACHE: OrderedDict[str, tuple[tuple[int, int, int], dict]] = OrderedDict()
_MISS_TTL = 300
_MISS_LIMIT = 2048
_misses: OrderedDict[tuple, float] = OrderedDict()
_miss_lock = threading.Lock()


def thread_link(chat_id, thread_id, position="") -> str:
    """The thread, opened at the message whose thread_message_position is ``position`` ('' for the thread itself;
    -1 is its root message)."""
    url = THREAD.format(chat=quote(str(chat_id), safe=""), thread=quote(str(thread_id), safe=""))
    return f"{url}&thread_position={quote(str(position), safe='')}" if str(position) else url


def message_link(chat_id, position) -> str:
    return MESSAGE.format(chat=quote(str(chat_id), safe=""), position=quote(str(position), safe=""))


def _path(state_dir) -> Path:
    return Path(state_dir) / LINKS


def _read_links_data(state_dir) -> dict:
    """Read ``topic-links.json`` backed by a multi-process safe ``(ino, mtime_ns, size)`` memory cache."""
    path = _path(state_dir)
    key = str(path)
    try:
        st = retry_transient(lambda: os.stat(path))
    except OSError:
        with _LINKS_LOCK:
            _LINKS_CACHE.pop(key, None)
        return {}
    stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
    with _LINKS_LOCK:
        cached = _LINKS_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            _LINKS_CACHE.move_to_end(key)
            return cached[1]

    def _read_raw() -> tuple[tuple[int, int, int], bytes]:
        with open(path, "rb") as handle:
            fst = os.fstat(handle.fileno())
            return (fst.st_ino, fst.st_mtime_ns, fst.st_size), handle.read()

    try:
        disk_stamp, raw = retry_transient(_read_raw, retry_enoent=True)
        parsed = json.loads(raw)
    except (OSError, ValueError):
        with _LINKS_LOCK:
            _LINKS_CACHE.pop(key, None)
        return {}
    if not isinstance(parsed, dict):
        with _LINKS_LOCK:
            _LINKS_CACHE.pop(key, None)
        return {}
    with _LINKS_LOCK:
        _LINKS_CACHE[key] = (disk_stamp, parsed)
        _LINKS_CACHE.move_to_end(key)
        while len(_LINKS_CACHE) > _LINKS_CACHE_MAX:
            _LINKS_CACHE.popitem(last=False)
    return parsed


def _save(state_dir, topic_id, message_id, where) -> None:
    """Keep what reading ``message_id`` of ``topic_id`` said: its topic's ``messages``, the newest KEPT."""
    path = _path(state_dir)
    key = str(path)
    with resource_lock("record", path.absolute()):
        data = read_object(path)
        entry = data.get(topic_id) if isinstance(data.get(topic_id), dict) else {}
        messages = entry.get("messages") if isinstance(entry.get("messages"), dict) else {}
        messages[message_id] = where
        newest = sorted(messages, key=lambda mid: float((messages[mid] or {}).get("at") or 0), reverse=True)[:KEPT]
        data[topic_id] = {**entry, "messages": {mid: messages[mid] for mid in newest}}
        write_json(path, data, ensure_ascii=False, indent=1)
        try:
            st = retry_transient(lambda: os.stat(path), retry_enoent=True)
            stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        with _LINKS_LOCK:
            if stamp is not None:
                _LINKS_CACHE[key] = (stamp, data)
                _LINKS_CACHE.move_to_end(key)
                while len(_LINKS_CACHE) > _LINKS_CACHE_MAX:
                    _LINKS_CACHE.popitem(last=False)
            else:
                _LINKS_CACHE.pop(key, None)


RECENT = 14 * 86400  # Only topics active this recently link: an old "T13" in a text is more often another bot's.


def _active(folder, now) -> bool:
    """Whether the topic in ``folder`` had a turn within RECENT (its history.jsonl, else topic.json, was written)."""
    for name in ("history.jsonl", "topic.json"):
        try:
            return now - (folder / name).stat().st_mtime <= RECENT
        except OSError:
            continue
    return False


def _is_active_cached(base: Path, tid: str, now: float) -> bool:
    """Cached ``_active`` check keyed per topic so adding one topic does not re-stat thousands of existing topics."""
    ckey = (str(base), tid)
    with _INDEX_LOCK:
        cached = _active_cache.get(ckey)
        if cached is not None and (now - cached[0]) < _ACTIVE_TTL:
            _active_cache.move_to_end(ckey)
            return cached[1]
    alive = _active(base / tid, now)
    with _INDEX_LOCK:
        _active_cache[ckey] = (now, alive)
        _active_cache.move_to_end(ckey)
        while len(_active_cache) > _ACTIVE_CACHE_MAX:
            _active_cache.popitem(last=False)
    return alive


def topic_numbers(state_dir, chat_id) -> dict:
    """{T number: topic id} of ``chat_id``'s topics active within RECENT (``_active``), backed by the shared
    incremental T-number index so adding a topic never re-reads all existing topic records."""
    global _index_had_entries
    base = Path(state_dir) / "topics"
    try:
        stamp = retry_transient(lambda: base.stat()).st_mtime
    except OSError:
        return {}
    key, now = (str(base), str(chat_id)), time.time()
    with _INDEX_LOCK:
        if _index_had_entries and not _index_cache:
            _active_cache.clear()
            _index_had_entries = False
        cached = _index_cache.get(key)
        if cached and cached[0] == stamp and now - cached[2] < 3600:
            _index_cache.move_to_end(key)
            return cached[1]
    index = topic_number_index(state_dir)
    numbers = {}
    target_chat = str(chat_id)
    for tid, (num, tchat, _proxy) in index.entries.items():
        if tchat == target_chat and _is_active_cached(base, tid, now):
            numbers[num] = tid
    with _INDEX_LOCK:
        _index_cache[key] = (stamp, numbers, now)
        _index_cache.move_to_end(key)
        _index_had_entries = True
        while len(_index_cache) > _INDEX_CACHE_MAX:
            _index_cache.popitem(last=False)
    return numbers


def _newest_card(state_dir, topic_id) -> str:
    records = [r for r in topic_job_records(Path(state_dir), topic_id) if r.get("card_message_id")]
    newest = max(records, key=lambda r: int(r.get("job_id") or 0), default=None)
    return str((newest or {}).get("card_message_id") or "")


def _read_message(message_id, profile, fetch) -> dict:
    from covey.feishu.message_read import message_item

    item = message_item(fetch(message_id, profile), message_id) or {}

    def field(name):  # A thread's first reply is at thread_message_position 0.
        value = item.get(name)
        return "" if value is None else str(value)
    return {"thread_id": field("thread_id"), "position": field("message_position"),
            "thread_position": field("thread_message_position")}


def _where(state_dir, topic_id, message_id, profile, fetch) -> dict:
    """{thread_id, position, thread_position} of ``message_id``, read once and kept (``_save``); {} when it cannot
    be read. An older entry (one message a topic, no thread_position) still answers for its message."""
    if not str(message_id).startswith("om_"):
        return {}
    entry = _read_links_data(state_dir).get(topic_id) or {}
    known = (entry.get("messages") or {}).get(message_id) if isinstance(entry.get("messages"), dict) else None
    if known is None and entry.get("message_id") == message_id:
        known = entry
    if known and (known.get("thread_id") or known.get("position")):
        return dict(known)
    key = (str(state_dir), profile, message_id)
    with _miss_lock:
        if _misses.get(key, 0) > time.monotonic():
            return {}
    try:
        where = _read_message(message_id, profile, fetch)
    except Exception as exc:  # Message lookups are optional for card delivery.
        logging.getLogger(__name__).warning("message position lookup failed: %s", type(exc).__name__)
        where = {}
    if not (where.get("thread_id") or where.get("position")):
        with _miss_lock:
            _misses[key] = time.monotonic() + _MISS_TTL
            _misses.move_to_end(key)
            if len(_misses) > _MISS_LIMIT:
                _misses.popitem(last=False)
        return {}
    try:
        _save(state_dir, topic_id, message_id, {**where, "at": time.time()})
    except OSError:
        pass
    return where


def place_of(state_dir, topic_id, message_id, profile=None, fetch=None) -> dict:
    """{thread_id, position, thread_position} of the message ``message_id`` of ``topic_id``, read once and kept
    (``_where``); {} when it cannot be read."""
    return _where(state_dir, topic_id, message_id, profile, fetch)


def topic_thread_link(state_dir, topic_id, *, at=(), profile=None, fetch=None) -> tuple[str, str]:
    """(the applink, how) that opens ``topic_id``'s thread, the thread of its root message (topic.json ``root_id``):
    at the first of ``at`` (messages of one turn: its card, its answer) that is in that thread ("thread_at"), else at
    the thread itself ("thread"); with no thread of the root to be read, the root's place in the chat ("chat");
    ("", "") when neither can be read."""
    try:
        topic = read_object(Path(state_dir) / "topics" / str(topic_id) / "topic.json")
        chat = str(topic.get("chat_id") or "")
        if not chat:
            return "", ""
        root_id = str(topic.get("root_id") or "")
        at_ids = [str(message or "") for message in at if str(message or "").startswith("om_")]
        if not root_id.startswith("om_") and not at_ids:
            return "", ""
        if fetch is None:
            from covey.feishu.message_read import fetch_message_detail as fetch
        root = _where(state_dir, topic_id, root_id, profile, fetch)
        thread = root.get("thread_id")
        for message in at_ids:
            where = _where(state_dir, topic_id, message, profile, fetch)
            if where.get("thread_id") and where.get("thread_position") and where["thread_id"] == (thread or where["thread_id"]):
                return thread_link(chat, where["thread_id"], where["thread_position"]), "thread_at"
        if thread:
            return thread_link(chat, thread), "thread"
        return (message_link(chat, root["position"]), "chat") if root.get("position") else ("", "")
    except (OSError, ValueError):  # no link; the caller says so
        return "", ""


def link_for(state_dir, topic_id, *, card="", profile=None, fetch=None) -> str:
    """The applink that opens ``topic_id`` at ``card`` (one of its cards: in its thread, or at the chat's top level),
    else at its newest card; '' when it cannot be told."""
    if fetch is None:
        from covey.feishu.message_read import fetch_message_detail as fetch
    topic = read_object(Path(state_dir) / "topics" / str(topic_id) / "topic.json")
    chat = str(topic.get("chat_id") or "")
    if not chat:
        return ""
    asked, card = bool(card), card or _newest_card(state_dir, topic_id)
    at = _where(state_dir, topic_id, card, profile, fetch)
    if at.get("thread_id") and at.get("thread_position"):
        return thread_link(chat, at["thread_id"], at["thread_position"])
    if asked and not at.get("thread_id") and at.get("position"):  # A card asked for at the chat's top level (the butler's question).
        return message_link(chat, at["position"])
    root = _where(state_dir, topic_id, str(topic.get("root_id") or ""), profile, fetch)
    if root.get("thread_id"):
        return thread_link(chat, root["thread_id"])
    return message_link(chat, root["position"]) if root.get("position") else ""


def _split_code_parts(text: str) -> list[tuple[bool, str]]:
    parts, last = [], 0
    for code in _CODE.finditer(text):
        parts.append((False, text[last:code.start()]))
        parts.append((True, code.group(0)))
        last = code.end()
    parts.append((False, text[last:]))
    return parts


def _resolve_candidate_numbers(state_dir, chat_id: str, nums: set[int]) -> dict[int, str]:
    """Resolve only the candidate T numbers mentioned in text to active topic ids without stat-scanning every topic."""
    if not nums:
        return {}
    base = Path(state_dir) / "topics"
    target_chat = str(chat_id or "")
    index = topic_number_index(state_dir)
    now = time.time()
    resolved: dict[int, str] = {}
    for num in nums:
        tid = index.by_chat_num.get((target_chat, num), "")
        if tid and _active(base / tid, now):
            resolved[num] = tid
    return resolved


def linkify_many(texts, state_dir, chat_id, *, profile=None, fetch=None, skip=(), cards=None) -> list[str]:
    """Batch version of ``linkify`` across multiple Markdown strings on the same card: resolves candidate T numbers
    and fetches missing message links once across all texts instead of repeating the fetch budget per field."""
    raw_texts = list(texts)
    if not raw_texts:
        return []
    try:
        parsed: list[list[tuple[bool, str]] | None] = []
        candidate_nums: set[int] = set()
        for text in raw_texts:
            if not text or "T" not in text:
                parsed.append(None)
                continue
            parts = _split_code_parts(text)
            parsed.append(parts)
            for is_code, part in parts:
                if not is_code:
                    for match in _NUMBER.finditer(part):
                        candidate_nums.add(int(match.group(2)))
        if not candidate_nums:
            return raw_texts
        numbers = _resolve_candidate_numbers(state_dir, chat_id, candidate_nums)
        if not numbers:
            return raw_texts
        wanted: list[str] = []
        for parts in parsed:
            if not parts:
                continue
            for is_code, part in parts:
                if is_code:
                    continue
                for match in _NUMBER.finditer(part):
                    topic = numbers.get(int(match.group(2)))
                    if topic and topic not in skip and topic not in wanted:
                        wanted.append(topic)
        wanted = wanted[:FETCHES]
        if not wanted:
            return raw_texts
        links = _links(state_dir, wanted, profile, fetch, cards or {})

        def replace(match):
            url = links.get(numbers.get(int(match.group(2))) or "")
            if not url:
                return match.group(0)
            label = f"T{match.group(2)}"
            if match.group(1) and match.group(3):
                return f"[**{label}**]({url})"
            return f"{match.group(1) or ''}[{label}]({url}){match.group(3) or ''}"

        return [
            raw if parts is None else "".join(part if is_code else _NUMBER.sub(replace, part) for is_code, part in parts)
            for raw, parts in zip(raw_texts, parsed)
        ]
    except Exception:  # noqa: BLE001 - a card without links rather than no card
        return raw_texts


def linkify(text, state_dir, chat_id, *, profile=None, fetch=None, skip=(), cards=None) -> str:
    """``text`` (card Markdown) with each T number of a topic in ``chat_id`` as a link to it, outside code and
    links already there; ``skip``: topic ids left plain (the card's own topic); ``cards``: {topic id: the card its
    T number opens} (a relay's own turn), any other opens at its topic's newest card (``link_for``). The messages of up to FETCHES topics
    are read at once, in parallel, for at most BUDGET seconds (a status list of eleven T numbers added six seconds
    one by one)."""
    if not text or "T" not in text:
        return text
    return linkify_many((text,), state_dir, chat_id, profile=profile, fetch=fetch, skip=skip, cards=cards)[0]


def links_for(state_dir, topics, *, cards=None, profile=None, fetch=None) -> dict:
    """{topic id: the link that opens it} for ``topics`` (``link_for``, at ``cards``' card of each when given), read in
    parallel within BUDGET; a topic not done in time, or one that cannot be told, is not in it."""
    wanted = [topic for topic in dict.fromkeys(str(t) for t in topics or ()) if topic][:FETCHES]
    try:
        return {topic: url for topic, url in _links(state_dir, wanted, profile, fetch, cards or {}).items() if url} \
            if wanted else {}
    except (OSError, ValueError):  # rows without links
        return {}


def _links(state_dir, topics, profile, fetch, cards) -> dict:
    """{topic id: link} for ``topics``, read in parallel within BUDGET; a topic not done in time has none."""
    from concurrent.futures import ThreadPoolExecutor, wait

    pool = ThreadPoolExecutor(max_workers=min(6, len(topics)), thread_name_prefix="topic-link")
    try:
        futures = {pool.submit(link_for, state_dir, topic, card=cards.get(topic) or "", profile=profile,
                               fetch=fetch): topic for topic in topics}
        done, _ = wait(futures, timeout=BUDGET)
        return {futures[future]: future.result() for future in done if not future.exception()}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
