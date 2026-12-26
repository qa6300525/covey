"""网页工作台同步的数据 (docs/web.md, COVEY_WEB=1): the config, the four kinds of items pushed to the web page, and the
ledger of the operations fetched from it. Pure functions and one small file; no request is made here (app/web_sync.py asks, app/web_ops.py
does what the page asked for).

- ``COVEY_WEB_CONFIG`` names a JSON {base_url, key_file, push_seconds, poll_seconds, page_url}: the key is read from ``key_file`` alone and
  never stored in the config object's repr, a log line or a record. ``page_url`` (optional): the address the owner opens the page at,
  for the cards' 打开网页 (``page_url``); without it the cards are as they were.
- Items: ``project``, ``topic``, ``turn``, ``question``, ``collab`` (COVEY_COLLAB=1 only: one collaboration, app/web_collect.py) (the contract's fields, in Chinese words for states) and one ``settings`` (the 设置
  card's tabs, app/web_settings.py); ``rev`` is the hash of an item's data, so only what changed is pushed. A batch is at most ``BATCH_ITEMS`` items or ``BATCH_BYTES`` bytes.
- The ledger (``<state>/web/inbox.json``): an operation's op_id and seq are written before it is done, so a restart does not do it
  twice; an operation found "received" without a result is not done again (rule 6 of AGENTS.md: a write is not replayed).
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
import threading
from pathlib import Path
from urllib.parse import quote, urlsplit

from covey.core import env as cenv, fast_json
from covey.core.state import read_object, write_json

ENV = "COVEY_WEB"  # ``1``: on; anything else, unset too: off.
# The data contract this Covey speaks (docs/web.md 数据约定 v63; optional backward-compatible fields on v63 include
# per-item ``must_owner`` on questions and ordered ``waiting_keys`` / ``waiting_keys_truncated`` on ``asks``): pushed
# as ``contract`` in the ``settings`` item (app/web_settings.py); a page's /sync answer may carry its own
# (``contract_of``), which app/web_sync.py logs when first heard and when it moves.
CONTRACT_VERSION = 63
WAITING_KEYS_MAX = 500  # Max ordered waiting topic keys emitted in ``settings/asks`` (``waiting_keys_truncated`` when exceeded).
CONFIG_ENV = "COVEY_WEB_CONFIG"  # The JSON file of the config.
FOLDER = "web"
LEDGER = "inbox.json"
PUSH_SECONDS, POLL_SECONDS, FULL_SECONDS = 1.0, 0.5, 60.0
BATCH_ITEMS, BATCH_BYTES = 500, 1_000_000  # Bytes as sent (UTF-8): the page's body parser refuses a request over 1 MiB.
BODY_BYTES = 64 * 1024
CUT_NOTE = "\n\n（内容太长，已截断）"
LEDGER_KEPT = 2000
KINDS = ("say", "answer", "stop", "reopen", "seen", "forget", "tidy", "settings", "dismiss", "tidy_decide", "launch", "switch",
         "memory_fix", "recover", "login", "project_finish", "project_stop", "memory_undo", "revisit_cancel", "revisit_now",
         "file_preview", "file_open", "semantic_search", "edit_resend", "end", "council", "council_say", "council_decide", "council_stop",
         "queue_edit", "queue_remove", "queue_steer", "quota_refresh", "quota_config", "project_join", "project_move", "project_pin", "project_lane", "project_expire", "topic_pin", "topic_archive", "steward_append", "stuck_look", "stop_and_retry", "stop_and_switch", "terminal_ticket")
TYPES = ("project", "topic", "turn", "question", "settings", "collab")
SETTINGS_KEY = "settings"  # The one ``settings`` item's key (app/web_settings.py).
USAGE_KEY = "usage"  # The ``settings`` item of 本周用量 as the bot menu's card counts it (app/web_settings.py usage).
QUOTA_KEY = "resource_quota"
TIDY_KEY = "tidy"  # The ``settings`` item of 整理专项's suggestions (app/project_tidy.py web_view, data contract v16).
ASKS_KEY = "asks"  # The ``settings`` item of 要你处理 as every card counts it (core/board_read.py Asks.counts, data contract v34).
PREFIX = "web-"  # The message id of the owner's words from the page: ``web-<op_id>``. Feishu has no such message.


def is_web_message(message_id) -> bool:
    """Whether ``message_id`` is the id of words that came from the page (``PREFIX``): nothing is quoted, replied to or reacted on."""
    return isinstance(message_id, str) and message_id.startswith(PREFIX)


def enabled(environ=None) -> bool:
    """Whether COVEY_WEB=1 (read on every call)."""
    return str(cenv.get(ENV, "", environ)).strip() == "1"


def is_peer_url(url) -> bool:
    """Whether ``url`` is a peer node's sync URL (``.../openapi/node/<name>``), not the primary node's."""
    text = str(url or "").strip().lower()
    return "/openapi/node/" in text or text.endswith("/openapi/node")


def primary_configured(environ=None) -> bool:
    """Whether COVEY_WEB=1 and COVEY_WEB_CONFIG loads a valid primary-node web.json (readable non-empty key_file,
    not a peer node's URL). Aligns with ``load_config`` and never raises."""
    if not enabled(environ):
        return False
    path = str(cenv.get(CONFIG_ENV, "", environ) or "").strip()
    if not path:
        return False
    try:
        cfg = load_config(path)
    except (OSError, ValueError, TypeError):
        return False
    return not is_peer_url(cfg.base_url)


@dataclasses.dataclass(frozen=True)
class Config:
    """What the config file says. ``key`` is the key file's text (not shown by repr)."""
    base_url: str
    key: str = dataclasses.field(repr=False)
    push_seconds: float = PUSH_SECONDS
    poll_seconds: float = POLL_SECONDS


def page_url_ok(url) -> bool:
    """Whether ``url`` may be the config's ``page_url``: http:// or https://, no whitespace."""
    url = str(url or "")
    return url.startswith(("https://", "http://")) and not any(ch.isspace() for ch in url)


def page_url(path=None) -> str:
    """The address the owner opens the web page at (the config's ``page_url``, https:// or http://), with COVEY_WEB=1; '' when
    the switch is off, the config does not say it or cannot be read (the cards then have no 打开网页). Reads no key; never raises."""
    if not enabled():
        return ""
    path = str(path or cenv.get(CONFIG_ENV, "") or "").strip()
    try:
        url = str(read_object(Path(path)).get("page_url") or "").strip() if path else ""
    except (OSError, ValueError, TypeError):
        return ""
    return url if page_url_ok(url) else ""


def page_link(base: str, route: str = "") -> str:
    """The installed app's ./ scope includes the slash even for its home page."""
    if not route and ("?" in base or "#" in base):
        return base  # An explicit target in a saved view, not a directory.
    return f"{base.rstrip('/')}/{route}"


def project_url(project_id, path=None) -> str:
    """The web page's deep link for ``project_id`` (``/projects/<id>``), with COVEY_WEB=1 and a configured ``page_url``
    without query or fragment; '' otherwise. Reads no key; never raises."""
    base = page_url(path)
    project = str(project_id or "").strip()
    if not base or "?" in base or "#" in base or not project:
        return ""
    return page_link(base, f"projects/{quote(project, safe='')}")


def topic_url(topic_id, *, project_id="", path=None) -> str:
    """The web page's deep link for ``topic_id`` (in its project's graph when ``project_id`` is given, else its
    topic page), with COVEY_WEB=1 and a configured ``page_url``; '' otherwise. Reads no key; never raises."""
    base = page_url(path)
    topic = str(topic_id or "").strip()
    if not base or not topic:
        return ""
    project = str(project_id or "").strip()
    if project:
        return page_link(base, f"projects/{quote(project, safe='')}/graph?sel={quote(topic, safe='')}")
    return page_link(base, f"topics/{quote(topic, safe='')}")


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")  # urlsplit(...).hostname has no brackets.


def base_url_ok(url) -> bool:
    """Whether ``url`` may be the config's base_url: https://, or http:// to this machine's loopback alone (a self-hosted page on the
    same machine, docs/web.md 自托管); the key never goes over plain http to anywhere else."""
    url = str(url or "")
    if url.startswith("https://"):
        return True
    if not url.startswith("http://") or any(ch.isspace() for ch in url):
        return False
    try:
        parts = urlsplit(url)
        return parts.hostname in LOOPBACK_HOSTS and parts.username is None and (parts.port is None or parts.port > 0)
    except ValueError:
        return False


def _seconds(value, default) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and 0.2 <= value <= 3600 else default


def load_config(path=None) -> Config:
    """The config ``COVEY_WEB_CONFIG`` (or ``path``) names; ValueError says what is wrong (never the key itself)."""
    path = str(path or cenv.get(CONFIG_ENV, "") or "").strip()
    if not path:
        raise ValueError("COVEY_WEB_CONFIG 没有设置")
    data = read_object(Path(path))
    base = str(data.get("base_url") or "").strip().rstrip("/")
    if not base_url_ok(base):
        raise ValueError("配置里的 base_url 要以 https:// 开头（自托管在本机时可以是 http://127.0.0.1:端口）")
    key_file = str(data.get("key_file") or "").strip()
    try:
        key = Path(key_file).read_text().strip() if key_file else ""
    except OSError as exc:
        raise ValueError(f"key_file 读不了：{type(exc).__name__}") from exc
    if not key:
        raise ValueError("key_file 是空的或没有写")
    return Config(base, key, _seconds(data.get("push_seconds"), PUSH_SECONDS), _seconds(data.get("poll_seconds"), POLL_SECONDS))


# -- items ----------------------------------------------------------------------------------------------------------------------

def _has_nul(value) -> bool:
    """Whether a payload tree contains a literal U+0000 in any string (keys included). Short-circuits on the first hit."""
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(key) or _has_nul(val) for key, val in value.items())
    if isinstance(value, (list, tuple)):
        return any(_has_nul(val) for val in value)
    return False


def _strip_nul(value):
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {key.replace("\x00", "") if isinstance(key, str) else key: _strip_nul(val) for key, val in value.items()}
    if isinstance(value, list):
        return [_strip_nul(val) for val in value]
    if isinstance(value, tuple):
        return tuple(_strip_nul(val) for val in value)
    return value


def strip_nul(value):
    """递归删掉出站同步载荷里的字面 NUL（U+0000）；没有 NUL 时原样返回同一对象（不重建容器）。

    PostgreSQL 的 jsonb 不接受 ``\\u0000``（服务端报 ``22P05``、整批 HTTP 500），而一轮 turn 的正文或进度里
    可能混进 NUL；不剥掉它，这一批就永远发不出去。只删真实的 NUL 字符，文本里写成六个字符的 ``\\u0000``
    转义不动。"""
    return _strip_nul(value) if _has_nul(value) else value


def rev(data) -> str:
    """The hash of an item's data."""
    return hashlib.sha1(fast_json.dumps_bytes(data, sort_keys=True, default=str)).hexdigest()[:16]


def item(kind, key, data) -> dict:
    # Clean NUL before hashing so the rev matches the bytes actually sent. The key is cleaned too (a key with NUL would
    # itself be rejected by the page's database); strip_nul returns the same object when there is no NUL.
    clean_data = strip_nul(data)
    clean_key = strip_nul(str(key))
    return {"type": kind, "key": clean_key, "rev": rev(clean_data), "data": clean_data}


def clip(text) -> str:
    """``text`` cut to BODY_BYTES (a note says so)."""
    text = str(text or "")
    raw = text.encode()
    if len(raw) <= BODY_BYTES:
        return text
    return raw[:BODY_BYTES - len(CUT_NOTE.encode())].decode(errors="ignore") + CUT_NOTE


def batches(items) -> list:
    """``items`` in batches of at most BATCH_ITEMS items and BATCH_BYTES bytes as sent, UTF-8 with the separator (a Chinese character
    is three; one item over the size is a batch of its own)."""
    out, current, size = [], [], 0
    for each in items:
        weight = len(fast_json.dumps_bytes(each)) + 2
        if current and (len(current) >= BATCH_ITEMS or size + weight > BATCH_BYTES):
            out.append(current)
            current, size = [], 0
        current.append(each)
        size += weight
    if current:
        out.append(current)
    return out


# -- the ledger -----------------------------------------------------------------------------------------------------------------

LEDGER_JOURNAL = "inbox.jsonl"
LEDGER_COMPACT_OPS = 200  # Compact journal into inbox.json after this many incremental journal lines.


class Ledger:
    """The inbox and its workers share <state>/web/inbox.json (snapshot) + inbox.jsonl (append-only delta):
    {"ops": {op_id: {seq, state, message, acked}}}. ``state``: received (taken, not done), done, failed."""

    def __init__(self, state_dir) -> None:
        self.path = Path(state_dir) / FOLDER / LEDGER
        self.journal_path = Path(state_dir) / FOLDER / LEDGER_JOURNAL
        self.lock = threading.Lock()
        self._journal_lines = 0
        data = read_object(self.path)
        self.ops = data.get("ops") if isinstance(data.get("ops"), dict) else {}
        self._replay_journal()

    def _replay_journal(self) -> None:
        if not self.journal_path.is_file():
            return
        try:
            raw = self.journal_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        lines = 0
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                entry = fast_json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            op_id = entry.get("op_id")
            row = entry.get("row")
            if isinstance(op_id, str) and op_id and isinstance(row, dict):
                self.ops[op_id] = row
                lines += 1
        self._journal_lines = lines

    def get(self, op_id) -> dict | None:
        with self.lock:
            return dict(self.ops[op_id]) if op_id in self.ops else None

    def take(self, op_id, seq) -> None:
        """Write the op down as received, before anything is done for it."""
        self._set(op_id, {"seq": seq, "state": "received", "message": "", "acked": False})

    def finish(self, op_id, state, message) -> None:
        with self.lock:
            row = dict(self.ops.get(op_id) or {})
            updated = {**row, "state": state, "message": str(message)[:500]}
            self.ops[op_id] = updated
            self._append_or_compact([(op_id, updated)])

    def acked(self, op_ids) -> None:
        with self.lock:
            changed = []
            for op_id in op_ids:
                if op_id in self.ops:
                    updated = {**self.ops[op_id], "acked": True}
                    self.ops[op_id] = updated
                    changed.append((op_id, updated))
            if changed:
                self._append_or_compact(changed)

    def poll(self, after, in_flight) -> tuple[int, list[dict]]:
        """Cursor for new work, and finished acks to retry. A worker that died before finish needs its row back.
        A live worker owns publication through its ack, including any settings push before that ack."""
        retry = []
        with self.lock:
            for op_id, row in self.ops.items():
                if row.get('acked') or op_id in in_flight:
                    continue
                if row['state'] == 'received':
                    after = min(after, row['seq'] - 1)
                else:
                    retry.append({'op_id': op_id, 'seq': row['seq'], 'state': row['state'], 'message': row['message']})
        return after, retry

    def _set(self, op_id, row) -> None:
        with self.lock:
            self.ops[op_id] = row
            self._append_or_compact([(op_id, row)])

    def _append_or_compact(self, updates: list[tuple[str, dict]]) -> None:
        if len(self.ops) > LEDGER_KEPT + LEDGER_COMPACT_OPS or self._journal_lines + len(updates) >= LEDGER_COMPACT_OPS:
            self._save()
            return
        try:
            self.journal_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            payload = b"".join(fast_json.dumps_bytes({"op_id": op_id, "row": row}) + b"\n" for op_id, row in updates)
            fd = os.open(self.journal_path, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_CLOEXEC, 0o600)
            try:
                view = memoryview(payload)
                written = 0
                while written < len(view):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        raise OSError("short write to inbox journal")
                    written += n
            finally:
                os.close(fd)
            self._journal_lines += len(updates)
        except OSError:
            self._save()

    def _save(self) -> None:
        if len(self.ops) > LEDGER_KEPT:
            old = sorted((name for name, row in self.ops.items() if row.get("acked")), key=lambda name: self.ops[name].get("seq") or 0)
            for name in old[:len(self.ops) - LEDGER_KEPT]:
                self.ops.pop(name, None)
        write_json(self.path, {"ops": self.ops}, ensure_ascii=False)
        try:
            if self.journal_path.exists():
                self.journal_path.unlink(missing_ok=True)
        except OSError:
            pass
        self._journal_lines = 0
