"""Subprocess plugin channel adapter bridging PluginSupervisor NDJSON RPC into ChannelAdapter.

Translates plugin ``channel.receive`` / ``channel.status`` notifications into canonical Bridge
events and health snapshots, and executes ``channel.send`` / ``channel.typing`` / ``channel.edit``
with explicit tri-state ``SendResult`` (``SENT`` | ``NOT_SENT`` | ``UNCERTAIN``), per-``ref``
in-flight singleflight coalescing, and a bounded 256-entry LRU deduplication cache.

An inbound message is handled on the adapter's own thread, one at a time in the order they came, not on the thread that
reads the plugin's stdout: handling one calls back into the same plugin (the OnIt of a ``/agent``, a reply), and its
answer is read by that thread alone, so on it every such call waited out its timeout and counted against the plugin's
health, and every other call to the plugin waited behind it.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import logging
import queue
import threading
import time
from typing import Any

from covey.app.channels.text_router import extract_agent_command, normalize_agent_prefix
from covey.app.plugins.supervisor import PluginSupervisor
from covey.core import channel_ids, file_cache, plugin_manifest, plugin_rpc
from covey.core.channels import (
    AttachmentRef,
    CanonicalInboundEvent,
    ChannelCapabilities,
    ChannelStatus,
    ChannelTarget,
    OutboundMessage,
    PLAIN_TEXT_CAPABILITIES,
    SEND_NOT_SENT,
    SEND_SENT,
    SEND_UNCERTAIN,
    SendResult,
)
from covey.core.text import cut

_LOG = logging.getLogger(__name__)

SENT_REF_LRU_LIMIT = 256
_COMMAND_SEPARATORS = ":：,，"  # What may follow a direct-answer prefix besides a space (``/agent：看下``).
PEER_CACHE_LIMIT = 512
DEFAULT_TYPING_TIMEOUT = 5.0
INBOUND_IDLE_SECONDS = 60.0  # How long the thread that handles inbound messages waits for the next before it ends.
NON_RETRYABLE_ERROR_CODES = frozenset({
    "reply_window_expired",
    "auth_expired",
    "invalid_target",
    "permission_denied",
    "blocked",
    "missing_ref",
    "missing_target",
    "channel_stopped",
})

_STATUS_MAP = {
    "ready": "connected",
    "connected": "connected",
    "starting": "starting",
    "disconnected": "disconnected",
    "needs_auth": "auth_expired",
    "auth_expired": "auth_expired",
    "rate_limited": "rate_limited",
    "error": "error",
    "stopped": "stopped",
}
_ATTACHMENT_KINDS = frozenset({"image", "file", "voice", "audio", "video"})
# What a channel plugin that mirrors the owner's Feishu account forwards besides its direct-answer prefix (the plugin's
# own list; app/clicks/agent_command.py SLASH_STOPS is the official bot's).
SLASH_STOPS = frozenset({"/stop", "/停止", "/停"})

HOST_TO_PLUGIN_RPCS: dict[str, str] = {
    "channel.send": "发送消息（透传 kind：answer/note/ask/push；必须返回三态 outcome：SENT / NOT_SENT / UNCERTAIN）",
    "channel.edit": "按消息 ID 原地编辑已发消息（需声明 edit_message 能力）",
    "channel.typing": "推送输入中状态提示（需声明 typing 能力，超时 5 秒）",
    "channel.react": "给消息添加表情回应（需声明 reactions 能力）",
    "channel.unreact": "撤回消息的表情回应（需声明 reactions 能力）",
}
HOST_TO_PLUGIN_NOTIFICATIONS: dict[str, str] = {}
PLUGIN_TO_HOST_RPCS: dict[str, str] = {}
PLUGIN_TO_HOST_NOTIFICATIONS: dict[str, str] = {
    "channel.receive": "上报入站消息事件（文字、附件、引用、群与发送者、audience 与 chat_title 等信息）",
    "channel.status": "上报渠道连接状态变化（connected / needs_auth / rate_limited / error 等）",
}


@dataclass
class _InFlightSend:
    event: threading.Event = field(default_factory=threading.Event)
    result: SendResult | None = None


def capabilities_from_manifest(channel_meta: Mapping[str, Any] | None) -> ChannelCapabilities:
    """Build ``ChannelCapabilities`` from a plugin manifest's ``contributes.channel`` section."""
    base = PLAIN_TEXT_CAPABILITIES
    if not isinstance(channel_meta, Mapping):
        return base
    raw = channel_meta.get("capabilities")
    if not isinstance(raw, Mapping):
        return base

    raw_format = str(raw.get("format", base.format) or base.format).strip().lower()
    fmt = "markdown" if raw_format == "markdown" else "plain"
    raw_asks = str(raw.get("asks", base.asks) or base.asks).strip().lower()
    asks = raw_asks if raw_asks in ("buttons", "text", "none") else base.asks

    raw_max = raw.get("max_text", base.max_text)
    max_text = int(raw_max) if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max > 0 else base.max_text
    raw_window = raw.get("reply_window_hours", base.reply_window_hours)
    reply_window = int(raw_window) if isinstance(raw_window, int) and not isinstance(raw_window, bool) and raw_window >= 0 else base.reply_window_hours

    def flag(name: str, default: bool) -> bool:
        val = raw.get(name)
        return val if isinstance(val, bool) else default

    return ChannelCapabilities(
        format=fmt,
        max_text=max_text,
        asks=asks,
        rich_cards=flag("rich_cards", base.rich_cards),
        cardkit_stream=flag("cardkit_stream", base.cardkit_stream),
        threads=flag("threads", base.threads),
        reactions=flag("reactions", base.reactions),
        pins=flag("pins", base.pins),
        menus=flag("menus", base.menus),
        typing=flag("typing", base.typing),
        edit_message=flag("edit_message", base.edit_message),
        recall=flag("recall", base.recall),
        images_in=flag("images_in", base.images_in),
        files_in=flag("files_in", base.files_in),
        voice_in=flag("voice_in", base.voice_in),
        images_out=flag("images_out", base.images_out),
        files_out=flag("files_out", base.files_out),
        supports_group=flag("supports_group", base.supports_group),
        impersonates_owner=flag("impersonates_owner", base.impersonates_owner),
        reply_window_hours=reply_window,
    )


def _canonical_entity(
    slug: str,
    account_id: str,
    canonical_value: str,
    raw_value: str,
    kind: str,
) -> tuple[str, str]:
    """Normalize a chat, actor, or message identifier into its canonical colon-free form."""
    if canonical_value:
        if channel_ids.parse_channel(canonical_value) == slug:
            return canonical_value, raw_value or canonical_value
        raw = raw_value or canonical_value
    else:
        raw = raw_value
    if not raw:
        return "", ""
    if kind == "chat":
        return channel_ids.make_chat_id(slug, account_id, raw), raw
    if kind == "actor":
        return channel_ids.make_actor_id(slug, account_id, raw), raw
    return channel_ids.make_message_id(slug, account_id, raw), raw


def _parse_attachments(raw_items: Any) -> tuple[AttachmentRef, ...]:
    if not isinstance(raw_items, list):
        return ()
    parsed: list[AttachmentRef] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("kind", "file") or "file").strip().lower()
        if kind not in _ATTACHMENT_KINDS:
            kind = "file"
        raw_size = item.get("size", 0)
        size = int(raw_size) if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size >= 0 else 0
        parsed.append(
            AttachmentRef(
                kind=kind,  # type: ignore[arg-type]
                path=str(item.get("path", "") or ""),
                name=str(item.get("name", "") or ""),
                mime=str(item.get("mime", "") or ""),
                size=size,
            )
        )
    return tuple(parsed)


def parse_inbound_event(
    channel_id: str,
    params: Mapping[str, Any],
    default_account_id: str = "",
    access: Any = None,
) -> CanonicalInboundEvent:
    """Normalize a subprocess plugin ``channel.receive`` payload into ``CanonicalInboundEvent``."""
    slug = channel_ids.normalize_slug(channel_id)
    account = str(params.get("account_id", "") or "").strip() or str(default_account_id or "").strip()

    raw_actor_param = str(params.get("raw_actor_id", "") or "").strip()
    actor_param = str(params.get("actor_id", "") or "").strip()
    actor_id, raw_actor = _canonical_entity(slug, account, actor_param, raw_actor_param, "actor")

    raw_peer_param = str(params.get("raw_peer_id", "") or "").strip()
    chat_param = str(params.get("chat_id", "") or "").strip()
    if not chat_param and not raw_peer_param and raw_actor:
        raw_peer_param = raw_actor
    chat_id, raw_peer = _canonical_entity(slug, account, chat_param, raw_peer_param, "chat")

    raw_msg_param = str(params.get("raw_message_id", "") or "").strip()
    msg_param = str(params.get("message_id", "") or "").strip()
    message_id, raw_message = _canonical_entity(slug, account, msg_param, raw_msg_param, "message")

    event_id = str(params.get("event_id", "") or "").strip()
    if not event_id:
        event_id = message_id

    raw_chat_type = str(params.get("chat_type", "p2p") or "p2p").strip().lower()
    chat_type = "group" if raw_chat_type == "group" else "p2p"

    # Never trust a plugin-declared is_owner flag once Access is wired.
    if access is not None and hasattr(access, "is_owner"):
        is_owner = bool(actor_id and access.is_owner(actor_id))
        if not is_owner and raw_actor:
            is_owner = bool(access.is_owner(f"{slug}:{raw_actor}"))
    else:
        is_owner = bool(params.get("is_owner", False))

    unsupported_raw = params.get("unsupported_media")
    unsupported = tuple(
        str(item).strip()
        for item in unsupported_raw
        if isinstance(item, str) and item.strip()
    ) if isinstance(unsupported_raw, list) else ()

    ts_raw = params.get("timestamp", 0.0)
    timestamp = float(ts_raw) if isinstance(ts_raw, (int, float)) and not isinstance(ts_raw, bool) else 0.0
    raw_space_mode = str(params.get("space_mode", "shared") or "shared").strip().lower()
    space_mode = "isolated" if raw_space_mode == "isolated" else "shared"
    raw_audience = str(params.get("audience", "") or "").strip().lower()
    audience = raw_audience if raw_audience in ("self", "external") else ""
    chat_title = cut(" ".join(str(params.get("chat_title", "") or "").split()), 120)

    return CanonicalInboundEvent(
        channel=slug,
        account_id=account,
        event_id=event_id,
        message_id=message_id,
        chat_id=chat_id,
        actor_id=actor_id,
        text=str(params.get("text", "") or ""),
        chat_type=chat_type,  # type: ignore[arg-type]
        is_owner=is_owner,
        raw_peer_id=raw_peer,
        raw_actor_id=raw_actor,
        raw_message_id=raw_message,
        reply_to_message_id=str(params.get("reply_to_message_id", "") or ""),
        thread_id=str(params.get("thread_id", "") or ""),
        quoted_text=str(params.get("quoted_text", "") or ""),
        bot_mentioned=bool(params.get("bot_mentioned", False)),
        attachments=_parse_attachments(params.get("attachments")),
        unsupported_media=unsupported,
        timestamp=timestamp,
        space_mode=space_mode,  # type: ignore[arg-type]
        audience=audience,  # type: ignore[arg-type]
        chat_title=chat_title,
    )


def _normalize_send_result(resp: Any) -> SendResult:
    """Parse an RPC reply from ``channel.send`` / ``channel.edit`` into explicit tri-state ``SendResult``."""
    if not isinstance(resp, Mapping):
        return SendResult(
            outcome=SEND_UNCERTAIN,
            retryable=False,
            error_code="malformed_response",
            error_text="plugin channel returned non-object response",
        )
    outcome = str(resp.get("outcome", "") or "").strip().upper()
    if outcome == SEND_SENT:
        return SendResult(
            outcome=SEND_SENT,
            message_id=str(resp.get("message_id", "") or ""),
        )
    if outcome == SEND_NOT_SENT:
        error_code = str(resp.get("error_code", "") or "").strip()
        raw_err = resp.get("error_text")
        if not raw_err:
            raw_err = resp.get("error", "")
        error_text = cut(str(raw_err or ""), 200)
        retryable = bool(resp.get("retryable", False)) and error_code not in NON_RETRYABLE_ERROR_CODES
        return SendResult(
            outcome=SEND_NOT_SENT,
            retryable=retryable,
            error_code=error_code,
            error_text=error_text,
        )
    error_code = str(resp.get("error_code", "") or "send_uncertain").strip()
    raw_err = resp.get("error_text")
    if not raw_err:
        raw_err = resp.get("error", "")
    return SendResult(
        outcome=SEND_UNCERTAIN,
        retryable=False,
        error_code=error_code,
        error_text=cut(str(raw_err or ""), 200),
    )


class SubprocessChannelAdapter:
    """ChannelAdapter bridging an isolated subprocess channel plugin via ``PluginSupervisor``."""

    def __init__(
        self,
        plugin_id: str,
        supervisor: PluginSupervisor,
        channel_id: str = "",
        capabilities: ChannelCapabilities | None = None,
        account_id: str = "",
        yields_channels: Sequence[str] = (),
        access: Any = None,
        max_sent_refs: int = SENT_REF_LRU_LIMIT,
        send_timeout: float | None = None,
    ) -> None:
        self.plugin_id = str(plugin_id or "").strip()
        if not self.plugin_id:
            raise ValueError("plugin_id must not be empty")
        self._supervisor = supervisor
        self._channel_id = channel_ids.normalize_slug(channel_id or self.plugin_id)
        self._capabilities = capabilities or PLAIN_TEXT_CAPABILITIES
        self._account_id = str(account_id or "").strip()
        self.yields_channels = tuple(
            channel_ids.normalize_slug(item)
            for item in yields_channels
            if str(item or "").strip()
        )
        self._access = access
        self.max_sent_refs = max(1, int(max_sent_refs))
        self._send_timeout = float(send_timeout) if send_timeout is not None else None

        self._lock = threading.RLock()
        self._stopped = True
        self._on_inbound: Callable[[CanonicalInboundEvent], None] | None = None
        self._on_auth_expired: Callable[[str], None] | None = None
        self._sent_refs: OrderedDict[str, SendResult] = OrderedDict()
        self._in_flight: dict[str, _InFlightSend] = {}
        self._peers: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._messages: OrderedDict[str, str] = OrderedDict()
        # The inbound messages not handled yet with the handler bound when each came, and the thread handling them (None
        # while idle): see the module's docstring.
        self._inbound: queue.Queue[tuple[Callable[[CanonicalInboundEvent], None], CanonicalInboundEvent]] = queue.Queue()
        self._inbound_worker: threading.Thread | None = None
        self._status = ChannelStatus(
            channel_id=self._channel_id,
            state="stopped",
            account_id=self._account_id,
            updated_at=time.time(),
        )
        # When (time.monotonic) the plugin last sent ``channel.status``: a report older than the running process came
        # from an earlier run of it and does not say this one is connected.
        self._reported_at = 0.0

    @classmethod
    def from_manifest(
        cls,
        plugin_id: str,
        supervisor: PluginSupervisor,
        manifest: plugin_manifest.Manifest,
        access: Any = None,
    ) -> SubprocessChannelAdapter:
        """Construct an adapter directly from a parsed plugin ``Manifest``."""
        contributes = manifest.contributes()
        channel_meta = contributes.get("channel")
        if not isinstance(channel_meta, Mapping):
            raise ValueError(f"plugin {plugin_id} does not declare contributes.channel")
        cid = str(channel_meta.get("id", "") or plugin_id).strip()
        yields_raw = channel_meta.get("yields")
        yields_channels = tuple(str(item).strip() for item in yields_raw if str(item).strip()) if isinstance(yields_raw, list) else ()
        return cls(
            plugin_id,
            supervisor,
            channel_id=cid,
            capabilities=capabilities_from_manifest(channel_meta),
            yields_channels=yields_channels,
            access=access,
        )

    @property
    def channel_id(self) -> str:
        return self._channel_id

    @property
    def capabilities(self) -> ChannelCapabilities:
        return self._capabilities

    def set_auth_expired_handler(self, handler: Callable[[str], None] | None) -> None:
        """Register callback invoked when this channel reports ``auth_expired``."""
        with self._lock:
            self._on_auth_expired = handler

    def _set_status(self, state: str, detail: str = "", error_code: str = "", account_id: str = "") -> None:
        mapped = _STATUS_MAP.get(str(state or "").strip().lower(), "error")
        with self._lock:
            if account_id:
                self._account_id = str(account_id).strip()
            self._status = ChannelStatus(
                channel_id=self._channel_id,
                state=mapped,  # type: ignore[arg-type]
                account_id=self._account_id,
                detail=cut(str(detail or ""), 200),
                error_code=str(error_code or ""),
                updated_at=time.time(),
            )

    def _notify_auth_expired(self) -> None:
        with self._lock:
            handler = self._on_auth_expired
        if handler is None:
            return
        try:
            handler(self._channel_id)
        except Exception as exc:  # noqa: BLE001 - isolate auth-expired hook failures
            _LOG.warning("channel auth_expired handler failed channel=%s (%s)", self._channel_id, type(exc).__name__)

    def remember_peer(self, chat_id: str, raw_peer_id: str, account_id: str = "") -> None:
        """Cache raw platform peer/account metadata for outbound replies to ``chat_id``."""
        cid = str(chat_id or "").strip()
        peer = str(raw_peer_id or "").strip()
        acct = str(account_id or self._account_id or "").strip()
        if not cid or not peer:
            return
        with self._lock:
            self._peers[cid] = (peer, acct)
            self._peers.move_to_end(cid)
            while len(self._peers) > PEER_CACHE_LIMIT:
                self._peers.popitem(last=False)

    def peer_for(self, chat_id: str) -> tuple[str, str]:
        """Return cached ``(raw_peer_id, account_id)`` for ``chat_id``, or ``('', default_account)``."""
        with self._lock:
            found = self._peers.get(str(chat_id or "").strip())
            if found is not None:
                return found
            return "", self._account_id

    def remember_message(self, message_id: str, raw_message_id: str) -> None:
        """Cache canonical -> raw platform message ID mapping for replies and reactions."""
        cid = str(message_id or "").strip()
        raw = str(raw_message_id or "").strip()
        if not cid or not raw:
            return
        with self._lock:
            self._messages[cid] = raw
            self._messages.move_to_end(cid)
            while len(self._messages) > PEER_CACHE_LIMIT:
                self._messages.popitem(last=False)

    def raw_message_for(self, message_id: str) -> str:
        """Return cached raw platform message ID for ``message_id``, or unwrap a canonical ID for this channel."""
        cid = str(message_id or "").strip()
        if not cid:
            return ""
        with self._lock:
            found = self._messages.get(cid)
        if found:
            return found
        parsed = channel_ids.EXTERNAL_MESSAGE_ID.fullmatch(cid)
        if parsed and parsed.group(1) == self._channel_id:
            return parsed.group(3)
        return cid

    def start(self, on_inbound: Callable[[CanonicalInboundEvent], None], start_process: bool = False) -> None:
        """Bind inbound handler and reflect current subprocess readiness."""
        with self._lock:
            self._on_inbound = on_inbound
            self._stopped = False
        self._set_status("starting")
        if start_process:
            try:
                self._supervisor.start_plugin(self.plugin_id)
            except Exception as exc:  # noqa: BLE001 - surface startup failure via ChannelStatus
                self._set_status("error", detail=str(exc), error_code=type(exc).__name__)
                raise
        # Connected only once the plugin says so (``channel.status``): a running process may not have logged in yet, or
        # not have switched on what it takes over (feishu-personal's web track off), and a channel that yields another
        # one would take that one's messages from that moment (app/channels/registry.py yields).
        snap = self._supervisor.get_managed(self.plugin_id).snapshot()
        if snap.get("auth_state") == "expired":
            self._set_status("auth_expired", detail=str(snap.get("last_error", "")))

    def stop(self) -> None:
        """Detach inbound handler and mark the channel adapter stopped."""
        with self._lock:
            self._stopped = True
            self._on_inbound = None
        self._set_status("stopped")

    def status(self) -> ChannelStatus:
        """Return live ``ChannelStatus`` reconciled against ``PluginSupervisor`` process health: ``connected`` only on the
        plugin's own ``channel.status`` report from the process running now."""
        managed = self._supervisor.get_managed(self.plugin_id)
        snap = managed.snapshot()
        with self._lock:
            current = self._status
            stopped = self._stopped
            reported_at = self._reported_at
        if stopped:
            return current
        proc_status = str(snap.get("status", ""))
        auth_state = str(snap.get("auth_state", ""))
        pid_alive = bool(snap.get("pid_alive"))
        if auth_state == "expired":
            if current.state != "auth_expired":
                self._set_status("auth_expired", detail=str(snap.get("last_error", "")))
                return self._status
            return current
        if proc_status == "disabled":
            return ChannelStatus(channel_id=self._channel_id, state="stopped", account_id=current.account_id, updated_at=time.time())
        if proc_status in ("error", "error_paused", "incompatible"):
            return ChannelStatus(
                channel_id=self._channel_id,
                state="error",
                account_id=current.account_id,
                detail=cut(str(snap.get("last_error", "")), 200),
                error_code=proc_status,
                updated_at=time.time(),
            )
        if not pid_alive and current.state == "connected":
            return ChannelStatus(
                channel_id=self._channel_id,
                state="disconnected",
                account_id=current.account_id,
                detail=cut(str(snap.get("last_error", "")), 200),
                updated_at=time.time(),
            )
        if current.state == "connected" and reported_at < managed.started_mono:
            return ChannelStatus(
                channel_id=self._channel_id,
                state="starting",
                account_id=current.account_id,
                detail="插件重启后还没有报告连上",
                updated_at=time.time(),
            )
        return current

    def _saved_config(self) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        """This plugin's saved config and its ``web_channel`` group ({} without one)."""
        cfg = file_cache.read_object_cached(self._supervisor.paths.plugin_config_file(self.plugin_id), copy_result=False)
        group = cfg.get("web_channel") if isinstance(cfg.get("web_channel"), dict) else {}
        return cfg, group

    @staticmethod
    def _has_web_modes(group: Mapping[str, Any]) -> bool:
        """feishu-personal up to 1.2 keeps a web track mode in its config (``mode``, or the older ``enabled`` switch);
        from 1.3 on there is none: its web channel takes ``/agent`` whenever it is logged in and connected."""
        return "mode" in group or "enabled" in group

    def reads_rich_text(self) -> bool:
        """Whether the plugin acts on an ``/agent`` in a rich text (post) as the official bot reads it (``first_text``:
        leading images skipped, a titled post starting with its title): feishu-personal from 1.3 on, the version
        without web track modes; up to 1.2 it reads a post as "[富文本] …" and forwards no command of it."""
        _cfg, group = self._saved_config()
        return not self._has_web_modes(group)

    def takes_over(self, event: CanonicalInboundEvent) -> bool:
        """Whether this plugin also receives ``event``, a message another channel delivered (the official Feishu bot's), and
        acts on it itself: the owner's direct-answer command with this plugin's prefix (``agent_prefix`` in its saved
        config, ``/agent`` by default; also followed by a colon or comma, ``/agent：看下``, which the plugin hands on as
        ``/agent 看下``) or a slash stop. A channel that declares ``yields`` takes over these alone (app/unified.py wires
        it as the yield rule): anything else stays with the channel that delivered it, which the plugin never sees
        forwarded, so yielding it would lose it."""
        if not event.is_owner:
            return False
        cfg, group = self._saved_config()
        if self._has_web_modes(group):
            mode = str(group.get("mode") or "").strip().lower()
            if mode != "full" and (mode == "dirty_hint_only" or not group.get("enabled")):
                # Up to 1.2 feishu-personal forwards nothing unless its web track is in full mode (the old ``enabled``
                # means full), while it reports connected in every mode that runs the web track.
                return False
        text = event.text.strip()
        if text.lower() in SLASH_STOPS:
            return True
        prefix = normalize_agent_prefix(cfg["agent_prefix"] if "agent_prefix" in cfg else group.get("agent_prefix", ""))
        separator = text[len(prefix):len(prefix) + 1]
        if separator and separator in _COMMAND_SEPARATORS and text[:len(prefix)].lower() == prefix.lower():
            text = f"{prefix} {text[len(prefix) + 1:]}"
        return extract_agent_command(text, prefix) is not None

    def handle_notification(self, method: str, params: Mapping[str, Any], at: float | None = None) -> None:
        """Handle ``channel.status`` and ``channel.receive`` notifications from the plugin subprocess. ``at``: when
        (time.monotonic) the plugin sent a ``channel.status`` replayed to an adapter attached after it (app/unified.py
        keeps each plugin's last one), now when not given."""
        if not isinstance(params, Mapping):
            return
        if method == "channel.status":
            raw_state = str(params.get("state", "") or "").strip().lower()
            detail = str(params.get("detail", "") or "")
            error_code = str(params.get("error_code", "") or "")
            account = str(params.get("account_id", "") or "").strip()
            with self._lock:
                if at is not None and at < self._reported_at:
                    return  # A replayed report older than one the plugin has sent since.
                self._set_status(raw_state or "error", detail=detail, error_code=error_code, account_id=account)
                self._reported_at = time.monotonic() if at is None else at
            if _STATUS_MAP.get(raw_state) == "auth_expired":
                self._notify_auth_expired()
            return
        if method != "channel.receive":
            return
        with self._lock:
            if self._stopped or self._on_inbound is None:
                return
            callback = self._on_inbound
            default_acct = self._account_id
        try:
            event = parse_inbound_event(self._channel_id, params, default_account_id=default_acct, access=self._access)
        except Exception as exc:  # noqa: BLE001 - drop malformed inbound payload without killing reader thread
            _LOG.warning("channel.receive parse failed channel=%s (%s): %s", self._channel_id, type(exc).__name__, exc)
            return
        if event.chat_id and event.raw_peer_id:
            self.remember_peer(event.chat_id, event.raw_peer_id, event.account_id)
        if event.message_id and event.raw_message_id:
            self.remember_message(event.message_id, event.raw_message_id)
        with self._lock:
            self._inbound.put((callback, event))
            if self._inbound_worker is None:
                self._inbound_worker = threading.Thread(target=self._handle_inbound, name=f"channel-in-{self._channel_id}",
                                                        daemon=True)
                self._inbound_worker.start()

    def _handle_inbound(self) -> None:
        """Hand the inbound messages to the Bridge one at a time in the order they came; ends once none came for
        INBOUND_IDLE_SECONDS, under the lock a new one is queued under, so none is left without a thread to handle it."""
        while True:
            try:
                callback, event = self._inbound.get(timeout=INBOUND_IDLE_SECONDS)
            except queue.Empty:
                with self._lock:
                    if self._inbound.empty():
                        self._inbound_worker = None
                        return
                continue
            try:
                callback(event)
            except Exception as exc:  # noqa: BLE001 - one message's failure must not stop the ones after it
                _LOG.warning("channel inbound callback failed channel=%s (%s): %s", self._channel_id, type(exc).__name__, exc)

    def send(self, target: ChannelTarget, ref: str, outbound: OutboundMessage) -> SendResult:
        """Send one idempotent message with per-``ref`` singleflight coalescing and 256-entry LRU dedup."""
        key = str(ref or "").strip()
        if not key:
            return SendResult(
                outcome=SEND_NOT_SENT,
                retryable=False,
                error_code="missing_ref",
                error_text="idempotency ref must not be empty",
            )
        with self._lock:
            if self._stopped:
                return SendResult(
                    outcome=SEND_NOT_SENT,
                    retryable=False,
                    error_code="channel_stopped",
                    error_text="channel adapter is stopped",
                )
            cached = self._sent_refs.get(key)
            if cached is not None:
                self._sent_refs.move_to_end(key)
                return cached
            flight = self._in_flight.get(key)
            if flight is None:
                flight = _InFlightSend()
                self._in_flight[key] = flight
                is_leader = True
            else:
                is_leader = False

        if not is_leader:
            flight.event.wait()
            if flight.result is not None:
                return flight.result
            return SendResult(outcome=SEND_UNCERTAIN, retryable=False, error_code="coalesce_aborted")

        result = SendResult(outcome=SEND_UNCERTAIN, retryable=False, error_code="send_aborted")
        try:
            result = self._rpc_send(target, key, outbound)
        finally:
            flight.result = result
            with self._lock:
                self._in_flight.pop(key, None)
                if result.outcome == SEND_SENT:
                    self._sent_refs[key] = result
                    self._sent_refs.move_to_end(key)
                    while len(self._sent_refs) > self.max_sent_refs:
                        self._sent_refs.popitem(last=False)
            flight.event.set()
        return result

    def _target_payload(self, target: ChannelTarget, reply_to: str = "") -> dict[str, str]:
        cached_peer, cached_acct = self.peer_for(target.chat_id)
        raw_peer = target.raw_peer_id or cached_peer
        account = target.account_id or cached_acct or self._account_id
        effective_reply = self.raw_message_for(reply_to or target.reply_to_message_id)
        return {
            "channel": target.channel or self._channel_id,
            "account_id": account,
            "chat_id": target.chat_id,
            "raw_peer_id": raw_peer,
            "reply_to_message_id": effective_reply,
            "thread_id": target.thread_id,
        }

    def _rpc_send(self, target: ChannelTarget, ref: str, outbound: OutboundMessage) -> SendResult:
        reply_to = self.raw_message_for(outbound.reply_to or target.reply_to_message_id)
        target_dict = self._target_payload(target, reply_to=reply_to)
        if not target_dict["chat_id"] and not target_dict["raw_peer_id"]:
            return SendResult(
                outcome=SEND_NOT_SENT,
                retryable=False,
                error_code="missing_target",
                error_text="chat_id or raw_peer_id is required",
            )
        payload = {
            "ref": ref,
            "target": target_dict,
            "text": outbound.text,
            "kind": outbound.kind,
            "format": outbound.format,
            "reply_to": reply_to,
            "attachments": [
                {
                    "kind": item.kind,
                    "path": item.path,
                    "name": item.name,
                    "mime": item.mime,
                    "size": item.size,
                }
                for item in outbound.attachments
            ],
        }
        return self._call_send_rpc("channel.send", payload)

    def _call_send_rpc(self, method: str, payload: dict[str, Any]) -> SendResult:
        try:
            resp = self._supervisor.call(
                self.plugin_id,
                method,
                payload,
                timeout=self._send_timeout,
                is_write=True,
            )
            return _normalize_send_result(resp)
        except plugin_rpc.RpcTimeoutError as exc:
            _LOG.warning("channel %s timeout channel=%s: %s", method, self._channel_id, exc)
            return SendResult(
                outcome=SEND_UNCERTAIN,
                retryable=False,
                error_code="rpc_timeout",
                error_text=cut(str(exc), 200),
            )
        except plugin_rpc.RpcClosedError as exc:
            _LOG.warning("channel %s pipe closed channel=%s: %s", method, self._channel_id, exc)
            self._set_status("disconnected", detail=str(exc), error_code="pipe_closed")
            return SendResult(
                outcome=SEND_UNCERTAIN,
                retryable=False,
                error_code="pipe_closed",
                error_text=cut(str(exc), 200),
            )
        except plugin_rpc.PluginRpcError as exc:
            return self._map_rpc_error(exc)
        except Exception as exc:  # noqa: BLE001 - unknown failure after write boundary defaults to UNCERTAIN
            _LOG.warning("channel %s failed channel=%s (%s): %s", method, self._channel_id, type(exc).__name__, exc)
            return SendResult(
                outcome=SEND_UNCERTAIN,
                retryable=False,
                error_code=type(exc).__name__,
                error_text=cut(str(exc), 200),
            )

    def _map_rpc_error(self, exc: plugin_rpc.PluginRpcError) -> SendResult:
        if exc.code == plugin_rpc.ERR_AUTH_EXPIRED or exc.kind == "auth_expired":
            self._set_status("auth_expired", detail=str(exc), error_code="auth_expired")
            self._notify_auth_expired()
            return SendResult(
                outcome=SEND_NOT_SENT,
                retryable=False,
                error_code="auth_expired",
                error_text=cut(str(exc), 200),
            )
        if exc.code == plugin_rpc.ERR_RATE_LIMITED or exc.kind in ("rate_limited", "risk_control"):
            self._set_status("rate_limited", detail=str(exc), error_code="rate_limited")
            return SendResult(
                outcome=SEND_NOT_SENT,
                retryable=True,
                error_code="rate_limited",
                error_text=cut(str(exc), 200),
            )
        if exc.code == plugin_rpc.ERR_SEND_NOT_SENT or exc.sent == "no":
            error_code = str(exc.data.get("error_code", "") or exc.kind or "send_not_sent").strip()
            retryable = bool(exc.data.get("retryable", True)) and error_code not in NON_RETRYABLE_ERROR_CODES
            return SendResult(
                outcome=SEND_NOT_SENT,
                retryable=retryable,
                error_code=error_code,
                error_text=cut(str(exc), 200),
            )
        error_code = str(exc.data.get("error_code", "") or exc.kind or "send_uncertain").strip()
        return SendResult(
            outcome=SEND_UNCERTAIN,
            retryable=False,
            error_code=error_code,
            error_text=cut(str(exc), 200),
        )

    def send_typing(self, target: ChannelTarget, on: bool = True) -> bool:
        """Best-effort ``channel.typing`` pulse for plain-text channels declaring ``typing=True``."""
        if not self._capabilities.typing:
            return False
        with self._lock:
            if self._stopped:
                return False
        payload = {
            "target": self._target_payload(target),
            "on": bool(on),
        }
        try:
            resp = self._supervisor.call(
                self.plugin_id,
                "channel.typing",
                payload,
                timeout=DEFAULT_TYPING_TIMEOUT,
                is_write=False,
            )
            return bool(resp.get("ok", True)) if isinstance(resp, Mapping) else True
        except Exception as exc:  # noqa: BLE001 - typing indicator is strictly best-effort
            _LOG.debug("channel.typing failed channel=%s (%s)", self._channel_id, type(exc).__name__)
            return False

    def edit_message(self, target: ChannelTarget, message_id: str, text: str) -> SendResult:
        """Edit a previously sent message when the channel declares ``edit_message=True``."""
        if not self._capabilities.edit_message:
            return SendResult(
                outcome=SEND_NOT_SENT,
                retryable=False,
                error_code="unsupported",
                error_text="channel does not support edit_message",
            )
        mid = str(message_id or "").strip()
        if not mid:
            return SendResult(
                outcome=SEND_NOT_SENT,
                retryable=False,
                error_code="missing_message_id",
                error_text="message_id must not be empty",
            )
        with self._lock:
            if self._stopped:
                return SendResult(
                    outcome=SEND_NOT_SENT,
                    retryable=False,
                    error_code="channel_stopped",
                    error_text="channel adapter is stopped",
                )
        payload = {
            "target": self._target_payload(target),
            "message_id": mid,
            "text": str(text or ""),
        }
        return self._call_send_rpc("channel.edit", payload)

    def react(self, target: ChannelTarget, message_id: str, emoji: str) -> bool:
        """Best-effort ``channel.react`` call for channels declaring ``reactions=True``."""
        if not self._capabilities.reactions:
            return False
        raw_mid = self.raw_message_for(message_id)
        if not raw_mid or not str(emoji or "").strip():
            return False
        with self._lock:
            if self._stopped:
                return False
        payload = {"target": self._target_payload(target), "message_id": raw_mid, "emoji": str(emoji).strip()}
        try:
            resp = self._supervisor.call(self.plugin_id, "channel.react", payload, timeout=DEFAULT_TYPING_TIMEOUT, is_write=False)
            return bool(resp.get("ok", True)) if isinstance(resp, Mapping) else True
        except Exception as exc:  # noqa: BLE001 - reaction is strictly best-effort
            _LOG.debug("channel.react failed channel=%s emoji=%s (%s)", self._channel_id, emoji, type(exc).__name__)
            return False

    def unreact(self, target: ChannelTarget, message_id: str, emoji: str) -> bool:
        """Best-effort ``channel.unreact`` call for channels declaring ``reactions=True``."""
        if not self._capabilities.reactions:
            return False
        raw_mid = self.raw_message_for(message_id)
        if not raw_mid or not str(emoji or "").strip():
            return False
        with self._lock:
            if self._stopped:
                return False
        payload = {"target": self._target_payload(target), "message_id": raw_mid, "emoji": str(emoji).strip()}
        try:
            resp = self._supervisor.call(self.plugin_id, "channel.unreact", payload, timeout=DEFAULT_TYPING_TIMEOUT, is_write=False)
            return bool(resp.get("ok", True)) if isinstance(resp, Mapping) else True
        except Exception as exc:  # noqa: BLE001 - reaction cleanup is strictly best-effort
            _LOG.debug("channel.unreact failed channel=%s emoji=%s (%s)", self._channel_id, emoji, type(exc).__name__)
            return False
