"""Channel registry: adapter lifecycle, capability lookup, yield rules, and 3-minute push dedup."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import logging
import threading
import time

from covey.core.channels import (
    CanonicalInboundEvent,
    ChannelAdapter,
    ChannelCapabilities,
    ChannelStatus,
)
from covey.core.text import cut

_LOG = logging.getLogger(__name__)

PUSH_DEDUP_SECONDS = 180.0
PUSH_CACHE_LIMIT = 1024


@dataclass(frozen=True)
class _RegisteredChannel:
    adapter: ChannelAdapter
    priority: int


@dataclass(frozen=True)
class _YieldRule:
    winner_channel: str
    predicate: Callable[[CanonicalInboundEvent], bool]


class ChannelRegistry:
    """Thread-safe registry of enabled channel adapters, priority yield rules, and cross-channel push dedup."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._channels: dict[str, _RegisteredChannel] = {}
        self._yields: dict[str, list[_YieldRule]] = {}
        self._pushed: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._offline_summaries: dict[tuple[str, str], list[str]] = {}

    def register(self, adapter: ChannelAdapter, priority: int = 100) -> None:
        """Register or replace a channel adapter by its ``channel_id``."""
        cid = str(adapter.channel_id or "").strip()
        if not cid:
            raise ValueError("channel adapter must declare a non-empty channel_id")
        with self._lock:
            self._channels[cid] = _RegisteredChannel(adapter=adapter, priority=int(priority))

    def unregister(self, channel_id: str) -> ChannelAdapter | None:
        """Remove ``channel_id`` from the registry and clear all yield rules referencing it."""
        with self._lock:
            entry = self._channels.pop(channel_id, None)
            self._yields.pop(channel_id, None)
            for loser in list(self._yields):
                kept = [r for r in self._yields[loser] if r.winner_channel != channel_id]
                if kept:
                    self._yields[loser] = kept
                else:
                    self._yields.pop(loser, None)
            return entry.adapter if entry is not None else None

    def get(self, channel_id: str) -> ChannelAdapter | None:
        """Return the registered adapter for ``channel_id``, or None."""
        with self._lock:
            entry = self._channels.get(channel_id)
            return entry.adapter if entry is not None else None

    def list_channels(self) -> list[ChannelAdapter]:
        """Return registered adapters ordered by descending priority, then ``channel_id``."""
        with self._lock:
            entries = sorted(
                self._channels.values(),
                key=lambda item: (-item.priority, item.adapter.channel_id),
            )
            return [item.adapter for item in entries]

    def capabilities_of(self, channel_id: str) -> ChannelCapabilities | None:
        """Return declared capabilities of ``channel_id``, or None if unregistered."""
        adapter = self.get(channel_id)
        return adapter.capabilities if adapter is not None else None

    def status_snapshot(self) -> dict[str, ChannelStatus]:
        """Collect current ``ChannelStatus`` snapshots across all registered adapters."""
        adapters = self.list_channels()
        out: dict[str, ChannelStatus] = {}
        for adapter in adapters:
            try:
                out[adapter.channel_id] = adapter.status()
            except Exception as exc:  # noqa: BLE001 - isolate one adapter's status failure
                _LOG.warning("channel status failed channel=%s (%s)", adapter.channel_id, type(exc).__name__)
                out[adapter.channel_id] = ChannelStatus(
                    channel_id=adapter.channel_id,
                    state="error",
                    detail=cut(str(exc), 160),
                    error_code=type(exc).__name__,
                    updated_at=time.time(),
                )
        return out

    def start_all(self, on_inbound: Callable[[CanonicalInboundEvent], None]) -> list[str]:
        """Start every registered channel adapter, returning the list of started channel IDs."""
        started: list[str] = []
        for adapter in self.list_channels():
            try:
                adapter.start(on_inbound)
                started.append(adapter.channel_id)
            except Exception as exc:  # noqa: BLE001 - isolate one channel's startup failure
                _LOG.warning("channel start failed channel=%s (%s)", adapter.channel_id, type(exc).__name__)
        return started

    def stop_all(self) -> None:
        """Stop every registered channel adapter in reverse priority order."""
        for adapter in reversed(self.list_channels()):
            try:
                adapter.stop()
            except Exception as exc:  # noqa: BLE001 - continue stopping remaining channels
                _LOG.warning("channel stop failed channel=%s (%s)", adapter.channel_id, type(exc).__name__)

    def set_yield(
        self,
        loser_channel: str,
        winner_channel: str,
        predicate: Callable[[CanonicalInboundEvent], bool],
    ) -> None:
        """Configure ``loser_channel`` to yield to ``winner_channel`` when the winner is connected, for the events
        ``predicate`` says the winner also receives and acts on itself. There is no default: a rule without one would
        hand the winner every message of the loser, and those it never sees are lost."""
        if not loser_channel or not winner_channel or loser_channel == winner_channel:
            raise ValueError("yield rule requires two distinct channel IDs")
        with self._lock:
            rules = [r for r in self._yields.get(loser_channel, []) if r.winner_channel != winner_channel]
            rules.append(_YieldRule(winner_channel=winner_channel, predicate=predicate))
            self._yields[loser_channel] = rules

    def clear_yield(self, loser_channel: str, winner_channel: str = "") -> None:
        """Remove one or all yield rules configured for ``loser_channel``."""
        with self._lock:
            if not winner_channel:
                self._yields.pop(loser_channel, None)
                return
            rules = [r for r in self._yields.get(loser_channel, []) if r.winner_channel != winner_channel]
            if rules:
                self._yields[loser_channel] = rules
            else:
                self._yields.pop(loser_channel, None)

    def yields(self, channel_id: str, event: CanonicalInboundEvent | None = None) -> str:
        """Return the winning channel ID if ``channel_id`` should yield for ``event``, else ''.

        A connected winner (``status().ready``) whose rule's predicate takes ``event``. Explicit ``@bot`` mentions never
        yield so direct bot invocations stay handled by the official channel.
        """
        if event is not None and event.bot_mentioned:
            return ""
        with self._lock:
            rules = list(self._yields.get(channel_id, ()))
        for rule in rules:
            winner = self.get(rule.winner_channel)
            if winner is None:
                continue
            try:
                if not winner.status().ready:
                    continue
            except Exception as exc:  # noqa: BLE001 - treat unreadable winner status as not ready
                _LOG.warning("channel yield status failed channel=%s (%s)", rule.winner_channel, type(exc).__name__)
                continue
            if event is not None:
                try:
                    if not rule.predicate(event):
                        continue
                except Exception as exc:  # noqa: BLE001 - do not yield on predicate error
                    _LOG.warning("channel yield predicate failed winner=%s (%s)", rule.winner_channel, type(exc).__name__)
                    continue
            return rule.winner_channel
        return ""

    def _prune_pushes(self, now: float, window_seconds: float) -> None:
        cutoff = now - max(0.0, window_seconds)
        expired = [k for k, (ts, _cid) in self._pushed.items() if ts <= cutoff]
        for key in expired:
            self._pushed.pop(key, None)

    def pushed_lately(self, notice_key: str, window_seconds: float = PUSH_DEDUP_SECONDS) -> bool:
        """Whether ``notice_key`` was already pushed on any channel within ``window_seconds``."""
        key = str(notice_key or "").strip()
        if not key:
            return False
        now = time.monotonic()
        with self._lock:
            entry = self._pushed.get(key)
            if entry is None:
                return False
            if now - entry[0] < window_seconds:
                return True
            self._pushed.pop(key, None)
            return False

    def claim_push(
        self,
        notice_key: str,
        channel_id: str,
        window_seconds: float = PUSH_DEDUP_SECONDS,
    ) -> bool:
        """Atomically claim cross-channel push rights for ``notice_key`` within the 3-minute dedup window."""
        key = str(notice_key or "").strip()
        if not key:
            return True
        now = time.monotonic()
        with self._lock:
            self._prune_pushes(now, window_seconds)
            existing = self._pushed.get(key)
            if existing is not None and now - existing[0] < window_seconds:
                return False
            self._pushed[key] = (now, str(channel_id or ""))
            self._pushed.move_to_end(key)
            while len(self._pushed) > PUSH_CACHE_LIMIT:
                self._pushed.popitem(last=False)
            return True

    def preferred_notify_channel(self, preferred: Sequence[str] = ()) -> ChannelAdapter | None:
        """Pick the first connected channel matching ``preferred``, falling back to highest-priority ready channel."""
        checked: set[str] = set()
        for cid in preferred:
            if cid in checked:
                continue
            checked.add(cid)
            adapter = self.get(cid)
            if adapter is not None:
                try:
                    if adapter.status().ready:
                        return adapter
                except Exception as exc:  # noqa: BLE001 - skip unhealthy adapter
                    _LOG.warning("preferred notify probe failed channel=%s (%s)", cid, type(exc).__name__)
        for adapter in self.list_channels():
            if adapter.channel_id in checked:
                continue
            try:
                if adapter.status().ready:
                    return adapter
            except Exception as exc:  # noqa: BLE001 - skip unhealthy adapter
                _LOG.warning("fallback notify probe failed channel=%s (%s)", adapter.channel_id, type(exc).__name__)
        return None

    def note_offline_summary(self, channel_id: str, chat_id: str, summary: str) -> None:
        """Buffer an undelivered summary after a 24h reply-window expiry for the next user turn."""
        key = (str(channel_id or "").strip(), str(chat_id or "").strip())
        line = cut(str(summary or "").strip(), 160)
        if not key[0] or not key[1] or not line:
            return
        with self._lock:
            bucket = self._offline_summaries.setdefault(key, [])
            if line not in bucket:
                bucket.append(line)
                del bucket[:-8]

    def drain_offline_summaries(self, channel_id: str, chat_id: str) -> list[str]:
        """Return and clear buffered reply-window-expired summaries for ``(channel_id, chat_id)``."""
        key = (str(channel_id or "").strip(), str(chat_id or "").strip())
        with self._lock:
            return list(self._offline_summaries.pop(key, ()))
