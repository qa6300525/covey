"""The bot's four events over one lark_oapi WebSocket instead of four lark-cli consumers.

Enabled automatically when ``lark_oapi`` is installed and the Feishu profile credentials can be loaded
(feishu/events.py ``consume`` asks ``enabled()`` and only then comes here, and nothing in this module
imports ``lark_oapi`` before the connection thread starts). One app has one event connection, so when active
no lark-cli consumer runs at all (lark-cli refuses to start while this one is connected).

The SDK hands each event over as the raw v2 envelope; the converters below turn it into the dict lark-cli's ``--jq``
of the same event key prints (feishu/events.py ``*_JQ``), so the handlers cannot tell the two transports apart. A
callback (``card.action.trigger``) is answered with a toast in the same frame, once the click is queued (HELD_TOAST
while the Bridge's start, which connects first with ``Intake.start``, has not attached the click consumer yet):
lark-cli always answers ``{"code":200}`` itself. Events are queued per key and handled on that key's own consumer
thread, as with lark-cli, so a slow message never delays the connection's pings or a click's toast. What is taken in
stays on disk until it is handled (feishu/event_spool.py): a stop, a restart or a crash before then leaves it to the
next start, which hands it to its consumer before what came since.
"""
from __future__ import annotations

import functools
import json
import os
import queue
import re
import threading
import time
from collections import OrderedDict
from typing import Any

from covey.core import timing
from covey.feishu import event_spool, events, sdk
from covey.feishu.events import (CARD_ACTION_EVENT_KEY, MENU_EVENT_KEY, MESSAGE_EVENT_KEY, READ_EVENT_KEY,
                                 REPLY_CONTEXT, SUBSCRIPTIONS, consumer, format_event_stderr)

TOAST_TEXT = '收到'
TOAST = {'toast': {'type': 'info', 'content': TOAST_TEXT}}  # What the click's callback answers.
# What it answers while the Bridge is still starting (``start`` came before the click consumer): the click waits in its
# queue and is handled once the start's recovery is over, a few seconds later (docs/architecture.md 启动顺序).
HELD_TOAST_TEXT = '收到，机器人刚重启，稍后处理'
HELD_TOAST = {'toast': {'type': 'info', 'content': HELD_TOAST_TEXT}}
DEDUP_LIMIT = 2048  # Event IDs remembered: an SDK reconnect or Feishu's redelivery repeats a recent one.
QUEUE_LIMIT = 256  # Events waiting for one key's consumer thread.
CONNECT_RETRY_SECONDS = 20  # Ceiling of the wait before the connection thread starts the client again.
POLL_SECONDS = .25  # How often the watcher reads whether the client is connected (an attribute read).


def enabled(profile=None) -> bool:
    return sdk.available(profile)


def active() -> bool:
    """Whether this process has started an SDK WebSocket intake."""
    return _intake is not None


# ---- the converters: v2 envelope in, the dict of the key's JQ out ----

def _dig(node: Any, *path: str) -> Any:
    for name in path:
        node = node.get(name) if isinstance(node, dict) else None
    return node


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _stamp(value: Any) -> str | None:
    """A timestamp as lark-cli prints it: a string (Feishu's are strings already; a number becomes one)."""
    if isinstance(value, bool) or value in (None, ''):
        return None
    return str(value)


def _millis(value: Any) -> str | None:
    """A timestamp in milliseconds as a string: the menu click's own is in epoch seconds (lark-cli prints it times 1000)."""
    stamp = _stamp(value)
    if stamp is None or not stamp.isdigit():
        return stamp
    return stamp if int(stamp) >= 10 ** 11 else str(int(stamp) * 1000)


def _compact_mentions(mentions: Any) -> list[dict[str, str]]:
    """The message's mentions as lark-cli's compact form (``id`` an open_id, ``key``, ``name``)."""
    result = []
    for mention in mentions if isinstance(mentions, list) else []:
        if not isinstance(mention, dict):
            continue
        ident = mention.get('id')
        if isinstance(ident, dict):
            ident = ident.get('open_id') or ident.get('user_id') or ident.get('union_id')
        result.append({'id': ident or '', 'key': str(mention.get('key') or ''), 'name': str(mention.get('name') or '')})
    return result


# How lark-cli writes a post's inline styles (seen on its +messages-mget of real posts).
_STYLES = (('lineThrough', '~~', '~~'), ('underline', '<u>', '</u>'))


def _styled(text: str, style: Any) -> str:
    style = set(style) if isinstance(style, list) else set()
    if not text:
        return text
    stars = ('*' if 'italic' in style else '') + ('**' if 'bold' in style else '')
    text = f'{stars}{text}{stars[::-1]}'
    for name, before, after in _STYLES:
        if name in style:
            text = f'{before}{text}{after}'
    return text


def _post_element(element: Any, named: dict[str, str]) -> str:
    """One inline element of a post as lark-cli renders it: styled text, [text](href), @name, ![Image](key),
    a fenced code block, ---, :EMOJI:."""
    if not isinstance(element, dict):
        return ''
    tag = element.get('tag')
    if tag == 'text':
        return _styled(str(element.get('text') or ''), element.get('style'))
    if tag == 'a':
        text, href = str(element.get('text') or ''), str(element.get('href') or '')
        return f'[{_styled(text, element.get("style"))}]({href})' if text else href
    if tag == 'at':
        name = str(element.get('user_name') or named.get(str(element.get('user_id') or ''), '') or '').lstrip('@')
        return '@' + (name or str(element.get('user_id') or ''))
    if tag == 'img':
        return f'![Image]({element.get("image_key") or ""})'
    if tag == 'media':
        key, name = str(element.get('file_key') or ''), str(element.get('file_name') or '')
        return f'<file key="{key}"' + (f' name="{name}"' if name else '') + '/>'
    if tag == 'code_block':
        return f'\n```{element.get("language") or ""}\n{element.get("text") or ""}\n```\n'
    if tag == 'hr':
        return '\n---\n'
    if tag == 'emotion':
        return f':{element.get("emoji_type") or ""}:'
    return str(element.get('text') or '')


def _post_text(content: str, named: dict[str, str]) -> str:
    """A post as lark-cli prints it: its title on the first line, then each paragraph's elements run together, the
    paragraphs a line each. The message API's JSON as it is when it is not a post's."""
    try:
        body = json.loads(content)
    except ValueError:
        return content
    if isinstance(body, dict) and not isinstance(body.get('content'), list):  # Keyed by language: the first one.
        body = next((value for value in body.values() if isinstance(value, dict) and 'content' in value), body)
    paragraphs = body.get('content') if isinstance(body, dict) else None
    if not isinstance(paragraphs, list):
        return content
    lines = [str(body.get('title'))] if body.get('title') else []
    lines += [''.join(_post_element(element, named) for element in paragraph)
              for paragraph in paragraphs if isinstance(paragraph, list)]
    return '\n'.join(lines)


def _plain_text(message_type: str, content: Any, mentions: list[dict[str, str]]) -> str:
    """A text message's content as readable text (its words, mention placeholders named), a post's as lark-cli
    renders it (``_post_text``: elements in a paragraph run together, where message_parts.py would put each on its
    own line); the content of any other type stays the message API's JSON, which feishu/message_parts.py reads as
    it reads lark-cli's rendering (the same model text for images and files)."""
    content = content if isinstance(content, str) else ''
    if message_type == 'post':
        return _post_text(content, {m['key']: m['name'] for m in mentions if m['key'] and m['name']})
    if message_type != 'text':
        return content
    try:
        body = json.loads(content)
    except ValueError:
        return content
    words = body.get('text') if isinstance(body, dict) else None
    if not isinstance(words, str):
        return content
    named = {m['key']: m['name'].lstrip('@') for m in mentions if m['key'] and m['name']}
    if named:
        pattern = '|'.join(re.escape(key) for key in sorted(named, key=len, reverse=True))
        words = re.sub(pattern, lambda found: '@' + named[found.group(0)], words)
    return words


def message_event(raw: dict[str, Any]) -> dict[str, Any]:
    """``im.message.receive_v1``: the fields of events.MESSAGE_EVENT_JQ. ``reply_to`` is the message's parent
    (lark-cli's name for it; ``parent_id`` stays empty as there), ``update_time`` is set only when it differs from
    ``create_time``, ``sender_type`` ``app`` reads ``bot``."""
    header, message = raw.get('header') or {}, _dig(raw, 'event', 'message') or {}
    sender = _dig(raw, 'event', 'sender') or {}
    mentions = _compact_mentions(message.get('mentions'))  # [] when the message mentions no one
    message_type = _text(message.get('message_type'))
    created, updated = _stamp(message.get('create_time')), _stamp(message.get('update_time'))
    sender_type = _text(sender.get('sender_type'))
    return {
        'chat_id': _text(message.get('chat_id')), 'chat_type': _text(message.get('chat_type')),
        'sender_id': _text(_dig(sender, 'sender_id', 'open_id')),
        'sender_type': 'bot' if sender_type == 'app' else sender_type,
        'message_type': message_type, 'content': _plain_text(message_type or '', message.get('content'), mentions),
        'message_id': _text(message.get('message_id')), 'id': _text(message.get('message_id')),
        'root_id': _text(message.get('root_id')), 'parent_id': None, 'reply_to': _text(message.get('parent_id')),
        'thread_id': _text(message.get('thread_id')), 'create_time': created,
        'update_time': updated if updated and updated != created else None,
        'event_id': _text(header.get('event_id')), 'timestamp': _stamp(header.get('create_time')),
        'type': MESSAGE_EVENT_KEY, 'mentions': mentions or None,  # lark-cli prints null without any
        'user_agent': _text(message.get('user_agent')),
    }


def _json_string(value: Any) -> str | None:
    """A click's value or form as lark-cli prints it: the JSON string of an object, nothing for an empty one."""
    if value in (None, '', {}, []):
        return None
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def card_action_event(raw: dict[str, Any]) -> dict[str, Any]:
    """``card.action.trigger``: the fields of events.CARD_ACTION_EVENT_JQ. ``action_value`` and ``form_value`` are
    JSON strings (app/card_actions.py reads either); ``formValue`` is the old client's name and stays empty."""
    header, event = raw.get('header') or {}, raw.get('event') or {}
    action, context = event.get('action') or {}, event.get('context') or {}
    return {
        'event_id': _text(header.get('event_id')), 'operator_id': _text(_dig(event, 'operator', 'open_id')),
        'message_id': _text(context.get('open_message_id')), 'chat_id': _text(context.get('open_chat_id')),
        'token': _text(event.get('token')), 'action_tag': _text(action.get('tag')),
        'action_value': _json_string(action.get('value')), 'action_name': _text(action.get('name')),
        'form_value': _json_string(action.get('form_value')), 'formValue': None,
        'option': _text(action.get('option')), 'input_value': _text(action.get('input_value')),
        'timestamp': _stamp(header.get('create_time')),
    }


def menu_event(raw: dict[str, Any]) -> dict[str, Any]:
    """``application.bot.menu_v6``: the fields of events.MENU_EVENT_JQ. ``timestamp`` is the event's delivery time (header.create_time),
    ``menu_timestamp`` the click's (event.timestamp, seconds, times 1000), both millisecond strings."""
    header, event = raw.get('header') or {}, raw.get('event') or {}
    operator = _text(_dig(event, 'operator', 'operator_id', 'open_id'))
    return {'event_id': _text(header.get('event_id')), 'event_key': _text(event.get('event_key')),
            'operator_id': operator, 'operator_open_id': operator, 'timestamp': _stamp(header.get('create_time')),
            'menu_timestamp': _millis(event.get('timestamp')), 'app_id': _text(header.get('app_id'))}


def read_event(raw: dict[str, Any]) -> dict[str, Any]:
    """``im.message.message_read_v1``: the fields of events.READ_EVENT_JQ, straight from the envelope."""
    reader = _dig(raw, 'event', 'reader') or {}
    ids = _dig(raw, 'event', 'message_id_list')
    return {'event_id': _text(_dig(raw, 'header', 'event_id')), 'reader_id': _text(_dig(reader, 'reader_id', 'open_id')),
            'read_time': _stamp(reader.get('read_time')), 'message_ids': ids if isinstance(ids, list) else None}


CONVERTERS = {MESSAGE_EVENT_KEY: message_event, CARD_ACTION_EVENT_KEY: card_action_event,
              MENU_EVENT_KEY: menu_event, READ_EVENT_KEY: read_event}


# ---- the connection ----

class _Link:
    """Stands in for the ``Popen`` of a lark-cli consumer in events.ConsumerHealth: ``pid`` is this process,
    ``poll()`` is None while the connection is up (health's ``alive``)."""

    def __init__(self):
        self.pid = os.getpid()
        self.up = False

    def poll(self):
        return None if self.up else 1


class Intake:
    """The one WebSocket client, the per-key queues and the ready state of each consumer."""

    def __init__(self, ctx, shutdown: threading.Event, log, retry_seconds):
        self.ctx, self.shutdown, self.log = ctx, shutdown, log
        self.retry = min(retry_seconds, CONNECT_RETRY_SECONDS)
        # Reentrant: stop() takes it, and the Bridge's SIGTERM handler runs stop() on the main thread, which may be inside
        # start() or the message consumer's consume() holding it at that moment.
        self.lock = threading.RLock()
        self.queues = {key: queue.Queue(QUEUE_LIMIT) for key in SUBSCRIPTIONS}
        self.attached: set[str] = set()
        self.seen: OrderedDict[str, None] = OrderedDict()
        self.link = _Link()
        self.connected = False
        self.started = False
        self.client = None
        self.loop = None
        self.go = threading.Event()  # Set by start (or the first consume): the thread may connect.
        self.up = threading.Event()  # Set while connected: what wait_connected waits on.
        # Each event on disk from its arrival until handled (feishu/event_spool.py); None without a state directory.
        self.spool = event_spool.spool_for(ctx, log, self.first_time)

    # -- events in --

    def first_time(self, event_id: str | None) -> bool:
        """False for an event ID seen within the last DEDUP_LIMIT events."""
        if not event_id:
            return True
        with self.lock:
            if event_id in self.seen:
                self.seen.move_to_end(event_id)
                return False
            self.seen[event_id] = None
            while len(self.seen) > DEDUP_LIMIT:
                self.seen.popitem(last=False)
        return True

    def forget(self, event_id: str | None) -> None:
        """Drop ``event_id`` from the in-memory dedup table when an unspooled or overflowed event had to be rejected."""
        if not event_id:
            return
        with self.lock:
            self.seen.pop(event_id, None)

    def on_payload(self, payload: bytes) -> dict[str, Any] | None:
        """What the SDK calls (on its loop thread) for an event frame: queue the event, answer a click with its
        toast. Quick on purpose: the callback's answer is due within 3 s, and this thread also runs the pings."""
        try:
            raw = json.loads(payload)
            key = _dig(raw, 'header', 'event_type')
            convert = CONVERTERS.get(key)
            if convert is None:
                return None
            event = convert(raw)
        except (ValueError, TypeError, AttributeError) as exc:
            self.log(f'event websocket: unreadable event ({type(exc).__name__})')
            return None
        if self.first_time(event.get('event_id')):
            name = self.spool.keep(key, event) if self.spool is not None else ''  # Its write is queued, not done.
            try:
                self.queues[key].put_nowait((event, name))
            except queue.Full:
                if name and self.spool is not None and self.spool.defer(key, event, name):
                    self.log(f'event websocket: {key} queue full; event deferred via spool')
                else:
                    if name and self.spool is not None:
                        self.spool.done(name)
                    self.forget(event.get('event_id'))
                    self.log(f'event websocket: {key} queue full; event dropped')
                    return None
        if key != CARD_ACTION_EVENT_KEY:
            return None
        with self.lock:
            attached = key in self.attached
        return TOAST if attached else HELD_TOAST

    # -- consumers --

    def consume(self, key: str, handle) -> None:
        """Handle the key's events on this thread until shutdown: events.consume's job with lark-cli. First what the
        last run took in and did not handle (feishu/event_spool.py), in the order it came; each event is settled (its
        kept file removed) when ``handle`` returns, or later by whoever took it over with ``event_spool.hold``."""
        sub, health = SUBSCRIPTIONS[key], consumer(key)
        marker = {REPLY_CONTEXT: True} if key == MESSAGE_EVENT_KEY else {}  # The event names type, root, parent, mentions.
        health.starting(self.link)
        with self.lock:
            self.attached.add(key)
            up = self.connected
        if up:
            self._ready(key)
        self._start()
        pending, spool = self.queues[key], self.spool
        if spool is not None:
            spool.wait_loaded(event_spool.LOAD_SECONDS)  # Read at the start, long before the consumers attach.
        while not self.shutdown.is_set():
            item = spool.left(key) if spool is not None else None
            if item is None:
                try:
                    item = pending.get(timeout=.5)
                except queue.Empty:
                    continue
            event, name = item
            health.begin()
            timing.arrived()  # A message's or click's flow counts from here (core/timing.py).
            try:
                on_error = functools.partial(spool.fail, key, name, event) if (spool is not None and name) else None
                with event_spool.settling(functools.partial(spool.done, name) if name else None, on_error=on_error):
                    handle({**event, **marker}, self.ctx)
            except Exception as exc:  # noqa: BLE001
                self.log(f'{sub.handler} error: {exc}')
            finally:
                timing.take_arrival()
                health.end()

    def _ready(self, key: str) -> None:
        line = f'[event] ready event_key={key}'  # The line deploy_bridge.sh counts and ConsumerHealth.stderr reads.
        consumer(key).stderr(line)
        self.log(format_event_stderr(line))

    def _set_connected(self, up: bool) -> None:
        with self.lock:
            if self.connected == up:
                return
            self.connected = up
            (self.up.set if up else self.up.clear)()
            self.link.up = up
            keys = sorted(self.attached)
        for key in keys:
            if up:
                self._ready(key)
            else:
                consumer(key).failed('disconnected')
        timing, self.timing = getattr(self, 'timing', None), None
        if up and timing:  # Each step of the first connect, to see where a slow one went (T648).
            self.log('event websocket connect ms ' + ' '.join(
                f'{name}={round(timing[name] * 1000)}' for name in ('creds', 'import', 'wait') if name in timing)
                + f" handshake={round((time.monotonic() - timing['connecting_at']) * 1000)}")
        if up and not keys:  # Connected during the Bridge's start (start): events are taken in, handled once it is over.
            self.log('event websocket connected; events wait for the start to finish')
        if not up:
            self.log('event websocket disconnected; the SDK reconnects')

    # -- the client --

    def prepare(self) -> None:
        """Start the connection thread without connecting: it imports lark_oapi's connection modules (a second or two of
        work) while the Bridge checks the app's identity, then waits for ``start``."""
        self._start(connect=False)

    def start(self) -> None:
        """Connect now, before any consumer attaches: the Bridge's start does, once the app's identity is checked, so
        clicks and messages are taken in (a click answered with HELD_TOAST) while it recovers; each waits in its key's
        queue for that key's consumer. Once only, as the first ``consume`` would."""
        self._start()

    def _start(self, connect=True) -> None:
        if connect:
            self.go.set()
        if self.spool is not None:
            self.spool.start()  # Reads what the last run left meanwhile, before it writes anything of this one.
        with self.lock:
            if self.started:
                return
            self.started = True
        threading.Thread(target=self._run, name='event-websocket', daemon=True).start()

    def _run(self) -> None:
        """Connect and run the SDK client until shutdown, again after each failure."""
        while not self.shutdown.is_set():
            over = threading.Event()
            try:
                self._run_client(over)
            except Exception as exc:  # noqa: BLE001
                if self.shutdown.is_set():
                    break
                self.log(f'event websocket stopped: {type(exc).__name__}; retrying in {self.retry:g}s')
            finally:
                over.set()
                self._set_connected(False)
            self.shutdown.wait(self.retry)

    def _run_client(self, over: threading.Event) -> None:
        # lark_oapi is imported here, on this thread: its ws module makes the asyncio loop that start() runs on.
        from covey.feishu import sdk
        began = time.monotonic()
        creds = sdk.client(self.ctx.profile)  # In memory only; never logged or written. Imports lark_oapi.core alone.
        steps = {'creds': time.monotonic() - began}
        _skip_pkg_resources()
        from lark_oapi.core.enum import LogLevel
        ws_client = _ws_client()
        steps['import'] = time.monotonic() - began - steps['creds']
        waited = time.monotonic()
        while not self.go.wait(.2):  # Imported (prepare): connect once the Bridge has checked the app's identity.
            if self.shutdown.is_set():
                return
        steps['wait'] = time.monotonic() - waited
        handler = _Handler(self.on_payload)  # The raw envelope: no typed models, no validation.
        client = ws_client.Client(creds.config.app_id, creds.config.app_secret, log_level=LogLevel.ERROR,
                                  event_handler=handler, domain=creds.config.domain)
        with self.lock:
            if self.shutdown.is_set():  # The Bridge began to stop while this connected: take nothing in now.
                return
            self.client, self.loop = client, ws_client.loop
            self.timing = {**steps, 'connecting_at': time.monotonic()}  # What the first connect says it took (_set_connected).
        threading.Thread(target=self._watch, args=(client, over), name='event-websocket-watch', daemon=True).start()
        try:
            client.start()  # Blocks: the SDK reconnects by itself; ends when stop() stops its loop.
        except RuntimeError:
            if not self.shutdown.is_set():
                raise

    def _watch(self, client, over: threading.Event) -> None:
        """Read whether the client holds a connection (lark-oapi 1.7.4 keeps it in ``_conn``)."""
        while not over.wait(POLL_SECONDS) and not self.shutdown.is_set():
            self._set_connected(getattr(client, '_conn', None) is not None)

    def stop(self) -> None:
        """Close the connection and stop the SDK's loop, once; called when the Bridge stops. The Bridge calls it twice
        (on the signal and at the end of its main): the second disconnect, on a loop already stopped, only waited out
        its 2 s before the process could exit and the Manager start the next one (T648). Each call then lets the
        kept events' queued writes and removals finish, at most event_spool.FLUSH_SECONDS and not at all when none
        are queued: the second comes after the last message and the clicks being handled are done."""
        with self.lock:
            client, loop, self.client, self.loop = self.client, self.loop, None, None
            kept = {key: self.queues[key].qsize() for key in (MESSAGE_EVENT_KEY, CARD_ACTION_EVENT_KEY, *self.attached)}
        if client is not None and loop is not None:
            self._disconnect(client, loop, kept)
        if self.spool is not None:
            self.spool.flush(event_spool.FLUSH_SECONDS)

    def _disconnect(self, client, loop, kept) -> None:
        left = ' '.join(f'{key}={n}' for key, n in sorted(kept.items()) if n)
        if left:  # Taken in (a click answered) and not handled: kept for the next start (feishu/event_spool.py).
            self.log(f'event websocket: stopping with events not handled {left}')
        client._auto_reconnect = False
        try:
            import asyncio
            asyncio.run_coroutine_threadsafe(client._disconnect(), loop).result(2)
        except Exception:  # noqa: BLE001 - the process is ending
            pass
        loop.call_soon_threadsafe(loop.stop)

    def wait_connected(self, seconds: float) -> bool:
        """Wait up to ``seconds`` for the connection: the Bridge's start does before its recovery, which otherwise kept
        the connection thread from the CPU until it was over (T648: connected 0.15 s before the recovery ended)."""
        return self.up.wait(seconds)

    def status(self) -> dict[str, Any]:
        with self.lock:
            return {'status': 'receiving' if self.connected else ('disconnected' if self.started else 'starting'),
                    'transport': 'sdk', 'scope': 'SDK WebSocket connection state'}


def _skip_pkg_resources() -> None:
    """lark-oapi 1.7.4 vendors protobuf under lark_oapi/ws/pb/google, whose __init__ declares a namespace package with
    pkg_resources: importing that scans every installed distribution, 3.4 s of the connection's 6.5 s start (T648). The
    vendored package is one directory, so it is put in sys.modules as a plain package of that directory beforehand. Nothing
    is done when it is imported already, or when lark_oapi or that directory is not where this expects."""
    import importlib.util
    import sys
    import types
    name = 'lark_oapi.ws.pb.google'
    if name in sys.modules:
        return
    try:
        spec = importlib.util.find_spec('lark_oapi')
    except (ImportError, ValueError):  # ValueError: imported without a __spec__.
        return
    folder = os.path.join(os.path.dirname(spec.origin), 'ws', 'pb', 'google') if spec and spec.origin else ''
    if not folder or not os.path.isfile(os.path.join(folder, 'protobuf', '__init__.py')):
        return
    package = types.ModuleType(name)
    package.__path__, package.__package__ = [folder], name
    sys.modules[name] = package


class _Handler:
    """All lark-oapi 1.7.4's ws Client asks of its event handler: ``_do_without_validation(payload)``, its answer."""

    def __init__(self, handle):
        self._do_without_validation = handle


def _ws_client():
    """lark_oapi.ws.client, imported with a stand-in for lark_oapi.event.dispatcher_handler: the client names
    EventDispatcherHandler only in annotations, and that module imports every API's event processors, 1.5 s of the 2.3 s
    the connection's imports took without pkg_resources, 8 s while the Bridge's start ran beside it (live start 503, T648).
    The stand-in is gone again once the client is imported: a later import of the module gets the real one."""
    import sys
    import types
    name = 'lark_oapi.event.dispatcher_handler'
    if 'lark_oapi.ws.client' not in sys.modules and name not in sys.modules:
        stand_in = types.ModuleType(name)
        stand_in.EventDispatcherHandler = _Handler
        sys.modules[name] = stand_in
        try:
            from lark_oapi.ws import client
        finally:
            if sys.modules.get(name) is stand_in:
                del sys.modules[name]
        return client
    from lark_oapi.ws import client
    return client


_intake: Intake | None = None
_intake_lock = threading.Lock()


def intake(ctx, shutdown, log, retry_seconds) -> Intake:
    global _intake
    with _intake_lock:
        if _intake is None:
            _intake = Intake(ctx, shutdown, log, retry_seconds)
        return _intake


def consume(ctx, key, *, handle, shutdown, log, retry_seconds) -> None:
    """events.consume's SDK side: handle(event, ctx) for each event of ``key`` until shutdown."""
    intake(ctx, shutdown, log, retry_seconds).consume(key, handle)


def stop() -> None:
    """Close the connection, if this process opened one."""
    if _intake is not None:
        _intake.stop()


def watch_status(runtime) -> None:
    """The connections thread in SDK mode (feishu/connections.py): the SDK connection's state for health."""
    while not runtime.shutdown.is_set():
        current = _intake
        sample = current.status() if current is not None else {'status': 'starting', 'transport': 'sdk'}
        runtime.connection_health = {**sample, 'checked_at': time.time()}
        runtime.shutdown.wait(30)


def reset() -> None:
    """Forget the connection (tests), its spool's thread ended."""
    global _intake
    with _intake_lock:
        current, _intake = _intake, None
    if current is not None and current.spool is not None:
        current.spool.close()
    events._consumers.clear()
