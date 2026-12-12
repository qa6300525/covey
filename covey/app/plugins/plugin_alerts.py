"""Alerts a plugin sends the owner through the host: its background monitor's ``host.alert.send`` and ``host.alert.update``
(``contributes.background_monitor``, allowed by ``permissions.system_alerts``), and the supervisor's own about a plugin
(its login expired, it kept crashing).

With Feishu, an alert is a card in the owner's private chat (cards/system_alert.py) and its update redraws that card in place
(green once resolved), so a recovery sends nothing new. Without it the alert goes as a system notice to whatever channel
takes them (app/channels/plain_presenter.py ``deliver_system_notice``), where nothing can be redrawn: ``update`` answers
``unsupported`` and the plugin decides. The plugin list shows the plugin's own state either way (``plugin.status``,
app/plugins/supervisor.py).

Each alert is kept in ``<instance dir>/alerts.json`` by the plugin's idempotency key: the same key sends once, whatever the
plugin's restarts. It is written ``unsent`` before the message goes out (outside the file's lock) and ``sent`` after; one
left ``unsent`` (it failed, or the Bridge stopped during it) is never sent again here: the plugin may send a new alert. A
plugin sends at most MAX_PER_MINUTE new alerts a minute.
"""
from __future__ import annotations

import collections
import hashlib
import threading
import time
from typing import Any

from covey.app.plugins.supervisor import PLUGIN_TO_HOST_RPCS
from covey.cards import system_alert
from covey.core import plugin_manifest, plugin_rpc, plugin_store
from covey.core.file_lock import file_lock
from covey.core.state import ensure_private_dir, read_object, update_json

MAX_PER_MINUTE = 6
KEEP = 200  # Alerts kept in the file at most, the oldest dropped first.
LEVELS = ("error", "warning", "info")
UPDATE_LEVELS = ("resolved", *LEVELS)


def _text(params, key, limit, *, need=False) -> str:
    value = params.get(key, "")
    if not isinstance(value, str) or (need and not value.strip()):
        raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_INVALID_REQUEST, f"{key} 要是非空字符串")
    return value.strip()[:limit]


class PluginAlerts:
    """``handle`` answers a plugin's ``host.alert.*`` request; ``host_alert`` tells the owner what the supervisor saw."""

    def __init__(self, runtime, messenger, voice, paths: plugin_store.PluginPaths, ctx) -> None:
        self.runtime, self.messenger, self.voice, self.paths, self.ctx = runtime, messenger, voice, paths, ctx
        self.lock = threading.Lock()
        self.recent: dict[str, collections.deque] = {}

    @property
    def file(self):
        return self.paths.instance_dir / "alerts.json"

    def handle(self, plugin_id: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method not in PLUGIN_TO_HOST_RPCS:
            raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_METHOD_NOT_FOUND, f"host method not supported: {method}")
        if not self._allowed(plugin_id):
            raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_PERMISSION_DENIED,
                                            "插件没有声明 permissions.system_alerts，不能发告警")
        if not isinstance(params, dict):
            raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_INVALID_REQUEST, "参数要是对象")
        return self.send(plugin_id, params) if method == "host.alert.send" else self.update(plugin_id, params)

    def _allowed(self, plugin_id: str) -> bool:
        record = plugin_store.get_installed(self.paths, plugin_id)
        if not record or not record.get("enabled"):
            return False
        try:
            manifest = plugin_manifest.load_manifest(self.paths.plugin_version_dir(plugin_id, str(record["current_version"])))
        except (plugin_manifest.ManifestError, OSError, KeyError):
            return False
        return manifest.permissions.system_alerts

    def send(self, plugin_id: str, params: dict[str, Any]) -> dict[str, Any]:
        alert_id = _text(params, "alert_id", 64, need=True)
        level = params.get("level", "error")
        if level not in LEVELS:
            raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_INVALID_REQUEST, f"level 要是 {'/'.join(LEVELS)}")
        since = params.get("since", time.time())
        if isinstance(since, bool) or not isinstance(since, (int, float)):
            raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_INVALID_REQUEST, "since 要是秒数")
        key = _text(params, "idempotency_key", 128) or f"{alert_id}:{int(since)}"
        title = _text(params, "title", 40, need=True)
        summary, detail = _text(params, "summary", 200), _text(params, "detail", 400)
        delivery_id = hashlib.sha256(f"{plugin_id}\0{key}".encode("utf-8")).hexdigest()[:16]

        kept = read_object(self.file).get("alerts", {}).get(delivery_id)
        if isinstance(kept, dict) and kept.get("plugin_id") == plugin_id:
            return self._answer(delivery_id, kept)
        now = time.monotonic()
        with self.lock:
            times = self.recent.setdefault(plugin_id, collections.deque())
            while times and now - times[0] > 60:
                times.popleft()
            if len(times) >= MAX_PER_MINUTE:
                raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_RATE_LIMITED,
                                                f"告警太频繁（每分钟最多 {MAX_PER_MINUTE} 条新的）")
            times.append(now)
        entry = {"plugin_id": plugin_id, "alert_id": alert_id, "title": title, "level": level, "since": float(since),
                 "state": "unsent", "channel": "", "message_id": "", "at": time.time()}
        self._save(delivery_id, entry)  # The intent before the send: a second send of this key finds it.
        card = system_alert.alert_card(title, level, summary, float(since), detail)
        text = system_alert.alert_text(title, level, summary, float(since), detail)
        channel, sent, message_id = self._deliver(f"plugin-alert:{delivery_id}", text, card, delivery_id)
        entry.update(state="sent" if sent else "unsent", channel=channel, message_id=message_id)
        self._save(delivery_id, entry)
        self.runtime.log(f"plugin {plugin_id} alert {alert_id} {entry['state']} channel={channel or 'none'}")
        return self._answer(delivery_id, entry)

    def update(self, plugin_id: str, params: dict[str, Any]) -> dict[str, Any]:
        delivery_id = _text(params, "delivery_id", 32, need=True)
        level = params.get("level", "resolved")
        if level not in UPDATE_LEVELS:
            raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_INVALID_REQUEST, f"level 要是 {'/'.join(UPDATE_LEVELS)}")
        entry = read_object(self.file).get("alerts", {}).get(delivery_id)
        if not isinstance(entry, dict) or entry.get("plugin_id") != plugin_id:
            raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_INVALID_REQUEST, "没有这条告警")
        if entry.get("channel") != "feishu" or not entry.get("message_id") or self.messenger is None:
            return {"ok": False, "reason": "unsupported"}
        title = _text(params, "title", 40) or str(entry.get("title") or "")
        summary, detail = _text(params, "summary", 200), _text(params, "detail", 400)
        since = float(entry.get("since") or time.time())
        card = (system_alert.resolved_card(title, summary, since, time.time()) if level == "resolved"
                else system_alert.alert_card(title, level, summary, since, detail))
        from covey.feishu.messenger import CardWriteOp
        if not self.messenger.deliver_card(CardWriteOp.PATCH, self.ctx.profile, message_id=entry["message_id"], card=card):
            return {"ok": False, "reason": "not_updated"}
        entry.update(level=level, updated_at=time.time())
        self._save(delivery_id, entry)
        return {"ok": True, "delivery_id": delivery_id}

    def host_alert(self, plugin_id: str, kind: str, message: str) -> None:
        """What the supervisor saw of a plugin (``auth_expired``, ``circuit_open``), told the owner once in a while."""
        key = self.voice.safe_key(f"plugin-{kind}-{plugin_id}-{int(time.time() // 3600)}") if self.voice else ""
        self._deliver(f"plugin-{kind}:{plugin_id}", message, None, key)

    def _deliver(self, notice_key: str, text: str, card, key: str) -> tuple[str, bool, str]:
        """(channel, sent, card message id) of one alert: Feishu's card when Feishu takes it, else a system notice."""
        from covey.app.channels.plain_presenter import deliver_system_notice  # A layer above app/plugins: at call time.
        channel, plain_ok = deliver_system_notice(self.runtime, notice_key, text, key)
        if channel == "deduped":
            return "", True, ""
        if channel != "feishu":
            return ("" if channel == "none" else channel), plain_ok, ""
        chat = self.runtime.access.notify_chat()
        if not chat or self.messenger is None or self.voice is None:
            return "", False, ""
        cards: list[str] = []
        sent = self.messenger.send_message(self.ctx.profile, chat, text, self.voice.safe_key(key), voice=self.voice,
                                           card=card, on_card=cards.append)
        return "feishu", bool(sent), cards[0] if cards else ""

    def _save(self, delivery_id: str, entry: dict[str, Any]) -> None:
        ensure_private_dir(self.file.parent)

        def apply(data):
            alerts = data.get("alerts") if isinstance(data.get("alerts"), dict) else {}
            alerts[delivery_id] = dict(entry)
            while len(alerts) > KEEP:
                alerts.pop(next(iter(alerts)))
            return {**data, "alerts": alerts}

        with file_lock(self.file.with_name("alerts.lock")):
            update_json(self.file, apply)

    @staticmethod
    def _answer(delivery_id: str, entry: dict[str, Any]) -> dict[str, Any]:
        sent = entry.get("state") == "sent"
        return {"ok": sent, "sent": sent, "delivery_id": delivery_id, "channel": str(entry.get("channel") or ""),
                "supports_update": entry.get("channel") == "feishu" and bool(entry.get("message_id"))}
