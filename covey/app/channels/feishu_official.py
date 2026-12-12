"""First-class Feishu official bot channel adapter wrapping ``feishu/messenger.py`` with explicit SendResult."""
from __future__ import annotations

from collections.abc import Callable
import logging
import threading
import time
from typing import Any

from covey.core.channel_ids import FEISHU
from covey.core.channels import (
    CanonicalInboundEvent,
    ChannelCapabilities,
    ChannelStatus,
    ChannelTarget,
    FEISHU_OFFICIAL_CAPABILITIES,
    OutboundMessage,
    SEND_NOT_SENT,
    SEND_SENT,
    SEND_UNCERTAIN,
    SendResult,
)
from covey.core.message_ref import feishu_reply_id
from covey.core.text import cut
from covey.feishu import transport
from covey.feishu.messenger import DEFAULT_MESSAGE_FORMAT, Messenger, Voice

DEFAULT_VOICE = Voice(key_prefix="covey-channel", env_prefix="COVEY")
_LOG = logging.getLogger(__name__)


class FeishuOfficialChannel:
    """Built-in first-class Feishu bot adapter implementing ``ChannelAdapter`` plus Feishu rich traits.

    Wraps ``Messenger`` so callers get an explicit tri-state ``SendResult`` instead of reading
    thread-local failure state from ``feishu/transport.py``.
    """

    def __init__(
        self,
        messenger: Messenger,
        *,
        profile: str | None = None,
        voice: Voice | None = None,
        account_id: str = "",
        ingress: Any = None,
    ) -> None:
        self.messenger = messenger
        self.profile = profile
        self.voice = voice or DEFAULT_VOICE
        self.account_id = str(account_id or profile or "")
        self._ingress = ingress
        self._lock = threading.RLock()
        self._status = ChannelStatus(
            channel_id=FEISHU,
            state="stopped",
            account_id=self.account_id,
            updated_at=time.time(),
        )

    @property
    def channel_id(self) -> str:
        return FEISHU

    @property
    def capabilities(self) -> ChannelCapabilities:
        return FEISHU_OFFICIAL_CAPABILITIES

    def status(self) -> ChannelStatus:
        with self._lock:
            return self._status

    def _set_status(self, state: str, detail: str = "", error_code: str = "") -> None:
        with self._lock:
            self._status = ChannelStatus(
                channel_id=FEISHU,
                state=state,  # type: ignore[arg-type]
                account_id=self.account_id,
                detail=detail,
                error_code=error_code,
                updated_at=time.time(),
            )

    def start(self, on_inbound: Callable[[CanonicalInboundEvent], None]) -> None:
        """Start the Feishu official channel ingress if wired and mark the adapter connected."""
        self._set_status("starting")
        try:
            if self._ingress is not None:
                self._ingress.start(on_inbound)
        except Exception as exc:  # noqa: BLE001 - report startup error in ChannelStatus
            _LOG.warning("feishu channel start failed (%s)", type(exc).__name__)
            self._set_status("error", detail=cut(str(exc), 160), error_code=type(exc).__name__)
            raise
        self._set_status("connected")

    def stop(self) -> None:
        """Stop the Feishu official channel ingress and mark the adapter stopped."""
        try:
            if self._ingress is not None:
                self._ingress.stop()
        except Exception as exc:  # noqa: BLE001 - log stop failure without hiding cleanup
            _LOG.warning("feishu channel stop failed (%s)", type(exc).__name__)
            self._set_status("error", detail=cut(str(exc), 160), error_code=type(exc).__name__)
            return
        self._set_status("stopped")

    def _failure_result(self) -> SendResult:
        """Translate ``Messenger.last_outcome`` + ``transport.last_failure`` into explicit ``SendResult``."""
        failure = transport.last_failure()
        told = getattr(self.messenger, "last_outcome", None)
        how = told() if callable(told) else transport.UNCERTAIN
        if how == transport.NOT_SENT:
            mapped = SEND_NOT_SENT
        else:
            mapped = SEND_UNCERTAIN
        retryable = bool(getattr(failure, "retryable", False)) if mapped == SEND_NOT_SENT else False
        error_code = str(getattr(failure, "code", "") or getattr(failure, "category", "") or "")
        error_text = transport.reason(failure) if failure is not None else ""
        return SendResult(
            outcome=mapped,
            message_id="",
            retryable=retryable,
            error_code=error_code,
            error_text=error_text,
        )

    def send(self, target: ChannelTarget, ref: str, outbound: OutboundMessage) -> SendResult:
        """Send one idempotent Feishu message and return an explicit tri-state ``SendResult``."""
        key = str(ref or "").strip()
        if not key:
            return SendResult(
                outcome=SEND_NOT_SENT,
                retryable=False,
                error_code="missing_ref",
                error_text="idempotency ref must not be empty",
            )
        chat_id = str(target.chat_id or target.raw_peer_id or "").strip()
        reply_to = feishu_reply_id(outbound.reply_to or target.reply_to_message_id)
        if not chat_id and not reply_to:
            return SendResult(
                outcome=SEND_NOT_SENT,
                retryable=False,
                error_code="missing_target",
                error_text="chat_id or reply_to_message_id is required",
            )
        safe_key = self.voice.safe_key(key)
        transport.set_failure(None)
        sent_ids: list[str] = []
        try:
            if outbound.card is None and outbound.format == "plain" and not reply_to:
                mid = self.messenger.send_text(self.profile, chat_id, outbound.text, safe_key)
                if mid:
                    return SendResult(outcome=SEND_SENT, message_id=str(mid))
                return self._failure_result()
            ok = self.messenger.send_message(
                self.profile,
                chat_id,
                outbound.text,
                safe_key,
                reply_to_message_id=reply_to,
                voice=self.voice,
                card=outbound.card,
                on_sent=lambda mid: sent_ids.append(str(mid)) if mid else None,
            )
            if ok:
                return SendResult(outcome=SEND_SENT, message_id=sent_ids[-1] if sent_ids else "")
            return self._failure_result()
        except Exception as exc:  # noqa: BLE001 - never lose uncertain transport failure
            _LOG.warning("feishu channel send raised (%s)", type(exc).__name__)
            return SendResult(
                outcome=SEND_UNCERTAIN,
                retryable=False,
                error_code=type(exc).__name__,
                error_text=cut(str(exc), 160),
            )

    def deliver_card(self, op: Any, **kwargs: Any) -> Any:
        """Delegate unified card writes through ``Messenger.deliver_card``."""
        return self.messenger.deliver_card(op, self.profile, **kwargs)

    def publish_card(
        self,
        ctx: Any,
        chat_id: str,
        event_id: str,
        card: Any,
        source_message: str = "",
        **kwargs: Any,
    ) -> Any:
        """Delegate browse-card publishing through ``Messenger.publish_card``."""
        voice = kwargs.pop("voice", self.voice)
        return self.messenger.publish_card(
            ctx,
            chat_id,
            event_id,
            card,
            source_message=source_message,
            voice=voice,
            **kwargs,
        )

    def patch_or_tell(self, message_id: str, card: Any, **kwargs: Any) -> bool:
        """Delegate safe card patching with fallback notice through ``Messenger.patch_or_tell``."""
        voice = kwargs.pop("voice", self.voice)
        return self.messenger.patch_or_tell(self.profile, message_id, card, voice=voice, **kwargs)

    def cardkit(self, method: str, path: str, data: Any, **kwargs: Any) -> Any:
        """Delegate CardKit API calls through ``Messenger.cardkit``."""
        return self.messenger.cardkit(self.profile, method, path, data, **kwargs)

    def react(self, message_id: str, emoji: str) -> str:
        return self.messenger.react(self.profile, message_id, emoji)

    def unreact(self, message_id: str, reaction_id: str) -> bool:
        return self.messenger.unreact(self.profile, message_id, reaction_id)

    def reaction_ids(self, message_id: str, emoji: str) -> list[str] | None:
        return self.messenger.reaction_ids(self.profile, message_id, emoji)

    def pin(self, message_id: str) -> bool:
        return self.messenger.pin(self.profile, message_id)

    def unpin(self, message_id: str) -> bool:
        return self.messenger.unpin(self.profile, message_id)

    def recall(self, message_id: str) -> bool:
        return self.messenger.recall(self.profile, message_id)

    def preferred_format(self) -> str:
        return DEFAULT_MESSAGE_FORMAT
