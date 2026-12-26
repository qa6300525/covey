"""Durable, chat-scoped Feishu topic -> Harness session bindings, and the readers and writers of a
topic's topic.json."""
from __future__ import annotations

import collections
from collections.abc import Mapping
import dataclasses
import errno
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from types import MappingProxyType
from typing import Any

from covey.core import collab, devices, butler, lanes, projects, web_sync
from covey.core.history_storage import history_lines
from covey.core.jobs import topic_job_records
from covey.core.locks import LOCK, resource_lock
from covey.core.state import read_json, read_object, write_json, write_private_text
from covey.core.turn_words import request_line

# Held only to write: a new topic (its number from counter.json), the Harness of an old one pinned, a number given to a
# topic from before numbering. Never to read: topic.json and the aliases are replaced whole (core/state.py
# atomic_write_bytes), so a read sees one version. A read under it that hung on the network disk held up every click and
# message of the Bridge for 8 minutes (T680).
_LOCK = threading.RLock()
# (state dir, topic id) -> its T number: given once and never changed, so kept from its first read.
_numbers: dict[tuple[str, str], int] = {}


def _key(chat_id: str, identifier: str) -> str:
    return hashlib.sha256(f"{chat_id}\0{identifier}".encode()).hexdigest()


def _alias_path(base: Path, chat_id: str, identifier: str) -> Path:
    """The alias file of the message or thread ``identifier`` of ``chat_id`` under ``base``, <state>/topics."""
    return base / "aliases" / f"{_key(chat_id, identifier)}.json"


def _alias_lock(path: Path):
    """The lock of one alias file: each of its writers looks at it and writes it under this, and takes no other lock
    inside (the innermost lock, after LOCK and _LOCK). A write hung on the network disk holds up that alias alone."""
    return resource_lock("topic-alias", str(path))


def topic_key(chat_id: str, root_id: str) -> str:
    """The id of the topic a message ``root_id`` of ``chat_id`` opens (context_for_topic), before it exists."""
    return _key(chat_id, root_id)


def _next_topic_number(state_dir: Path) -> int:
    """Caller holds _LOCK. The counter is written first, so a crash leaves a gap, never a repeat."""
    counter = state_dir / "topics" / "counter.json"
    try:
        number = int(json.loads(counter.read_text())["next"])
    except (OSError, ValueError, KeyError, TypeError):
        number = 1
    write_private_text(counter, json.dumps({"next": number + 1}) + "\n")
    return number


def topic_file(state_dir: Path, topic_id: str) -> Path:
    """<state>/topics/<topic_id>/topic.json, the topic's binding."""
    return state_dir / "topics" / topic_id / "topic.json"


def topic_files(state_dir) -> list[Path]:
    """The topic.json path of each topic folder under <state>/topics, in name order, from one listing of topics/ (a folder
    with none yet gives a path that is not there: its readers take that as an empty record). Not a listing of aliases/,
    which holds a record for every message and card of every topic (26,395 on a live deployment, 2026-12-01), nor of each
    topic's folder: ``Path.glob("*/topic.json")`` lists every one of them on Python 3.12 (T1138)."""
    folder = Path(state_dir) / "topics"
    try:
        with os.scandir(folder) as entries:
            names = sorted(entry.name for entry in entries if entry.name != "aliases" and entry.is_dir())
    except OSError:
        return []
    return [folder / name / "topic.json" for name in names]


def load_topic(state_dir: Path, topic_id: str) -> dict:
    """The topic's topic.json; read_json's errors reach the caller."""
    return read_json(topic_file(state_dir, topic_id))


def read_topic(ctx) -> dict:
    return read_json(ctx.history_path.parent / "topic.json")


def proxy_topic(ctx) -> bool:
    """Whether ctx's topic is a 代答 topic (its topic.json names the contact it answers)."""
    try:
        return bool(read_topic(ctx).get("proxy"))
    except (OSError, ValueError, AttributeError):
        return False


# topic.json's ``retired``: "desk" for a front-desk topic (前台话题, the retired desk_topics layout) that
# core/migrate.py desk-retire froze. Nothing goes into it any more: a message quoting
# its cards goes to the butler (app/butler.py app_for), a click on them gets RETIRED_TEXT
# (app/task_controls.py retired_action), the butler's tools say so (app/butler_topics.py find_topic).
RETIRED_DESK = "desk"
RETIRED_TEXT = "这个前台话题已下线，不再接新消息；在私聊里直接跟管家说要做什么。"


def retired_topic(state_dir, topic_id) -> str:
    """``topic_id``'s topic.json ``retired`` (RETIRED_DESK), '' when it is none's or cannot be read."""
    if not topic_id or not isinstance(topic_id, str) or "/" in topic_id:
        return ""
    retired = read_object(topic_file(Path(state_dir), topic_id)).get("retired")
    return retired if isinstance(retired, str) else ""


def topic_traits(ctx) -> butler.Traits:
    """What ctx's topic does as the butler's or a topic's (core/butler.py Traits): a context has no chat,
    so its topic.json names it. TOPIC when that cannot be read."""
    try:
        data = read_topic(ctx)
    except (OSError, ValueError, AttributeError):
        return butler.TOPIC
    return butler.traits_of(data) if isinstance(data, dict) else butler.TOPIC


def topic_project(state_dir, topic_id):
    """The ``project`` field of ``topic_id``'s topic.json (core/projects.py ``TopicProject``: id, role, chat_id), None
    without one. Read by a stat, kept until the file changes; not gated by COVEY_PROJECTS."""
    return projects.topic_project(state_dir, topic_id)


def set_topic_project(state_dir, topic_id, project_id, role) -> bool:
    """Write ``project`` {id, role} (core/projects.py: ``lead`` or ``thread``) into ``topic_id``'s topic.json, leaving
    the rest of it as it is; whether it changed (False: the field was already that). Under the same locks as
    ``topic_number`` (workspace ``LOCK``, then ``_LOCK``): the caller holds no network call and, if it holds a topic's lock
    (core/locks.py topic_lock), takes these after it, as every topic.json rewrite does. A missing topic.json raises."""
    field = projects.project_field(project_id, role)
    path = topic_file(Path(state_dir), topic_id)
    with LOCK, _LOCK:
        data = read_json(path)
        if data.get("project") == field:
            return False
        data["project"] = field
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return True


def clear_topic_project(state_dir, topic_id) -> bool:
    """Take ``project`` out of ``topic_id``'s topic.json (a project turned back into a plain job: 不要专项); whether
    there was one. A missing topic.json raises."""
    path = topic_file(Path(state_dir), topic_id)
    with LOCK, _LOCK:
        data = read_json(path)
        if "project" not in data:
            return False
        del data["project"]
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return True


def topic_lane(state_dir, topic_id) -> str:
    """The persisted ``lane`` field (``'main'`` / ``'side'``) in ``topic_id``'s topic.json, or ``''`` when unset."""
    data = load_topic(state_dir, topic_id)
    return lanes.normalize(data.get("lane")) if isinstance(data, dict) else ""


def set_topic_lane(state_dir, topic_id, lane) -> bool:
    """Persist ``lane`` (``'main'`` / ``'side'``) into ``topic_id``'s topic.json; returns whether it changed.
    Returns False when topic.json does not exist."""
    wanted = lanes.normalize(lane)
    if not wanted:
        raise ValueError(f"invalid topic lane {lane!r}: expected 'main' or 'side'")
    path = topic_file(Path(state_dir), topic_id)
    if not path.exists():
        return False
    with LOCK, _LOCK:
        data = read_json(path)
        if lanes.normalize(data.get("lane")) == wanted:
            return False
        data["lane"] = wanted
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return True


def workspace_locked(ctx) -> bool:
    """The topic's workspace is settled: chosen, or the topic ran before workspace choice existed."""
    data = read_topic(ctx)
    if data.get("workspace_locked") or ctx.session_path.exists():
        return True
    # Preserve every topic that already executed before this feature. The topic's records only:
    # copying all of them took 0.1-0.2 s, several times per message.
    return any(r.get("status") not in {"waiting_workspace", "cancelled"}
               for r in topic_job_records(ctx.state_dir, ctx.topic_id))


def bind_topic(ctx, name: str, directory: Path, *, stored: str = "") -> None:
    """Fix the topic's workspace. ``stored``: the value to write for a device (``gpu1:/home/me/proj``, core/devices.py
    ``Binding.value``), with ``directory`` its stand-in; '' for a directory here."""
    with LOCK:
        path = ctx.history_path.parent / "topic.json"
        data = read_json(path)
        # Legacy topics with a session are already bound.
        if (data.get("workspace_locked") or ctx.session_path.exists()) and (
            data["workdir"] != stored if stored else Path(data["workdir"]).resolve() != directory.resolve()
        ):
            raise ValueError("本话题已绑定工作区，请在其他工作区新开话题")
        data.update(workspace_name=name, workdir=stored or str(directory), workspace_locked=True)
        write_json(path, data, ensure_ascii=False, indent=2)


def topic_number(state_dir: Path, topic_id: str) -> int:
    """A short number shown on a topic's cards (T12), so the topic can be named and found.
    Topics created before numbering get theirs when first shown. 0 if there is no topic.

    Read without a lock and kept from then on (a number never changes): every card, the 专项卡 each second for each of
    its topics and the board ask for it. Only a topic without a number yet takes the locks topic.json's writers hold
    (``_give_number``). Under them, a read hung on the network disk once held up every route of the Bridge (T680)."""
    if not topic_id:
        return 0
    key = (str(Path(state_dir)), topic_id)
    number = _numbers.get(key)
    if number is not None:
        return number
    path = topic_file(state_dir, topic_id)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return 0
    if not butler.traits(topic_id, data.get("chat_id")).numbered:
        return 0  # The butler (app/butler.py) is no numbered topic.
    number = data.get("topic_number")
    if type(number) is not int:
        number = _give_number(state_dir, path)
        if not number:
            return 0
    _numbers[key] = number
    return number


def _give_number(state_dir: Path, path: Path) -> int:
    """The number of a topic from before numbering, given once: topic.json read again under the locks of its writers
    (the order of launch submission: workspace LOCK, then _LOCK), so two callers cannot give it two. 0 when unreadable."""
    wrote = False
    with LOCK, _LOCK:
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return 0
        if type(data.get("topic_number")) is not int:
            data["topic_number"] = _next_topic_number(state_dir)
            write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            wrote = True
        number = data["topic_number"]
    if wrote:
        clear_topic_number_index(state_dir)
    return number


def topic_label(state_dir: Path, topic_id: str) -> str:
    number = topic_number(state_dir, topic_id)
    return f"T{number}" if number else ""


_TRANSIENT_PAUSES = (0.01, 0.03)  # Short bounded pauses for NFS/ByteFuse atomic-rename transient errors.
_ESTALE = getattr(errno, "ESTALE", 116)


def retry_transient(read_fn, retry_enoent: bool = False, pauses: tuple[float, ...] = _TRANSIENT_PAUSES):
    """Run ``read_fn()`` with short bounded retries on transient ESTALE (and ENOENT when opted in)."""
    for pause in pauses:
        try:
            return read_fn()
        except OSError as exc:
            if exc.errno == _ESTALE or (retry_enoent and exc.errno == errno.ENOENT):
                time.sleep(pause)
                continue
            raise
    return read_fn()


@dataclasses.dataclass(frozen=True)
class TopicNumberIndex:
    """Incremental directory-mtime-validated index of numbered topics under ``<state>/topics``."""

    by_chat_num: Mapping[tuple[str, int], str]
    by_num: Mapping[int, tuple[str, str]]
    entries: Mapping[str, tuple[int, str, bool]]


_EMPTY_TOPIC_INDEX = TopicNumberIndex(
    by_chat_num=MappingProxyType({}),
    by_num=MappingProxyType({}),
    entries=MappingProxyType({}),
)

_TOPIC_INDEX_LOCK = threading.Lock()
_TOPIC_INDEX_TTL = 60.0
_TOPIC_INDEX_SETTLE = 2.0
_TOPIC_INDEX_MAX_STATES = 16
_TOPIC_INDEX_GEN = 0
# str(topics_dir) -> (stamp, settled, checked_at, known_folders, index)
# known_folders: topic_id -> (topic_number, chat_id, proxy, has_json)
_TOPIC_INDEX_CACHE: collections.OrderedDict[str, tuple] = collections.OrderedDict()


def clear_topic_number_index(state_dir: Path | str | None = None) -> None:
    """Clear the cached T-number index for ``state_dir``, or all state dirs when omitted."""
    global _TOPIC_INDEX_GEN
    with _TOPIC_INDEX_LOCK:
        _TOPIC_INDEX_GEN += 1
        if state_dir is None:
            _TOPIC_INDEX_CACHE.clear()
        else:
            _TOPIC_INDEX_CACHE.pop(str(Path(state_dir) / "topics"), None)


def topic_number_index(state_dir: Path | str) -> TopicNumberIndex:
    """Incremental directory-mtime-validated index of ``<state>/topics/*/topic.json`` -> T number, supporting O(1)
    positive lookups and O(1) negative misses without repeated full directory scans on network storage."""
    global _TOPIC_INDEX_GEN
    base = Path(state_dir) / "topics"
    try:
        st = retry_transient(lambda: os.stat(base))
    except OSError:
        return _EMPTY_TOPIC_INDEX
    key = str(base)
    stamp = (st.st_ino, st.st_mtime_ns)
    now_mono = time.monotonic()
    with _TOPIC_INDEX_LOCK:
        start_gen = _TOPIC_INDEX_GEN
        cached = _TOPIC_INDEX_CACHE.get(key)
        if cached is not None:
            _TOPIC_INDEX_CACHE.move_to_end(key)
            if cached[0] == stamp and cached[1] and (now_mono - cached[2]) < _TOPIC_INDEX_TTL:
                return cached[4]
            known = dict(cached[3])
        else:
            known = {}

    # Compute settled before scanning so a long NFS scan never treats a freshly-written directory as already settled.
    settled = (time.time() - st.st_mtime) >= _TOPIC_INDEX_SETTLE

    def _scan_dirs() -> list[str]:
        found: list[str] = []
        with os.scandir(base) as entries:
            for entry in entries:
                name = entry.name
                if name == "aliases" or name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        found.append(name)
                except OSError:
                    continue
        found.sort()
        return found

    try:
        names = retry_transient(_scan_dirs)
    except OSError:
        return _EMPTY_TOPIC_INDEX

    updated: dict[str, tuple[int, str, bool, bool]] = {}
    for name in names:
        prev = known.get(name)
        if prev is not None and (prev[0] > 0 or (prev[3] and settled)):
            updated[name] = prev
            continue
        data = read_object(base / name / "topic.json")
        num = data.get("topic_number")
        if type(num) is int and num > 0:
            updated[name] = (num, str(data.get("chat_id") or ""), bool(data.get("proxy")), True)
        else:
            updated[name] = (0, "", False, bool(data))

    by_chat_num: dict[tuple[str, int], str] = {}
    by_num: dict[int, tuple[str, str]] = {}
    index_entries: dict[str, tuple[int, str, bool]] = {}
    for name, (num, tchat, proxy, _has_json) in updated.items():
        if num > 0:
            by_chat_num[(tchat, num)] = name
            by_num.setdefault(num, (name, tchat))
            index_entries[name] = (num, tchat, proxy)
    index = TopicNumberIndex(
        by_chat_num=MappingProxyType(by_chat_num),
        by_num=MappingProxyType(by_num),
        entries=MappingProxyType(index_entries),
    )

    with _TOPIC_INDEX_LOCK:
        if _TOPIC_INDEX_GEN == start_gen:
            _TOPIC_INDEX_GEN += 1
            _TOPIC_INDEX_CACHE[key] = (stamp, settled, time.monotonic(), updated, index)
            _TOPIC_INDEX_CACHE.move_to_end(key)
            while len(_TOPIC_INDEX_CACHE) > _TOPIC_INDEX_MAX_STATES:
                _TOPIC_INDEX_CACHE.popitem(last=False)
        else:
            fresher = _TOPIC_INDEX_CACHE.get(key)
            if fresher is not None:
                _TOPIC_INDEX_CACHE.move_to_end(key)
                return fresher[4]
    return index


def find_topic_by_number(state_dir: Path | str, label_or_num: str | int, chat_id: str = "") -> dict | None:
    """Locate a topic's metadata dict by short label (``T12``) or positive integer number."""
    raw = str(label_or_num or "").strip().upper()
    if raw.startswith("T"):
        raw = raw[1:]
    if not raw.isdigit():
        return None
    wanted = int(raw)
    if wanted <= 0:
        return None
    target_chat = str(chat_id or "")
    for attempt in range(2):
        index = topic_number_index(state_dir)
        if target_chat:
            tid = index.by_chat_num.get((target_chat, wanted), "")
        else:
            found = index.by_num.get(wanted)
            tid = found[0] if found else ""
        if not tid:
            return None
        data = read_object(topic_file(Path(state_dir), tid))
        if data.get("topic_number") == wanted and (not target_chat or str(data.get("chat_id") or "") == target_chat):
            return {**data, "topic_id": tid}
        if attempt == 0:
            clear_topic_number_index(state_dir)
    return None


_titles: dict[tuple[str, str], tuple[tuple[int, int], str]] = {}  # (state dir, topic id) -> (topic.json's mtime and size, its title).
# A half-width colon or comma next to a Chinese character (验收:睡 70 秒) reads as the full-width one.
_HALF_WIDTH = re.compile(r"(?<=[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef])\s*([:,])\s*"
                         r"|\s*([:,])\s*(?=[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef])")
_FULL_WIDTH = {":": "：", ",": "，"}


def shown_title(text: Any) -> str:
    """A title as every card shows it: its whitespace one space, a half-width colon or comma beside a Chinese
    character full-width."""
    text = " ".join(str(text or "").split())
    return _HALF_WIDTH.sub(lambda match: _FULL_WIDTH[match.group(1) or match.group(2)], text)


def topic_title(state_dir: Path, topic_id: str) -> str:
    """The topic's title, the one every card, the board and the butler name it by (C9): the first
    line of the title the butler gave it (topic.json ``origin.title``, app/butler_topics.py), else the first line
    that says something of its first user message (core/turn_words.py request_line: not a heading the Bridge put
    before the words), as ``shown_title`` writes it; "" without either. The caller cuts it to its own length. Kept
    until topic.json changes."""
    if not topic_id:
        return ""
    path = topic_file(state_dir, topic_id)
    try:
        stat = path.stat()
    except OSError:
        return ""
    key, stamp = (str(state_dir), topic_id), (stat.st_mtime_ns, stat.st_size)
    kept = _titles.get(key)
    if kept is not None and kept[0] == stamp:
        return kept[1]
    try:
        origin = json.loads(path.read_text()).get("origin")
    except (OSError, ValueError, AttributeError):
        return ""
    title = origin.get("title") if isinstance(origin, dict) else None
    title = title.strip().split("\n")[0] if isinstance(title, str) else ""
    title = shown_title(title or request_line(_first_user_message(path.parent / "history.jsonl")))
    if title:
        _titles[key] = (stamp, title)  # A topic without one yet is read again: its first message may come.
    return title


def _first_user_message(path: Path) -> str:
    """The text of the first user message the topic's history keeps (among its first 20 rows), '' without one."""
    from contextlib import closing
    try:
        with closing(history_lines(path)) as lines:
            for count, line in enumerate(lines):
                if count >= 20:
                    break
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("role") == "user":
                    return str(row.get("display_content") or row.get("content") or "")
    except OSError:
        return ""
    return ""


@dataclasses.dataclass(frozen=True)
class _Place:
    """Where an event goes (``_place``): its topic's id, topic.json and its contents."""
    topic_id: str
    path: Path
    data: dict
    existing: bool  # topic.json was there when looked at.
    pending: bool  # Something must still be written: the topic made, its Harness pinned or an alias (only when not writing).


def _place(ctx, event, base: Path, legacy_harness_id, *, write: bool, make: bool = True) -> _Place:
    """The topic ``event`` goes to (``context_for_topic``), found by its aliases. ``write`` False: nothing is written, and
    ``pending`` says whether something would be. ``write`` True (the caller holds _LOCK): the topic is made (only when
    ``make``: ``ctx`` is the one a new topic starts from; else it stays pending), its Harness pinned and the aliases written
    as needed."""
    chat_id = str(event.get("chat_id") or "")
    message_id = str(event.get("message_id") or event.get("id") or "")
    root_id = str(event.get("root_id") or "")
    thread_id = str(event.get("thread_id") or "")
    # Root/message aliases also work when a later event omits thread_id.
    # Parent aliases cover replies to a message already seen in the topic.
    parent_id = str(event.get("parent_id") or "")
    identifiers = list(dict.fromkeys(value for value in (root_id, thread_id, message_id) if value))
    topic_id = _key(chat_id, root_id or parent_id or message_id)
    # In a thread, with the butler on, only the quoted message's routes_to counts (the butler's
    #  card is in the owner's message's thread, so quoting it there is the topic it handed on to; the
    # thread is not that topic's). The mode 纯话题 keeps a thread its root's.
    quoted = _routes_to(base, chat_id, parent_id) if not thread_id or butler.enabled() else ""
    if quoted:
        # A reply quoting a message routed to a topic (``route_message``): its chain's root is the owner's
        # message, the butler's, so the quoted message decides, and only this message becomes the topic's
        # alias.
        topic_id, identifiers = quoted, [message_id]
    for identifier in [] if quoted else [*identifiers, parent_id]:
        if not identifier:
            continue
        alias = _alias_path(base, chat_id, identifier)
        if alias.exists():
            topic_id = json.loads(alias.read_text())["topic_id"]
            break
    if not thread_id and butler.is_butler_topic(topic_id, chat_id) and not butler.enabled():
        # The mode 纯话题 (docs/butler.md 私聊模式): a top-level reply quoting one of the butler's
        # messages is a new message like any other, its own topic; the butler's messages stay its own.
        root_id = parent_id = ""
        topic_id, identifiers = _key(chat_id, message_id), [message_id]
    path = base / topic_id / "topic.json"
    existing = path.exists()
    if existing:
        data = json.loads(path.read_text())
    elif not write or not make:
        return _Place(topic_id, path, {}, False, True)
    else:
        data = {
            "topic_id": topic_id, "chat_id": chat_id,
            "root_id": root_id or parent_id or message_id, "thread_id": thread_id,
            "workspace_name": ctx.workspace_name, "workdir": devices.stored_value(ctx),
            "topic_number": _next_topic_number(ctx.state_dir),
        }
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    if ctx.options.get("harness_id") and not data.get("harness_id"):
        if not write:
            return _Place(topic_id, path, data, existing, True)
        # Unified routing pins old unbound topics to Codex even when this bot's new default changed.
        name = legacy_harness_id if existing and legacy_harness_id else ctx.options["harness_id"]
        data.update(harness_id=name, binding_revision=1)
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    for identifier in identifiers:
        alias = _alias_path(base, chat_id, identifier)
        if alias.exists() and json.loads(alias.read_text()).get("topic_id") == topic_id:
            continue
        if not write:
            return _Place(topic_id, path, data, existing, True)
        with _alias_lock(alias):
            if not alias.exists() or json.loads(alias.read_text()).get("topic_id") != topic_id:
                write_private_text(alias, json.dumps({"topic_id": topic_id}) + "\n")
    return _Place(topic_id, path, data, existing, False)


# Synthetic message ids generated for automatic retries, web recovery actions and policy fallback retries.
# None of them exist on Feishu, so top-level replies must never quote them.
SYNTHETIC_MESSAGE_PREFIXES = ("auto-retry-", "recover-", "policy-retry-")


def synthetic_message(message_id: Any) -> bool:
    return isinstance(message_id, str) and message_id.startswith(SYNTHETIC_MESSAGE_PREFIXES)


def context_for_topic(ctx: Any, event: dict[str, Any], sessions_dir: Any, *, legacy_harness_id: str | None = None,
                      default=None) -> Any:
    """``ctx`` in the topic of ``event``: found by its aliases, made when it is new. ``default()``, when given, is the
    context a new topic starts from (core/workspaces.py topic_context: the default workspace), asked for only when the
    topic is still to be made. Looked up without a lock first: a message or a click in a topic that is there, its aliases
    written, takes none, so a read hung on the network disk holds up its own thread alone. What must be written is
    written under _LOCK, everything looked up again there (T680)."""
    chat_id = str(event.get("chat_id") or "")
    message_id = str(event.get("message_id") or event.get("id") or "")
    if not chat_id or not message_id:
        return ctx
    base = ctx.state_dir / "topics"
    place = _place(ctx, event, base, legacy_harness_id, write=False)
    defaulted = default is None
    while place.pending:
        if not place.existing and not defaulted:
            # Before _LOCK: it may take LOCK (core/workspaces.py load_config), which comes first.
            ctx, defaulted = default(), True
        with _LOCK:
            place = _place(ctx, event, base, legacy_harness_id, write=True, make=defaulted)
    return _entered(ctx, place.topic_id, place.path, place.data, message_id, sessions_dir)


def rootless_context(ctx: Any, data: dict, sessions_dir: Any) -> Any:
    """``ctx`` in the topic whose topic.json is ``data`` when it has no root message to address it by: a project's lead
    (core/projects.py), the butler's (app/butler.py). No event finds such a topic by a message of it here: one with no
    message id gets the default workspace's context, of no topic (core/workspaces.py topic_context), whose history sits
    at the state directory's top and whose topic.json is not there (T1170: an answer's continuation of a lead's task,
    queued for its task runner, was refused with "模型配置无法确认。[Errno 2] … <state>/topic.json"). Its answer is a new
    message at the chat's top level. Nothing is read or written: ``data`` is the topic.json the caller read. ValueError
    for one that names no topic."""
    topic_id = str(data.get("topic_id") or "")
    if Path(topic_id).name != topic_id or topic_id in {"", ".."}:
        raise ValueError("话题记录没有写明是哪个话题，任务未提交")
    return _entered(ctx, topic_id, topic_file(ctx.state_dir, topic_id), data, "", sessions_dir)


def _entered(ctx: Any, topic_id: str, path: Path, data: dict, message_id: str, sessions_dir: Any) -> Any:
    """``ctx`` in topic ``topic_id`` (its topic.json at ``path``, its contents ``data``), as the event of ``message_id``
    ('' for none) reaches it."""
    # A device value (``gpu1:/home/me/proj``) becomes the stand-in and the device's directory; one for a device that
    # devices.json no longer lists still does (refused by name when a turn starts, app/runs.py).
    binding = devices.bind_workdir(ctx, data["workdir"], strict=False)
    workdir = binding.workdir
    # The butler's topic has no root: each message is answered quoting it, at the chat's top level.
    top_level = butler.traits(topic_id, data.get("chat_id")).top_level
    reply_to = message_id if top_level else str(data.get("root_id") or "")
    if (projects.own_message(reply_to) or web_sync.is_web_message(reply_to)
            or collab.own_message(reply_to) or synthetic_message(reply_to)):
        # A project's lead woken or handed the butler's words, words typed on the web page, a turn of 协作: Feishu has no
        # such message, so the answer is a new top-level message.
        reply_to = ""
    return dataclasses.replace(
        ctx, topic_id=topic_id, reply_to_message_id=reply_to,
        workspace_name=data["workspace_name"], workdir=workdir,
        **({"device": binding.device, "remote_workdir": binding.remote_workdir}
           if binding.device or getattr(ctx, "device", "") else {}),
        history_path=path.parent / "history.jsonl",
        session_path=path.parent / ctx.session_path.name,
        sessions_dir=sessions_dir(workdir),
        options={**ctx.options, **({"harness_id": data["harness_id"],
                                   "binding_revision": data.get("binding_revision", 1)}
                                  if data.get("harness_id") else {})},
    )


def _routes_to(base: Path, chat_id: str, parent_id: str) -> str:
    """The topic ``parent_id``'s alias routes a quote of it to (``route_message``), or ''."""
    if not parent_id:
        return ""
    try:
        return str(json.loads(_alias_path(base, chat_id, parent_id).read_text()).get("routes_to") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def remember_topic_message(state_dir: Path, topic_id: str, chat_id: str, message_id: str) -> None:
    """Persist outgoing card aliases so callbacks need no network lookup. Written once, under the alias's own lock (one
    already there is left as it is), never _LOCK: each card sent and each message of the butler's writes one (T680)."""
    if not topic_id or not chat_id or not message_id:
        return
    path = _alias_path(state_dir / "topics", chat_id, message_id)
    if path.exists():
        return
    with _alias_lock(path):
        if not path.exists():
            write_private_text(path, json.dumps({"topic_id": topic_id}) + "\n")


def move_topic_message(state_dir: Path, topic_id: str, chat_id: str, message_id: str) -> None:
    """Make the card message ``message_id`` belong to ``topic_id``, whichever topic it belonged to: the owner's
    message a 话题区 takes as its root (``claim_area_root``); clicks on it and replies quoting it go to that topic from then on. Every other
    alias is written once (``remember_topic_message``)."""
    if not topic_id or not chat_id or not message_id:
        return
    path = _alias_path(state_dir / "topics", chat_id, message_id)
    with _alias_lock(path):
        write_private_text(path, json.dumps({"topic_id": topic_id}) + "\n")


def route_message(state_dir: Path, chat_id: str, message_id: str, topic_id: str, *, holder: str = "") -> None:
    """A top-level reply quoting the message ``message_id`` goes to ``topic_id`` (``context_for_topic``,
    app/butler.py app_for), while the message stays whose it was: a reply the Bridge sends to it stays where that
    topic's replies go (feishu/message_request.py reply_in_thread). For the butler's card that handed work to one
    话题区 alone, and a relay quoting it (app/butler_relay.py: 引用直达)."""
    if not topic_id or not chat_id or not message_id:
        return
    path = _alias_path(state_dir / "topics", chat_id, message_id)
    with _alias_lock(path):
        try:
            alias = json.loads(path.read_text())
        except (OSError, ValueError):
            alias = {}
        # A message no topic knew yet is ``holder``'s (the butler's card), else the topic's.
        alias = alias if isinstance(alias, dict) and alias.get("topic_id") else {"topic_id": holder or topic_id}
        if alias.get("routes_to") != topic_id:
            write_private_text(path, json.dumps({**alias, "routes_to": topic_id}) + "\n")


def routed_topic(state_dir: Path, chat_id: str, message_id: str) -> str:
    """The topic a quote of ``message_id`` goes to by ``route_message``, or ''."""
    if not chat_id or not message_id:
        return ""
    return _routes_to(state_dir / "topics", chat_id, message_id)


def message_topic(state_dir: Path, chat_id: str, message_id: str) -> str:
    """The topic a message (or a card the bridge sent) belongs to, or ''."""
    if not chat_id or not message_id:
        return ""
    try:
        return str(json.loads(_alias_path(state_dir / "topics", chat_id, message_id).read_text())
                   .get("topic_id") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def has_topic_message(state_dir: Path, chat_id: str, message_id: str) -> bool:
    return _alias_path(state_dir / "topics", chat_id, message_id).exists()


def label_title(state_dir, topic_id, unknown=""):
    """(T number, title) of ``topic_id`` as topic.json has them now, read only: "" for a topic without a number
    yet (``topic_number`` gives one), ``unknown`` for no title (``topic_title``)."""
    if not topic_id:
        return "", unknown
    if projects.enabled():  # A project's lead is the board's cell of the project (core/projects.py cells): its name.
        record = projects.lead_record(state_dir, topic_id)
        if record:
            return "专项", " ".join(str(record.get("name") or "").split()) or unknown
    number = _numbers.get((str(Path(state_dir)), topic_id))  # Kept by topic_number: a number never changes.
    if number is None:
        number = read_object(topic_file(Path(state_dir), topic_id)).get("topic_number")
    return (f"T{number}" if type(number) is int else ""), topic_title(Path(state_dir), topic_id) or unknown


def claim_area_root(state_dir, chat_id: str, message_id: str) -> str:
    """The owner's message ``message_id`` made the root of a 话题区 (app/butler_topics.py topic_start, app/forks.py
    a fork the butler opens): the butler's message until now, from now on the topic's whose key it makes
    (its first context makes the topic, replies to it go in its thread). That topic's id."""
    topic_id = topic_key(chat_id, message_id)
    move_topic_message(Path(state_dir), topic_id, chat_id, message_id)
    return topic_id
