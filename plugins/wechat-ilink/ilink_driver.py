"""WeChat iLink 3.0 plugin driver: auth state machine, polling loop, 24h window, media & ref cache.

Coordinates:
- Multi-step QR + 6-digit PIN + ``weixin110.qq.com`` external verification aligned with Covey's
  ``AuthFlowManager`` contract;
- Dynamic long-polling respecting server-advised ``longpolling_timeout_ms`` (10-60s) with paired
  ``notifystart`` / ``notifystop`` lifecycle signals;
- ``errcode == -14`` session replacement cleanup preserving up to 10 old tokens, dedup history,
  plugin config and ``ref_cache.sqlite``;
- 24-hour ``context_token`` window precheck and non-retryable ``ret == -2`` handling;
- Outbound single-element text/image/file splitting with deterministic ``client_id`` idempotency,
  in-flight singleflight coalescing, and 256-entry LRU cache;
- Inbound 16 MiB media decryption (up to 4 images, 40 MiB total), voice transcript ingestion,
  ``ref_cache.sqlite`` quote restoration, and 10-minute stranger cooldown.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any

LOG = logging.getLogger("wechat_ilink")

REPLY_WINDOW_SECONDS = 24 * 3600.0
STRANGER_COOLDOWN_SECONDS = 600.0
STRANGER_REPLY_TEXT = "这个机器人只为绑定它的人服务。"
MAX_SEEN_IDS = 200
MAX_OLD_TOKENS = 10
MAX_INBOUND_IMAGES = 4
MAX_INBOUND_TOTAL_BYTES = 40 * 1024 * 1024
MAX_INBOUND_FILES_KEPT = 200
SENT_REF_LRU_LIMIT = 256
TYPING_THROTTLE_SECONDS = 5.0
TYPING_TICKET_TTL_SECONDS = 30.0
QR_MAX_AGE_SECONDS = 300.0
QR_MAX_RENEWS = 3
PIN_MAX_ATTEMPTS = 5
_PIN_RE = re.compile(r"^\d{6}$")
_BACKOFF_SCHEDULE = (1.0, 2.0, 5.0, 10.0, 30.0)


@dataclass
class _AuthSession:
    session_id: str
    connection_id: str
    qrcode: str
    qr_url: str
    base_url: str
    started_at: float
    renewed: int = 0
    scanned: bool = False
    pin_required: bool = False
    pin_attempts_left: int = PIN_MAX_ATTEMPTS
    external_verify_url: str = ""


@dataclass
class _TypingState:
    ticket: str
    last_requested: float
    last_sent: float


@dataclass
class _InFlightSend:
    event: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] | None = None


def mask_account_display(user_id: str) -> str:
    """Render a masked human-readable WeChat account label from ``ilink_user_id``."""
    head = str(user_id or "").split("@", 1)[0].strip()
    if not head:
        return "微信账号"
    tail = head[-6:] if len(head) > 6 else head
    return f"微信用户（尾号 {tail}）"


def remember_old_token(old_tokens: list[str], token: str) -> list[str]:
    """Append ``token`` to deduplicated history list keeping at most ``MAX_OLD_TOKENS`` entries."""
    cleaned = str(token or "").strip()
    out = [t for t in old_tokens if isinstance(t, str) and t.strip() and t.strip() != cleaned]
    if cleaned:
        out.append(cleaned)
    return out[-MAX_OLD_TOKENS:]


def derive_client_id(ref: str, seq_idx: int) -> str:
    """Derive deterministic iLink ``client_id`` from ``ref`` and piece index."""
    cleaned = str(ref or "").strip()
    if not cleaned:
        return "covey-" + secrets.token_hex(12)
    digest = hashlib.sha256(f"{cleaned}#{seq_idx}".encode("utf-8")).digest()
    return "covey-" + digest[:12].hex()


def _safe_filename(name: str, fallback_ext: str) -> str:
    base = Path(str(name or "")).name.strip()
    cleaned = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", base).strip("._")
    if not cleaned:
        return f"media{fallback_ext}"
    if len(cleaned) > 80:
        stem = Path(cleaned).stem[:60] + "…"
        ext = Path(cleaned).suffix[:16]
        return f"{stem}{ext or fallback_ext}"
    return cleaned


class WeChatILinkDriver:
    """Stateful iLink 3.0 driver speaking Covey's subprocess plugin RPC protocol."""

    def __init__(
        self,
        *,
        data_dir: Path,
        plugin_version: str,
        client_mod: Any,
        crypto_mod: Any,
        text_mod: Any,
        ref_cache_mod: Any,
        notifier: Any,
    ):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.data_dir, 0o700)
        self.inbound_dir = self.data_dir / "inbound"
        self.inbound_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.inbound_dir, 0o700)
        self.state_path = self.data_dir / "state.json"

        self.plugin_version = str(plugin_version or "1.0.0")
        self.agent = f"Covey/{self.plugin_version}"
        self.client_mod = client_mod
        self.crypto_mod = crypto_mod
        self.text_mod = text_mod
        self.ref_cache = ref_cache_mod.RefCache(self.data_dir / "ref_cache.sqlite")
        self._notifier = notifier

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._poll_thread: threading.Thread | None = None

        # Config defaults (hot-updated via config.update).
        self.space_mode: str = "shared"
        self.send_typing_enabled: bool = True
        self.max_text_chars: int = text_mod.DEFAULT_MAX_TEXT
        self.receive_voice_transcript: bool = True

        # Non-secret runtime state persisted in state.json; token is sealed in host credentials.
        self._creds: Any | None = None
        self._old_tokens: list[str] = []
        self._cursor: str = ""
        self._context_token: str = ""
        self._context_updated_at: float = 0.0
        self._seen: list[str] = []
        self._last_bot_id: str = ""
        self._last_user_id: str = ""
        self._last_event_ts: float = 0.0
        self._longpoll_timeout: float = client_mod.DEFAULT_LONGPOLL_TIMEOUT_SECONDS
        self._connection_state: str = "disconnected"
        self._status_detail: str = "尚未绑定微信账号"

        self._active_client: Any | None = None
        self._poller_enabled: bool = True
        self._auth_sessions: dict[str, _AuthSession] = {}
        self._typing: _TypingState | None = None
        self._stranger_replied: dict[str, float] = {}
        self._sent_refs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._in_flight: dict[str, _InFlightSend] = {}

        self._load_state_file()

    def _emit_notification(self, method: str, params: dict[str, Any]) -> None:
        if self._notifier is None:
            return
        try:
            self._notifier.notify(method, params)
        except Exception as exc:  # noqa: BLE001 - isolate notification writer failures
            LOG.warning("emit notification %s failed: %s", method, exc)

    def _make_client(self, base_url: str, token: str = "") -> Any:
        return self.client_mod.ILinkClient(base_url=base_url, token=token, agent=self.agent)

    def _load_state_file(self) -> None:
        if not self.state_path.is_file():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            LOG.warning("failed reading wechat state.json, starting fresh: %s", exc)
            return
        if not isinstance(raw, dict):
            return
        self._cursor = str(raw.get("cursor") or "")
        self._context_token = str(raw.get("context_token") or "")
        raw_ctx_ts = raw.get("context_updated_at")
        self._context_updated_at = float(raw_ctx_ts) if isinstance(raw_ctx_ts, (int, float)) else 0.0
        seen = raw.get("seen")
        if isinstance(seen, list):
            self._seen = [str(item) for item in seen if isinstance(item, str) and item][-MAX_SEEN_IDS:]
        self._last_bot_id = str(raw.get("bot_id") or "")
        self._last_user_id = str(raw.get("user_id") or "")
        raw_ev = raw.get("last_event_ts")
        self._last_event_ts = float(raw_ev) if isinstance(raw_ev, (int, float)) else 0.0

    def _save_state_locked(self) -> None:
        """Atomically persist non-secret runtime state (never writes ``bot_token`` or ``old_tokens``)."""
        payload = {
            "schema_version": 1,
            "cursor": self._cursor,
            "context_token": self._context_token,
            "context_updated_at": self._context_updated_at,
            "seen": self._seen[-MAX_SEEN_IDS:],
            "bot_id": self._creds.bot_id if self._creds is not None else self._last_bot_id,
            "user_id": self._creds.user_id if self._creds is not None else self._last_user_id,
            "last_event_ts": self._last_event_ts,
        }
        tmp_path = self.state_path.with_name(f".state.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        try:
            fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            os.replace(tmp_path, self.state_path)
        except OSError as exc:
            LOG.warning("failed saving wechat state.json: %s", exc)
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _apply_config_locked(self, cfg: dict[str, Any]) -> None:
        if not isinstance(cfg, dict):
            return
        mode = str(cfg.get("space_mode") or "shared").strip().lower()
        self.space_mode = "isolated" if mode == "isolated" else "shared"
        if isinstance(cfg.get("send_typing"), bool):
            self.send_typing_enabled = cfg["send_typing"]
        raw_max = cfg.get("max_text_chars")
        if isinstance(raw_max, int) and not isinstance(raw_max, bool):
            self.max_text_chars = max(1000, min(4000, raw_max))
        if isinstance(cfg.get("receive_voice_transcript"), bool):
            self.receive_voice_transcript = cfg["receive_voice_transcript"]

    def _apply_credentials_dict_locked(self, creds_dict: dict[str, Any]) -> bool:
        if not isinstance(creds_dict, dict):
            return False
        raw_old = creds_dict.get("old_tokens")
        if isinstance(raw_old, list):
            for tok in raw_old:
                self._old_tokens = remember_old_token(self._old_tokens, str(tok or ""))
        token = str(creds_dict.get("bot_token") or "").strip()
        bot_id = str(creds_dict.get("bot_id") or "").strip()
        user_id = str(creds_dict.get("user_id") or "").strip()
        raw_base = str(creds_dict.get("base_url") or "").strip()
        if not (token and bot_id and user_id and raw_base):
            return False
        try:
            valid_base = self.client_mod.validate_base_url(raw_base)
        except self.client_mod.ILinkError as exc:
            LOG.warning("ignoring invalid stored base_url: %s", exc)
            return False
        prev_bot = self._creds.bot_id if self._creds is not None else self._last_bot_id
        prev_user = self._creds.user_id if self._creds is not None else self._last_user_id
        if self._creds is not None and self._creds.token != token:
            self._old_tokens = remember_old_token(self._old_tokens, self._creds.token)
        if (prev_bot and prev_bot != bot_id) or (prev_user and prev_user != user_id):
            self._cursor = ""
            self._context_token = ""
            self._context_updated_at = 0.0
            self._typing = None
        self._creds = self.client_mod.Credentials(token=token, bot_id=bot_id, user_id=user_id, base_url=valid_base)
        self._last_bot_id = bot_id
        self._last_user_id = user_id
        self._save_state_locked()
        return True

    def initialize(self, params: dict[str, Any], start_poller: bool = True) -> dict[str, Any]:
        """Handle mandatory ``initialize`` RPC handshake."""
        with self._lock:
            self._apply_config_locked(params.get("config") or {})
            connections = params.get("connections")
            signed_in = False
            if isinstance(connections, dict):
                for conn in connections.values():
                    if not isinstance(conn, dict):
                        continue
                    creds_map = conn.get("credentials")
                    if isinstance(creds_map, dict):
                        raw_old = creds_map.get("old_tokens")
                        if isinstance(raw_old, list):
                            for tok in raw_old:
                                self._old_tokens = remember_old_token(self._old_tokens, str(tok or ""))
                        if conn.get("auth_state") == "signed_in" and self._apply_credentials_dict_locked(creds_map):
                            signed_in = True
                            break
                        expired_tok = str(creds_map.get("bot_token") or "").strip()
                        if expired_tok:
                            self._old_tokens = remember_old_token(self._old_tokens, expired_tok)
            auth_state = "signed_in" if signed_in else "signed_out"
            self._connection_state = "starting" if signed_in else "disconnected"
            self._status_detail = "正在连接微信 iLink 服务" if signed_in else "尚未绑定微信账号"
            self._poller_enabled = bool(start_poller)
            if self._poller_enabled:
                self._ensure_poller_locked()
        if signed_in:
            self._wake_event.set()
        return {
            "ok": True,
            "version": self.plugin_version,
            "auth_state": auth_state,
        }

    def _ensure_poller_locked(self) -> None:
        if not self._poller_enabled:
            return
        if self._poll_thread is not None and self._poll_thread.is_alive():
            return
        self._stop_event.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, name="wechat-ilink-poll", daemon=True)
        self._poll_thread.start()

    def handle_config_update(self, params: dict[str, Any]) -> None:
        with self._lock:
            self._apply_config_locked(params.get("config") or {})

    def handle_connection_resumed(self, params: dict[str, Any]) -> None:
        with self._lock:
            creds_map = params.get("credentials")
            if isinstance(creds_map, dict) and self._apply_credentials_dict_locked(creds_map):
                self._connection_state = "starting"
                self._status_detail = "已获取新凭据，正在恢复连接"
                self._ensure_poller_locked()
        self._wake_event.set()

    def settings_check(self, params: dict[str, Any]) -> dict[str, Any]:
        cfg = params.get("config") if isinstance(params.get("config"), dict) else {}
        mode = str(cfg.get("space_mode", self.space_mode) or "shared").strip().lower()
        if mode not in ("shared", "isolated"):
            return {"ok": False, "message": "对话空间归属仅支持 shared 或 isolated"}
        max_chars = cfg.get("max_text_chars", self.max_text_chars)
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not (1000 <= max_chars <= 4000):
            return {"ok": False, "message": "单条消息分片字数上限须在 1000..4000 之间"}
        with self._lock:
            creds = self._creds
        if creds is not None:
            try:
                self.client_mod.validate_base_url(creds.base_url)
            except self.client_mod.ILinkError as exc:
                return {"ok": False, "message": str(exc)}
        return {"ok": True, "message": "配置校验通过"}

    def connector_status(self) -> dict[str, Any]:
        with self._lock:
            creds = self._creds
            window_left = self._reply_window_remaining_locked()
            return {
                "state": self._connection_state,
                "auth_state": "signed_in" if creds is not None else "signed_out",
                "account_id": creds.user_id if creds is not None else "",
                "display_name": mask_account_display(creds.user_id) if creds is not None else "",
                "detail": self._status_detail,
                "space_mode": self.space_mode,
                "reply_window_seconds_left": int(window_left),
                "last_event_ts": self._last_event_ts,
            }

    # --- Multi-step authentication (QR -> scanned -> PIN / external_verify -> confirmed) ---

    def _collect_local_tokens_locked(self) -> list[str]:
        tokens = list(self._old_tokens)
        if self._creds is not None:
            tokens = remember_old_token(tokens, self._creds.token)
        return tokens[-MAX_OLD_TOKENS:]

    def auth_start(self, params: dict[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("session_id") or "").strip() or f"wx-{secrets.token_hex(6)}"
        connection_id = str(params.get("connection_id") or "wechat_ilink:default").strip()
        with self._lock:
            local_tokens = self._collect_local_tokens_locked()
        client = self._make_client(self.client_mod.AUTH_ORIGIN, "")
        qr = client.begin_qr(local_tokens)
        session = _AuthSession(
            session_id=session_id,
            connection_id=connection_id,
            qrcode=qr.qrcode,
            qr_url=qr.content,
            base_url=self.client_mod.AUTH_ORIGIN,
            started_at=time.monotonic(),
        )
        with self._lock:
            self._auth_sessions[session_id] = session
        return {
            "step": "qr",
            "step_id": "qr",
            "qr_url": qr.content,
            "poll_interval_ms": 2000,
            "expires_in_seconds": int(QR_MAX_AGE_SECONDS),
            "title": "微信扫码绑定 1v1 机器人",
            "prompt": "请用微信扫描二维码并确认绑定",
        }

    def auth_poll(self, params: dict[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("session_id") or "").strip()
        with self._lock:
            session = self._auth_sessions.get(session_id)
        if session is None:
            return {"step": "expired", "error": "登录会话不存在或已过期，请重新扫码"}
        if (time.monotonic() - session.started_at) >= QR_MAX_AGE_SECONDS:
            with self._lock:
                self._auth_sessions.pop(session_id, None)
            return {"step": "expired", "error": "二维码已超过 5 分钟总有效期，请重新发起登录"}

        if bool(params.get("refresh_qr")):
            return self._renew_qr_session(session)

        client = self._make_client(session.base_url, "")
        try:
            status = client.poll_qr(session.qrcode, verify_code="", base_url=session.base_url)
        except self.client_mod.ILinkError as exc:
            if exc.retryable:
                return self._current_auth_view(session)
            with self._lock:
                self._auth_sessions.pop(session_id, None)
            return {"step": "failed", "error": str(exc)}
        return self._transition_auth_status(session, status, from_pin=False)

    def auth_submit(self, params: dict[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("session_id") or "").strip()
        values = params.get("values") if isinstance(params.get("values"), dict) else {}
        with self._lock:
            session = self._auth_sessions.get(session_id)
        if session is None:
            return {"step": "expired", "error": "登录会话不存在或已过期，请重新扫码"}
        if (time.monotonic() - session.started_at) >= QR_MAX_AGE_SECONDS:
            with self._lock:
                self._auth_sessions.pop(session_id, None)
            return {"step": "expired", "error": "登录已超时，请重新扫码"}

        # External verify confirmation falls back to a fresh status poll.
        if session.external_verify_url and not session.pin_required:
            client = self._make_client(session.base_url, "")
            status = client.poll_qr(session.qrcode, verify_code="", base_url=session.base_url)
            return self._transition_auth_status(session, status, from_pin=False)

        pin_raw = ""
        for key in ("pin", "code", "verify_code"):
            if key in values and values[key] is not None:
                pin_raw = str(values[key]).strip()
                break
        if not _PIN_RE.fullmatch(pin_raw):
            return {
                "step": "pin",
                "step_id": "pin",
                "input_mode": "numeric",
                "min_length": 6,
                "max_length": 6,
                "attempts_left": session.pin_attempts_left,
                "title": "输入 6 位安全 PIN 码",
                "prompt": "请输入手机微信上显示的 6 位数字验证码",
                "error": "请输入 6 位纯数字验证码",
            }

        client = self._make_client(session.base_url, "")
        try:
            status = client.poll_qr(session.qrcode, verify_code=pin_raw, base_url=session.base_url)
        except self.client_mod.ILinkError as exc:
            if exc.retryable:
                return {
                    "step": "pin",
                    "step_id": "pin",
                    "input_mode": "numeric",
                    "min_length": 6,
                    "max_length": 6,
                    "attempts_left": session.pin_attempts_left,
                    "error": "网络暂时波动，请重新提交验证码",
                }
            with self._lock:
                self._auth_sessions.pop(session_id, None)
            return {"step": "failed", "error": str(exc)}
        return self._transition_auth_status(session, status, from_pin=True)

    def auth_cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("session_id") or "").strip()
        with self._lock:
            self._auth_sessions.pop(session_id, None)
        return {"ok": True}

    def auth_logout(self, _params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            client = self._active_client
            self._auth_sessions.clear()
        if client is not None:
            try:
                client.notify_stop()
            except self.client_mod.ILinkError as exc:
                LOG.warning("notifystop during logout failed: %s", exc)
        self._unbind_session(expected_token="", notify_auth_expired=False, reason="已退出微信登录")
        self._wake_event.set()
        return {"ok": True}

    def _renew_qr_session(self, session: _AuthSession) -> dict[str, Any]:
        if session.renewed >= QR_MAX_RENEWS:
            with self._lock:
                self._auth_sessions.pop(session.session_id, None)
            return {"step": "expired", "error": "二维码连续刷新已达上限（最多 3 次），请重新发起登录"}
        with self._lock:
            local_tokens = self._collect_local_tokens_locked()
        client = self._make_client(self.client_mod.AUTH_ORIGIN, "")
        qr = client.begin_qr(local_tokens)
        session.qrcode = qr.qrcode
        session.qr_url = qr.content
        session.base_url = self.client_mod.AUTH_ORIGIN
        session.renewed += 1
        session.scanned = False
        session.pin_required = False
        session.external_verify_url = ""
        remaining = max(10, int(QR_MAX_AGE_SECONDS - (time.monotonic() - session.started_at)))
        return {
            "step": "qr",
            "step_id": "qr",
            "qr_url": qr.content,
            "poll_interval_ms": 2000,
            "expires_in_seconds": remaining,
            "title": "微信扫码绑定 1v1 机器人",
            "prompt": "二维码已自动刷新，请使用微信扫码",
        }

    def _current_auth_view(self, session: _AuthSession) -> dict[str, Any]:
        remaining = max(10, int(QR_MAX_AGE_SECONDS - (time.monotonic() - session.started_at)))
        if session.external_verify_url:
            return {
                "step": "external_verify",
                "step_id": "external_verify",
                "action_url": session.external_verify_url,
                "poll_interval_ms": 2500,
                "expires_in_seconds": remaining,
                "title": "完成微信实名安全验证",
                "instructions": "请打开腾讯官方验证页面完成安全确认，随后等待系统自动同步或点击继续。",
            }
        if session.pin_required:
            return {
                "step": "pin",
                "step_id": "pin",
                "input_mode": "numeric",
                "min_length": 6,
                "max_length": 6,
                "attempts_left": session.pin_attempts_left,
                "poll_interval_ms": 2000,
                "expires_in_seconds": remaining,
                "title": "输入 6 位安全 PIN 码",
                "prompt": "请输入手机微信上显示的 6 位数字验证码",
            }
        if session.scanned:
            return {
                "step": "scanned",
                "step_id": "scanned",
                "poll_interval_ms": 2000,
                "expires_in_seconds": remaining,
                "prompt": "已扫码，请在手机微信上确认绑定",
            }
        return {
            "step": "qr",
            "step_id": "qr",
            "qr_url": session.qr_url,
            "poll_interval_ms": 2000,
            "expires_in_seconds": remaining,
            "title": "微信扫码绑定 1v1 机器人",
            "prompt": "请用微信扫描二维码并确认绑定",
        }

    def _transition_auth_status(self, session: _AuthSession, status: Any, from_pin: bool) -> dict[str, Any]:
        st = status.state
        if st == self.client_mod.QR_WAIT:
            return self._current_auth_view(session)
        if st == self.client_mod.QR_SCANNED:
            session.scanned = True
            return self._current_auth_view(session)
        if st == self.client_mod.QR_REDIRECT:
            session.base_url = status.redirect_base
            return self._current_auth_view(session)
        if st == self.client_mod.QR_EXPIRED:
            return self._renew_qr_session(session)
        if st == self.client_mod.QR_EXTERNAL_VERIFY:
            session.external_verify_url = status.verify_url
            return self._current_auth_view(session)
        if st == self.client_mod.QR_NEED_CODE:
            session.pin_required = True
            err_msg = ""
            if from_pin:
                session.pin_attempts_left = max(1, session.pin_attempts_left - 1)
                err_msg = "验证码不正确，请核对手机微信显示的数字后重输"
            view = self._current_auth_view(session)
            if err_msg:
                view["error"] = err_msg
            return view
        if st == self.client_mod.QR_CODE_BLOCKED:
            with self._lock:
                self._auth_sessions.pop(session.session_id, None)
            return {
                "step": "failed",
                "error": "verify_code_blocked: 验证码输错次数过多已被锁定，请稍后重新扫码",
            }
        if st == self.client_mod.QR_BOUND_ALREADY:
            with self._lock:
                self._auth_sessions.pop(session.session_id, None)
            return {
                "step": "failed",
                "error": "该微信已绑定过此机器人，请先在微信端删除原有绑定后再重新扫码",
            }
        if st == self.client_mod.QR_CONFIRMED and status.credentials is not None:
            creds = status.credentials
            with self._lock:
                self._auth_sessions.pop(session.session_id, None)
                if self._creds is not None and self._creds.token != creds.token:
                    self._old_tokens = remember_old_token(self._old_tokens, self._creds.token)
                creds_payload = {
                    "bot_token": creds.token,
                    "bot_id": creds.bot_id,
                    "user_id": creds.user_id,
                    "base_url": creds.base_url,
                    "old_tokens": list(self._old_tokens),
                }
                self._apply_credentials_dict_locked(creds_payload)
                self._connection_state = "starting"
                self._status_detail = "扫码绑定完成，正在建立长轮询"
                self._ensure_poller_locked()
            self._wake_event.set()
            return {
                "step": "succeeded",
                "account_id": creds.user_id,
                "display_name": mask_account_display(creds.user_id),
                "credentials": creds_payload,
            }
        return {"step": "failed", "error": f"微信返回未知授权状态: {st}"}

    # --- Long-polling loop & -14 session replacement cleanup ---

    def _unbind_session(self, expected_token: str, notify_auth_expired: bool, reason: str) -> bool:
        with self._lock:
            if self._creds is None:
                return False
            if expected_token and self._creds.token != expected_token:
                return False
            self._old_tokens = remember_old_token(self._old_tokens, self._creds.token)
            self._creds = None
            self._cursor = ""
            self._context_token = ""
            self._context_updated_at = 0.0
            self._typing = None
            self._connection_state = "auth_expired" if notify_auth_expired else "disconnected"
            self._status_detail = reason
            self._save_state_locked()
        if notify_auth_expired:
            self._emit_notification(
                "channel.status",
                {
                    "state": "needs_auth",
                    "error_code": "auth_expired",
                    "detail": reason,
                },
            )
        else:
            self._emit_notification("channel.status", {"state": "disconnected", "detail": reason})
        return True

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                creds = self._creds
            if creds is None:
                self._wake_event.wait(timeout=1.0)
                self._wake_event.clear()
                continue
            self._serve_bound(creds)

    def _serve_bound(self, creds: Any) -> None:
        client = self._make_client(creds.base_url, creds.token)
        with self._lock:
            self._active_client = client
            self._longpoll_timeout = self.client_mod.DEFAULT_LONGPOLL_TIMEOUT_SECONDS
        try:
            client.notify_start()
        except self.client_mod.ILinkError as exc:
            LOG.warning("wechat notifystart failed: %s", exc)
        with self._lock:
            self._connection_state = "connected"
            self._status_detail = f"已连接（{mask_account_display(creds.user_id)}）"
        self._emit_notification(
            "channel.status",
            {"state": "connected", "account_id": creds.user_id, "detail": self._status_detail},
        )

        failures = 0
        try:
            while not self._stop_event.is_set():
                with self._lock:
                    if self._creds is None or self._creds.token != creds.token:
                        return
                    cursor = self._cursor
                    timeout_sec = self._longpoll_timeout
                try:
                    batch = client.get_updates(cursor, timeout_seconds=timeout_sec)
                except self.client_mod.ILinkError as exc:
                    if self._stop_event.is_set():
                        return
                    if exc.code == self.client_mod.CODE_REPLACED:
                        self._unbind_session(
                            expected_token=creds.token,
                            notify_auth_expired=True,
                            reason="errcode -14: 微信登录态已在别处重绑或被取消，请重新扫码（配置与话题已保留）",
                        )
                        return
                    with self._lock:
                        self._connection_state = "error"
                        self._status_detail = f"长轮询异常，自动重试中: {exc}"
                    self._emit_notification(
                        "channel.status",
                        {"state": "disconnected", "error_code": exc.code, "detail": str(exc)},
                    )
                    wait = _BACKOFF_SCHEDULE[min(failures, len(_BACKOFF_SCHEDULE) - 1)]
                    failures += 1
                    self._stop_event.wait(timeout=wait)
                    continue

                if failures > 0:
                    failures = 0
                    with self._lock:
                        self._connection_state = "connected"
                        self._status_detail = f"已连接（{mask_account_display(creds.user_id)}）"
                    self._emit_notification(
                        "channel.status",
                        {"state": "connected", "account_id": creds.user_id, "detail": self._status_detail},
                    )

                with self._lock:
                    self._longpoll_timeout = batch.next_timeout_seconds

                for msg in batch.messages:
                    self.handle_inbound_message(client, creds, msg)

                # Advance cursor only after all messages in the batch are handled.
                with self._lock:
                    if self._creds is not None and self._creds.token == creds.token and batch.cursor != self._cursor:
                        self._cursor = batch.cursor
                        self._save_state_locked()
        finally:
            with self._lock:
                if self._active_client is client:
                    self._active_client = None
            if self._stop_event.is_set():
                try:
                    client.notify_stop()
                except self.client_mod.ILinkError as exc:
                    LOG.warning("wechat notifystop on shutdown failed: %s", exc)

    # --- Inbound message handling, media decryption, quote restoration, stranger cooldown ---

    def _prune_inbound_files(self) -> None:
        try:
            files = sorted(
                (p for p in self.inbound_dir.iterdir() if p.is_file()),
                key=lambda p: p.stat().st_mtime,
            )
            excess = len(files) - MAX_INBOUND_FILES_KEPT
            for path in files[: max(0, excess)]:
                path.unlink(missing_ok=True)
        except OSError as exc:
            LOG.debug("prune inbound media dir skipped: %s", exc)

    def _save_inbound_blob(self, data: bytes, prefix: str, file_name: str) -> tuple[str, str, str]:
        mime, ext = self.client_mod.guess_mime_and_ext(data, file_name)
        safe = _safe_filename(file_name, ext)
        stamp = int(time.time() * 1000)
        target = self.inbound_dir / f"{stamp}_{prefix}_{secrets.token_hex(4)}_{safe}"
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        self._prune_inbound_files()
        return str(target.resolve()), safe, mime

    def _download_inbound_media(self, client: Any, msg: Any) -> tuple[list[dict[str, Any]], list[str]]:
        attachments: list[dict[str, Any]] = []
        unsupported: list[str] = []
        image_count = 0
        total_bytes = 0

        for md in msg.media:
            if md.kind == "image":
                if image_count >= MAX_INBOUND_IMAGES:
                    if "更多的图片" not in unsupported:
                        unsupported.append("更多的图片")
                    continue
                try:
                    blob = client.download_media(md, self.crypto_mod)
                except Exception as exc:  # noqa: BLE001 - isolate media download/decrypt failure
                    LOG.warning("inbound image download/decrypt failed: %s", exc)
                    unsupported.append("一张没下载下来的图片")
                    continue
                if total_bytes + len(blob) > MAX_INBOUND_TOTAL_BYTES:
                    unsupported.append("超出 40 MiB 总量限制的图片")
                    continue
                total_bytes += len(blob)
                image_count += 1
                path, name, mime = self._save_inbound_blob(blob, "img", md.file_name or f"image_{image_count}.png")
                attachments.append({"kind": "image", "path": path, "name": name, "mime": mime, "size": len(blob)})
            elif md.kind == "file":
                if md.size > self.client_mod.MAX_MEDIA_BYTES:
                    label = f"超大文件「{md.file_name}」" if md.file_name else "一个超大文件"
                    unsupported.append(label)
                    continue
                try:
                    blob = client.download_media(md, self.crypto_mod)
                except Exception as exc:  # noqa: BLE001 - isolate file download/decrypt failure
                    LOG.warning("inbound file download/decrypt failed: %s", exc)
                    label = f"文件「{md.file_name}」" if md.file_name else "一个文件"
                    unsupported.append(label)
                    continue
                if total_bytes + len(blob) > MAX_INBOUND_TOTAL_BYTES:
                    unsupported.append("超出 40 MiB 总量限制的文件")
                    continue
                total_bytes += len(blob)
                path, name, mime = self._save_inbound_blob(blob, "file", md.file_name or "attachment.bin")
                attachments.append({"kind": "file", "path": path, "name": name, "mime": mime, "size": len(blob)})
            elif md.kind == "voice":
                if not (self.receive_voice_transcript and msg.voice_text.strip()):
                    unsupported.append("一段没有转写的语音")
            elif md.kind == "video":
                unsupported.append("一段视频")

        return attachments, list(dict.fromkeys(unsupported))

    def _reply_stranger(self, client: Any, msg: Any) -> bool:
        now = time.monotonic()
        with self._lock:
            last = self._stranger_replied.get(msg.from_user_id)
            if last is not None and (now - last) < STRANGER_COOLDOWN_SECONDS:
                return False
            self._stranger_replied[msg.from_user_id] = now
            expired = [who for who, ts in self._stranger_replied.items() if (now - ts) >= STRANGER_COOLDOWN_SECONDS]
            for who in expired:
                self._stranger_replied.pop(who, None)
        try:
            client.send_text(
                msg.from_user_id,
                msg.context_token,
                derive_client_id(f"stranger:{msg.msg_id}", 0),
                STRANGER_REPLY_TEXT,
            )
            return True
        except self.client_mod.ILinkError as exc:
            LOG.warning("stranger cooldown reply failed: %s", exc)
            return False

    def handle_inbound_message(self, client: Any, creds: Any, msg: Any) -> dict[str, Any] | None:
        """Process one decoded iLink message: dedup, owner gate, media decrypt, ref restore, emit."""
        is_bound_user = msg.from_user_id == creds.user_id
        with self._lock:
            if msg.msg_id in self._seen:
                return None
            self._seen.append(msg.msg_id)
            if len(self._seen) > MAX_SEEN_IDS:
                self._seen = self._seen[-MAX_SEEN_IDS:]
            self._last_event_ts = time.time()
            if is_bound_user:
                self._context_token = msg.context_token
                self._context_updated_at = time.time()
            self._save_state_locked()
            space_mode = self.space_mode
            use_voice = self.receive_voice_transcript

        if not is_bound_user:
            self._reply_stranger(client, msg)
            return None

        text_parts: list[str] = []
        if msg.text.strip():
            text_parts.append(msg.text.strip())
        if use_voice and msg.voice_text.strip():
            text_parts.append(msg.voice_text.strip())
        combined_text = "\n".join(text_parts).strip()

        attachments, unsupported = self._download_inbound_media(client, msg)
        restored_quote, _topic_tag = self.ref_cache.restore_quote(msg.quote, msg.ref_ids)

        if not (combined_text or attachments or restored_quote or unsupported):
            return None

        if combined_text:
            self.ref_cache.record(
                msg_id=msg.raw_msg_id or msg.msg_id,
                svr_id=msg.svr_id,
                client_id=msg.client_id,
                direction="in",
                text=combined_text,
            )

        payload = {
            "account_id": creds.user_id,
            "raw_actor_id": msg.from_user_id,
            "raw_peer_id": msg.from_user_id,
            "raw_message_id": msg.msg_id,
            "event_id": msg.msg_id,
            "chat_type": "p2p",
            "text": combined_text,
            "quoted_text": restored_quote,
            "reply_to_message_id": msg.ref_ids[0] if msg.ref_ids else "",
            "attachments": attachments,
            "unsupported_media": unsupported,
            "space_mode": space_mode,
            "timestamp": float(msg.create_time_ms) / 1000.0 if msg.create_time_ms else time.time(),
        }
        self._emit_notification("channel.receive", payload)
        return payload

    # --- Outbound send (24h window precheck, single-element splitting, singleflight + 256 LRU) ---

    def _reply_window_remaining_locked(self, now: float | None = None) -> float:
        if not self._context_token or self._context_updated_at <= 0:
            return 0.0
        current = time.time() if now is None else now
        return max(0.0, REPLY_WINDOW_SECONDS - (current - self._context_updated_at))

    def channel_send(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle ``channel.send`` RPC with singleflight coalescing and 256-entry LRU."""
        ref = str(params.get("ref") or "").strip()
        if not ref:
            return {
                "outcome": "NOT_SENT",
                "retryable": False,
                "error_code": "missing_ref",
                "error_text": "channel.send requires a non-empty ref",
            }
        with self._lock:
            cached = self._sent_refs.get(ref)
            if cached is not None:
                self._sent_refs.move_to_end(ref)
                return dict(cached)
            flight = self._in_flight.get(ref)
            if flight is None:
                flight = _InFlightSend()
                self._in_flight[ref] = flight
                is_leader = True
            else:
                is_leader = False

        if not is_leader:
            flight.event.wait()
            if flight.result is not None:
                return dict(flight.result)
            return {"outcome": "UNCERTAIN", "retryable": False, "error_code": "coalesce_aborted"}

        result: dict[str, Any] = {"outcome": "UNCERTAIN", "retryable": False, "error_code": "send_aborted"}
        try:
            result = self._execute_send(ref, params)
        finally:
            flight.result = result
            with self._lock:
                self._in_flight.pop(ref, None)
                if result.get("outcome") == "SENT":
                    self._sent_refs[ref] = dict(result)
                    self._sent_refs.move_to_end(ref)
                    while len(self._sent_refs) > SENT_REF_LRU_LIMIT:
                        self._sent_refs.popitem(last=False)
            flight.event.set()
        return result

    def _execute_send(self, ref: str, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            creds = self._creds
            context_token = self._context_token
            window_left = self._reply_window_remaining_locked()
            max_chars = self.max_text_chars
            client = self._active_client

        if creds is None:
            return {
                "outcome": "NOT_SENT",
                "retryable": False,
                "error_code": "auth_expired",
                "error_text": "微信机器人尚未绑定或登录态已失效",
            }
        if not context_token or window_left <= 0:
            return {
                "outcome": "NOT_SENT",
                "retryable": False,
                "error_code": "reply_window_expired",
                "error_text": "已超出微信 24 小时回复窗口，等用户下次发来微信消息后继续",
            }
        if client is None:
            client = self._make_client(creds.base_url, creds.token)

        raw_text = str(params.get("text") or "").strip()
        attachments = params.get("attachments") if isinstance(params.get("attachments"), list) else []
        cleaned_text = self.text_mod.filter_markdown(raw_text).strip() if raw_text else ""
        text_chunks = self.text_mod.chunk_text(cleaned_text, max_chars) if cleaned_text else []

        if not text_chunks and not attachments:
            return {
                "outcome": "NOT_SENT",
                "retryable": False,
                "error_code": "empty_payload",
                "error_text": "发送内容为空",
            }

        # Pre-upload attachments before sending any message so upload failures are strictly NOT_SENT.
        prepared_media: list[tuple[str, Any, str]] = []
        for item in attachments:
            if not isinstance(item, dict):
                continue
            path_str = str(item.get("path") or "").strip()
            if not path_str:
                continue
            fpath = Path(path_str)
            if not fpath.is_file():
                return {
                    "outcome": "NOT_SENT",
                    "retryable": False,
                    "error_code": "missing_attachment",
                    "error_text": f"附件不存在: {fpath.name}",
                }
            blob = fpath.read_bytes()
            kind = str(item.get("kind") or "file").strip().lower()
            file_name = str(item.get("name") or fpath.name).strip() or fpath.name
            if kind == "image":
                mtype = self.client_mod.MEDIA_UPLOAD_IMAGE
            elif kind == "video" or file_name.lower().endswith(".mp4"):
                mtype = self.client_mod.MEDIA_UPLOAD_VIDEO
            else:
                mtype = self.client_mod.MEDIA_UPLOAD_FILE
            try:
                uploaded = client.upload_media(creds.user_id, blob, mtype, self.crypto_mod)
            except self.client_mod.ILinkError as exc:
                if exc.code == self.client_mod.CODE_REPLACED:
                    self._unbind_session(creds.token, True, "errcode -14: 上传媒体时会话已失效，请重新扫码")
                    return {"outcome": "NOT_SENT", "retryable": False, "error_code": "auth_expired", "error_text": str(exc)}
                return {
                    "outcome": "NOT_SENT",
                    "retryable": bool(exc.retryable),
                    "error_code": exc.code,
                    "error_text": str(exc),
                }
            prepared_media.append((kind, uploaded, file_name))

        # Strictly send each text chunk and each media item in its own single-element sendmessage call.
        sent_ids: list[str] = []
        seq_idx = 0
        for chunk in text_chunks:
            cid = derive_client_id(ref, seq_idx)
            seq_idx += 1
            err_result = self._send_piece_with_retry(
                lambda c=cid, txt=chunk: client.send_text(creds.user_id, context_token, c, txt),
                creds=creds,
                already_sent=len(sent_ids),
            )
            if err_result is not None:
                return err_result
            sent_ids.append(cid)
            self.ref_cache.record(client_id=cid, direction="out", text=chunk)

        for kind, uploaded, file_name in prepared_media:
            cid = derive_client_id(ref, seq_idx)
            seq_idx += 1
            if kind == "image":
                fn = lambda c=cid, u=uploaded: client.send_image_item(creds.user_id, context_token, c, u)
            elif kind == "video":
                fn = lambda c=cid, u=uploaded: client.send_video_item(creds.user_id, context_token, c, u)
            else:
                fn = lambda c=cid, u=uploaded, n=file_name: client.send_file_item(creds.user_id, context_token, c, u, n)
            err_result = self._send_piece_with_retry(fn, creds=creds, already_sent=len(sent_ids))
            if err_result is not None:
                return err_result
            sent_ids.append(cid)
            self.ref_cache.record(client_id=cid, direction="out", text=f"[{kind}] {file_name}")

        return {"outcome": "SENT", "message_id": sent_ids[-1]}

    def _send_piece_with_retry(self, send_fn: Any, creds: Any, already_sent: int) -> dict[str, Any] | None:
        last_exc: Any = None
        for attempt in range(3):
            try:
                send_fn()
                return None
            except self.client_mod.ILinkError as exc:
                last_exc = exc
                if exc.code == self.client_mod.CODE_REPLACED:
                    self._unbind_session(creds.token, True, "errcode -14: 发送时会话已失效，请重新扫码")
                    return {
                        "outcome": "UNCERTAIN" if already_sent > 0 else "NOT_SENT",
                        "retryable": False,
                        "error_code": "auth_expired",
                        "error_text": str(exc),
                    }
                if exc.code == self.client_mod.CODE_WINDOW_EXPIRED:
                    return {
                        "outcome": "UNCERTAIN" if already_sent > 0 else "NOT_SENT",
                        "retryable": False,
                        "error_code": "reply_window_expired",
                        "error_text": str(exc),
                    }
                if not exc.retryable or attempt >= 2:
                    break
                self._stop_event.wait(timeout=float(attempt + 1))
        outcome = "UNCERTAIN" if (already_sent > 0 or getattr(last_exc, "code", "") == self.client_mod.CODE_TIMEOUT) else "NOT_SENT"
        retryable = bool(getattr(last_exc, "retryable", False)) and outcome == "NOT_SENT"
        return {
            "outcome": outcome,
            "retryable": retryable,
            "error_code": str(getattr(last_exc, "code", "send_failed")),
            "error_text": str(last_exc or "send failed"),
        }

    # --- Best-effort typing pulse ---

    def channel_typing(self, params: dict[str, Any]) -> dict[str, Any]:
        on = bool(params.get("on", True))
        with self._lock:
            if not self.send_typing_enabled:
                return {"ok": True, "skipped": True}
            creds = self._creds
            context_token = self._context_token
            window_left = self._reply_window_remaining_locked()
            client = self._active_client
            current = self._typing
            now = time.monotonic()
            if not on:
                self._typing = None

        if creds is None or not context_token or window_left <= 0:
            return {"ok": False}
        if client is None:
            client = self._make_client(creds.base_url, creds.token)

        if not on:
            if current is None:
                return {"ok": True}
            try:
                client.send_typing(creds.user_id, current.ticket, on=False)
                return {"ok": True}
            except self.client_mod.ILinkError as exc:
                LOG.debug("typing cancel ignored: %s", exc)
                return {"ok": False}

        if current is not None and (now - current.last_requested) < TYPING_TICKET_TTL_SECONDS:
            with self._lock:
                if self._typing is current:
                    current.last_requested = now
            if (now - current.last_sent) < TYPING_THROTTLE_SECONDS:
                return {"ok": True, "throttled": True}
            try:
                client.send_typing(creds.user_id, current.ticket, on=True)
                with self._lock:
                    if self._typing is current:
                        current.last_sent = now
                return {"ok": True}
            except self.client_mod.ILinkError as exc:
                LOG.debug("typing refresh ignored: %s", exc)
                return {"ok": False}

        try:
            ticket = client.get_typing_ticket(creds.user_id, context_token)
            client.send_typing(creds.user_id, ticket, on=True)
        except self.client_mod.ILinkError as exc:
            LOG.debug("typing start ignored: %s", exc)
            return {"ok": False}
        with self._lock:
            self._typing = _TypingState(ticket=ticket, last_requested=now, last_sent=now)
        return {"ok": True}

    def shutdown(self) -> None:
        """Stop long-polling, notify iLink offline (best-effort), and close local SQLite cache."""
        self._stop_event.set()
        self._wake_event.set()
        thread = self._poll_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=4.0)
        self.ref_cache.close()
