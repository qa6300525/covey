"""Host-driven unified multi-step login state machine for plugins.

Drives ``auth.start`` / ``auth.poll`` / ``auth.submit`` / ``auth.cancel`` over the plugin RPC transport and
normalizes all login steps across web and CLI/chat surfaces: ``qr`` (host renders ``0/1`` matrix and optional PNG
via pure-stdlib ``core/qr.py`` with up to 3 automatic refreshes), ``scanned``, ``pin`` (unified numeric code step,
never logged), ``fields``, ``external_verify`` and ``device_code`` (both host-whitelist checked; the device code's
link is drawn as a QR code too). Seals returned credentials directly into
``credentials/connections/<connection_id>.enc``, bumps ``auth_epoch`` and broadcasts recovery.

A login attempt is a session of its own: until it succeeds it leaves the login it replaces in place. A plugin with
several login tracks keeps its overall state untouched by an attempt on one track (the track rows say how each
stands); a plugin with one track goes back to the state it had before when an attempt fails or is cancelled.
"""
from __future__ import annotations

import logging
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from covey.app.plugins.supervisor import PluginSupervisor
from covey.core import channel_ids, owner_identity, plugin_manifest, plugin_rpc, plugin_secrets, plugin_store, qr
from covey.core.state import utc_now_iso

LOG = logging.getLogger(__name__)

MAX_QR_REFRESHES = 3
DEFAULT_POLL_INTERVAL_MS = 2000
MIN_POLL_INTERVAL_MS = 1500
MAX_POLL_INTERVAL_MS = 5000
MAX_EXPIRES_SECONDS = 300
DEFAULT_EXPIRES_SECONDS = 180

TERMINAL_STATES = frozenset({"succeeded", "expired", "failed", "cancelled"})
USER_CODE_MAX = 32


class AuthFlowError(RuntimeError):
    """Raised when a multi-step plugin login session cannot start or advance."""


@dataclass
class AuthSession:
    session_id: str
    plugin_id: str
    connection_id: str
    provider: str
    state: str = "starting"
    step_id: str = ""
    poll_interval_ms: int = DEFAULT_POLL_INTERVAL_MS
    expires_at_mono: float = 0.0
    expires_at_iso: str = ""
    qr_refresh_count: int = 0
    qr_matrix: dict[str, Any] | None = None
    title: str = ""
    prompt: str = ""
    instructions: str = ""
    action_url: str = ""
    input_mode: str = ""
    min_length: int = 0
    max_length: int = 0
    attempts_left: int | None = None
    fields: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    error_kind: str = ""
    user_code: str = ""
    account_id: str = ""
    display_name: str = ""
    updated_at: str = ""
    prior_auth_state: str = ""

    def public_view(self) -> dict[str, Any]:
        """Return a credential-free snapshot safe for web sync_state and CLI rendering."""
        remaining = max(0, int(self.expires_at_mono - time.monotonic())) if self.expires_at_mono else 0
        view: dict[str, Any] = {
            "session_id": self.session_id,
            "plugin_id": self.plugin_id,
            "connection_id": self.connection_id,
            "provider": self.provider,
            "state": self.state,
            "step_id": self.step_id,
            "poll_interval_ms": self.poll_interval_ms,
            "expires_in_seconds": remaining,
            "expires_at": self.expires_at_iso,
            "qr_refresh_count": self.qr_refresh_count,
            "max_qr_refreshes": MAX_QR_REFRESHES,
            "title": self.title,
            "prompt": self.prompt,
            "instructions": self.instructions,
            "action_url": self.action_url,
            "error": self.error,
            "error_kind": self.error_kind,
            "account_id": self.account_id,
            "display_name": self.display_name,
            "updated_at": self.updated_at,
        }
        if self.qr_matrix is not None:
            view["qr_matrix"] = self.qr_matrix
        if self.state == "pin":
            view["input_mode"] = self.input_mode or "numeric"
            view["min_length"] = self.min_length
            view["max_length"] = self.max_length
            if self.attempts_left is not None:
                view["attempts_left"] = self.attempts_left
        if self.fields:
            view["fields"] = list(self.fields)
        if self.user_code:
            view["user_code"] = self.user_code
        return view


def _host_matches_allowed(url: str, allowed_hosts: tuple[str, ...]) -> bool:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return False
    host = parts.hostname.lower()
    for pattern in allowed_hosts:
        pat = pattern.lower()
        if pat == host:
            return True
        if pat.startswith("*.") and host.endswith(pat[1:]):
            return True
    return False


def _rpc_error_kind(exc: BaseException) -> str:
    """The ``error_kind`` of a host-side failure to reach the plugin (it did not answer, or its process is gone)."""
    if isinstance(exc, (plugin_rpc.RpcTimeoutError, plugin_rpc.RpcClosedError)):
        return "unavailable"
    return ""


def render_qr_png(qr_matrix: dict[str, Any]) -> bytes:
    """Render a ``qr_matrix`` dict (``{size, rows}``) into PNG bytes via pure-stdlib ``core/qr.py``."""
    rows = qr_matrix.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("无效的二维码点阵")
    return qr.png(rows)


def render_qr_ascii(qr_matrix: dict[str, Any]) -> str:
    """Render a ``qr_matrix`` dict into compact terminal Unicode half-block lines."""
    rows = qr_matrix.get("rows") or []
    if not rows:
        return ""
    border = 2
    width = len(rows[0]) + border * 2
    padded = ["0" * width] * border + ["0" * border + r + "0" * border for r in rows] + ["0" * width] * border
    lines: list[str] = []
    for y in range(0, len(padded), 2):
        top = padded[y]
        bot = padded[y + 1] if y + 1 < len(padded) else "0" * width
        chars = []
        for t, b in zip(top, bot):
            if t == "1" and b == "1":
                chars.append("█")
            elif t == "1":
                chars.append("▀")
            elif b == "1":
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return "\n".join(lines)


class AuthFlowManager:
    """Manages active in-memory multi-step login sessions across all plugins."""

    def __init__(self, paths: plugin_store.PluginPaths, supervisor: PluginSupervisor):
        self.paths = paths
        self.supervisor = supervisor
        self._lock = threading.RLock()
        self._sessions: dict[str, AuthSession] = {}

    def clear_temp_state_on_startup(self) -> None:
        """Clear any leftover temporary auth state on Bridge startup."""
        with self._lock:
            self._sessions.clear()
        if self.paths.auth_dir.is_dir():
            for child in list(self.paths.auth_dir.iterdir()):
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)

    def active_session(self, plugin_id: str) -> dict[str, Any] | None:
        with self._lock:
            for session in self._sessions.values():
                if session.plugin_id == plugin_id and session.state not in TERMINAL_STATES:
                    return session.public_view()
        return None

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            session = self._sessions.get(session_id)
            return session.public_view() if session is not None else None

    def start(self, plugin_id: str, connection_id: str = "", locale: str = "zh-CN") -> dict[str, Any]:
        """Start a new multi-step login session via ``auth.start`` RPC."""
        record = plugin_store.get_installed(self.paths, plugin_id)
        if record is None:
            raise AuthFlowError(f"未安装插件: {plugin_id}")
        version = str(record.get("current_version", ""))
        manifest = plugin_manifest.load_manifest(self.paths.plugin_version_dir(plugin_id, version))
        provider = manifest.auth.connection_provider if manifest.auth is not None else plugin_id
        cid = connection_id.strip() or f"{provider}:default"
        session_id = f"auth-{secrets.token_hex(8)}"
        multi = manifest.auth is not None and len(manifest.auth.tracks) > 1

        # One login at a time per account connection; a single-track plugin has only the one.
        self.cancel_open(plugin_id, cid if multi else "")

        managed = self.supervisor.get_managed(plugin_id)
        with managed.lock:
            prior = managed.auth_state
            if not multi and prior != "signed_in":
                managed.auth_state = "pending"
        session = AuthSession(
            session_id=session_id,
            plugin_id=plugin_id,
            connection_id=cid,
            provider=provider,
            state="starting",
            updated_at=utc_now_iso(),
            prior_auth_state="" if multi else prior,
        )
        with self._lock:
            self._sessions[session_id] = session

        try:
            resp = self.supervisor.call(
                plugin_id,
                "auth.start",
                {"session_id": session_id, "connection_id": cid, "locale": locale},
                allow_disabled=True,
            )
        except Exception as exc:  # noqa: BLE001 - any failure to reach the plugin ends this attempt, never the Bridge
            managed.log_ring.append(f"发起登录没成功: {managed.log_ring.sanitize(str(exc))}", source="host", level="warn")
            return self._fail(session, managed.log_ring.sanitize(str(exc)), _rpc_error_kind(exc))

        return self._apply_step(session, manifest, resp if isinstance(resp, dict) else {})

    def poll(self, session_id: str) -> dict[str, Any]:
        """Advance a login session by invoking ``auth.poll`` (with auto QR refresh up to 3 times)."""
        session, manifest = self._require_session(session_id)
        if session.state in TERMINAL_STATES:
            return session.public_view()
        if session.expires_at_mono and time.monotonic() >= session.expires_at_mono:
            if session.state == "qr" and session.qr_refresh_count < MAX_QR_REFRESHES:
                return self.refresh_qr(session_id)
            return self._expire(session, "登录已超时，请重新发起")

        managed = self.supervisor.get_managed(session.plugin_id)
        try:
            resp = self.supervisor.call(
                session.plugin_id,
                "auth.poll",
                {"session_id": session_id},
                allow_disabled=True,
            )
        except Exception as exc:  # noqa: BLE001
            clean = managed.log_ring.sanitize(str(exc))
            managed.log_ring.append(f"登录轮询暂遇异常: {clean}", source="host", level="warn")
            with self._lock:
                session.error = clean
                session.updated_at = utc_now_iso()
            return session.public_view()

        payload = resp if isinstance(resp, dict) else {}
        if payload.get("step") == "qr_expired":
            if session.qr_refresh_count < MAX_QR_REFRESHES:
                return self.refresh_qr(session_id)
            return self._expire(session, "二维码连续刷新达到上限，请重新登录")
        return self._apply_step(session, manifest, payload)

    def refresh_qr(self, session_id: str) -> dict[str, Any]:
        """Request a fresh QR code within the same login session (max 3 refreshes). A plugin that does not answer leaves
        the session as it was with the error said (a refresh used up), as a failed poll does; never an exception."""
        session, manifest = self._require_session(session_id)
        if session.qr_refresh_count >= MAX_QR_REFRESHES:
            return self._expire(session, "二维码刷新已达上限（最多 3 次），请重新发起登录")
        with self._lock:
            session.qr_refresh_count += 1
        try:
            resp = self.supervisor.call(
                session.plugin_id,
                "auth.poll",
                {"session_id": session_id, "refresh_qr": True},
                allow_disabled=True,
            )
        except Exception as exc:  # noqa: BLE001 - the plugin may be slow or gone; the page hears it, the session stays
            managed = self.supervisor.get_managed(session.plugin_id)
            clean = managed.log_ring.sanitize(str(exc))
            managed.log_ring.append(f"刷新二维码没成功: {clean}", source="host", level="warn")
            with self._lock:
                session.error = clean
                session.updated_at = utc_now_iso()
            return session.public_view()
        return self._apply_step(session, manifest, resp if isinstance(resp, dict) else {})

    def _expire(self, session: AuthSession, error: str) -> dict[str, Any]:
        """The session ran out of time (or of QR refreshes) here, not by the plugin's word: as a plugin's ``expired`` step
        does, a single-track plugin goes back to how it stood before the attempt."""
        with self._lock:
            session.state = "expired"
            session.error = error
            session.qr_matrix = None
            session.updated_at = utc_now_iso()
        self._restore_prior(session, "expired")
        return session.public_view()

    def submit(self, session_id: str, values: dict[str, Any], step_id: str = "") -> dict[str, Any]:
        """Submit user input (numeric PIN, fields or external-verify confirmation) via ``auth.submit``."""
        session, manifest = self._require_session(session_id)
        if session.state in TERMINAL_STATES:
            raise AuthFlowError(f"登录会话已处于终态: {session.state}")
        active_step_id = step_id or session.step_id
        managed = self.supervisor.get_managed(session.plugin_id)

        # Never log PIN or submitted secret field values.
        secret_inputs = [str(v) for v in values.values() if isinstance(v, str) and len(v) >= 6]
        with self._lock:
            session.state = "verifying"
            session.error = ""
            session.updated_at = utc_now_iso()

        try:
            resp = self.supervisor.call(
                session.plugin_id,
                "auth.submit",
                {"session_id": session_id, "step_id": active_step_id, "values": values},
                allow_disabled=True,
            )
        except Exception as exc:  # noqa: BLE001 - any failure to reach the plugin ends this attempt, never the Bridge
            clean = managed.log_ring.sanitize(str(exc), extra_secrets=secret_inputs)
            return self._fail(session, clean, _rpc_error_kind(exc))

        return self._apply_step(session, manifest, resp if isinstance(resp, dict) else {}, extra_secrets=secret_inputs)

    def cancel(self, session_id: str) -> dict[str, Any]:
        """Cancel an in-progress login session via ``auth.cancel`` and release plugin resources."""
        session, _ = self._require_session(session_id)
        if session.state not in TERMINAL_STATES:
            try:
                self.supervisor.call(session.plugin_id, "auth.cancel", {"session_id": session_id}, timeout=5.0, allow_disabled=True)
            except Exception as exc:  # noqa: BLE001 - the plugin may be gone; the session ends here either way
                LOG.debug("auth.cancel rpc ignored for %s: %s", session_id, exc)
            with self._lock:
                session.state = "cancelled"
                session.qr_matrix = None
                session.updated_at = utc_now_iso()
            self._restore_prior(session, "signed_out")
        return session.public_view()

    def cancel_open(self, plugin_id: str, connection_id: str = "") -> int:
        """Cancel the plugin's unfinished login sessions (only ``connection_id``'s when given); return how many."""
        with self._lock:
            open_ids = [
                sid for sid, sess in self._sessions.items()
                if sess.plugin_id == plugin_id and sess.state not in TERMINAL_STATES
                and (not connection_id or sess.connection_id == connection_id)
            ]
        for sid in open_ids:
            self.cancel(sid)
        return len(open_ids)

    def _restore_prior(self, session: AuthSession, fallback: str) -> None:
        """Put a single-track plugin's state back after an attempt that did not succeed (multi-track: leave it)."""
        if not session.prior_auth_state:
            return
        managed = self.supervisor.get_managed(session.plugin_id)
        with managed.lock:
            if managed.auth_state == "pending":
                managed.auth_state = "signed_in" if session.prior_auth_state == "signed_in" else fallback

    def _fail(self, session: AuthSession, error: str, error_kind: str = "") -> dict[str, Any]:
        with self._lock:
            session.state = "failed"
            session.error = error
            session.error_kind = error_kind
            session.qr_matrix = None
            session.updated_at = utc_now_iso()
        self._restore_prior(session, "error")
        return session.public_view()

    def _require_session(self, session_id: str) -> tuple[AuthSession, plugin_manifest.Manifest]:
        with self._lock:
            session = self._sessions.get(session_id)
        if session is None:
            raise AuthFlowError(f"登录会话不存在或已清理: {session_id}")
        record = plugin_store.get_installed(self.paths, session.plugin_id)
        if record is None:
            raise AuthFlowError(f"插件已卸载: {session.plugin_id}")
        manifest = plugin_manifest.load_manifest(
            self.paths.plugin_version_dir(session.plugin_id, str(record["current_version"]))
        )
        return session, manifest

    def _apply_step(self, session: AuthSession, manifest: plugin_manifest.Manifest,
                    payload: dict[str, Any], *, extra_secrets: list[str] | None = None) -> dict[str, Any]:
        try:
            return self._advance(session, manifest, payload, extra_secrets or [])
        except AuthFlowError as exc:
            self._fail(session, str(exc))
            raise

    def _advance(self, session: AuthSession, manifest: plugin_manifest.Manifest,
                 payload: dict[str, Any], extra_secrets: list[str]) -> dict[str, Any]:
        managed = self.supervisor.get_managed(session.plugin_id)
        step = str(payload.get("step", "")).strip()
        poll_ms = payload.get("poll_interval_ms")
        if isinstance(poll_ms, (int, float)):
            clamped_poll = max(MIN_POLL_INTERVAL_MS, min(MAX_POLL_INTERVAL_MS, int(poll_ms)))
        else:
            clamped_poll = session.poll_interval_ms
        expires_in = payload.get("expires_in_seconds")
        now_mono = time.monotonic()

        with self._lock:
            session.poll_interval_ms = clamped_poll
            if isinstance(expires_in, (int, float)) and expires_in > 0:
                bounded = min(MAX_EXPIRES_SECONDS, max(10, int(expires_in)))
                session.expires_at_mono = now_mono + bounded
                session.expires_at_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + bounded))
            elif not session.expires_at_mono:
                session.expires_at_mono = now_mono + DEFAULT_EXPIRES_SECONDS
                session.expires_at_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + DEFAULT_EXPIRES_SECONDS))
            session.step_id = str(payload.get("step_id", session.step_id))
            session.title = str(payload.get("title", ""))
            session.prompt = str(payload.get("prompt", ""))
            session.instructions = str(payload.get("instructions", ""))
            session.error = managed.log_ring.sanitize(str(payload.get("error", "")), extra_secrets=extra_secrets)
            kind = str(payload.get("error_kind", ""))
            session.error_kind = kind if kind in plugin_manifest.AUTH_ERROR_KINDS else ""
            session.updated_at = utc_now_iso()

        if step == "qr":
            qr_url = str(payload.get("qr_url", "")).strip()
            if not qr_url:
                raise AuthFlowError("插件返回 qr 步骤但缺少 qr_url")
            rows = qr.matrix(qr_url)
            with self._lock:
                session.state = "qr"
                session.qr_matrix = {"size": len(rows), "rows": rows}
                session.fields = []
                session.action_url = ""
            return session.public_view()

        if step == "scanned":
            with self._lock:
                session.state = "scanned"
                session.prompt = session.prompt or "已扫码，请在手机上确认登录"
            return session.public_view()

        if step == "pin":
            with self._lock:
                session.state = "pin"
                session.qr_matrix = None
                session.input_mode = str(payload.get("input_mode", "numeric"))
                session.min_length = int(payload.get("min_length", 6))
                session.max_length = int(payload.get("max_length", 6))
                attempts = payload.get("attempts_left")
                session.attempts_left = int(attempts) if isinstance(attempts, int) else None
                session.prompt = session.prompt or "请输入手机上显示的数字验证码"
            return session.public_view()

        if step == "fields":
            raw_fields = payload.get("fields")
            if not isinstance(raw_fields, list) or not raw_fields:
                raise AuthFlowError("插件返回 fields 步骤但缺少表单字段定义")
            with self._lock:
                session.state = "fields"
                session.qr_matrix = None
                session.fields = [dict(f) for f in raw_fields if isinstance(f, dict)]
            return session.public_view()

        if step == "external_verify":
            action_url = str(payload.get("action_url", "")).strip()
            if action_url and not _host_matches_allowed(action_url, manifest.permissions.network_hosts):
                raise AuthFlowError(f"外跳验证地址不在插件声明域名白名单内: {action_url}")
            with self._lock:
                session.state = "external_verify"
                session.qr_matrix = None
                session.action_url = action_url
            return session.public_view()

        if step == "device_code":
            # An external tool's device authorization: the owner opens the link (or scans it) and approves there,
            # the host keeps polling until the plugin says it went through.
            verify_url = str(payload.get("verify_url", "")).strip()
            if not _host_matches_allowed(verify_url, manifest.permissions.network_hosts):
                raise AuthFlowError(f"授权链接不在插件声明域名白名单内: {verify_url}")
            user_code = str(payload.get("user_code", "")).strip()
            if len(user_code) > USER_CODE_MAX or not all(ch.isalnum() or ch == "-" for ch in user_code):
                raise AuthFlowError("插件返回的授权码格式不对")
            rows = qr.matrix(verify_url)
            with self._lock:
                session.state = "device_code"
                session.qr_matrix = {"size": len(rows), "rows": rows}
                session.fields = []
                session.action_url = verify_url
                session.user_code = user_code
            return session.public_view()

        if step == "succeeded":
            # A login kept by an external tool (a device code it saved itself) comes back without credentials:
            # the host then keeps no secrets of its own and only records who signed in.
            credentials = payload.get("credentials")
            if credentials is not None and not isinstance(credentials, dict):
                raise AuthFlowError("插件登录成功但 credentials 不是对象")
            account_id = str(payload.get("account_id", ""))
            display_name = str(payload.get("display_name", ""))
            if credentials is not None:
                plugin_secrets.write_connection_secrets(self.paths, session.connection_id, credentials)
            plugin_store.bump_auth_epoch(
                self.paths,
                session.connection_id,
                session.plugin_id,
                provider=session.provider,
                auth_state="signed_in",
                account_id=account_id,
                display_name=display_name,
            )
            channel_meta = manifest.contributes().get("channel")
            if self.paths.state_dir is not None and self.paths.state_dir.is_dir() and isinstance(channel_meta, dict) and account_id:
                ch_slug = str(channel_meta.get("id") or session.plugin_id).strip()
                if ch_slug:
                    try:
                        existing_id = owner_identity.read_identity(self.paths.state_dir)
                        bound_chat = channel_ids.make_chat_id(ch_slug, account_id, account_id)
                        owner_identity.bind_channel_actor(
                            self.paths.state_dir,
                            ch_slug,
                            actor_id=account_id,
                            chat_id=bound_chat,
                            default_owner_id=existing_id.owner_id if existing_id is not None else channel_ids.LOCAL_OWNER_ACTOR,
                            default_space=(existing_id.primary_space if existing_id is not None and existing_id.primary_space else channel_ids.WEB_OWNER_SPACE),
                        )
                    except (OSError, ValueError) as exc:
                        LOG.warning("failed binding channel actor %s/%s: %s", ch_slug, account_id, exc)
            with self._lock:
                session.state = "succeeded"
                session.qr_matrix = None
                session.fields = []
                session.account_id = account_id
                session.display_name = display_name
                session.error = ""
                session.updated_at = utc_now_iso()
            self.supervisor.broadcast_connection_resumed(session.connection_id)
            managed.log_ring.append(f"账号连接 {session.connection_id} 登录成功并已密封入库", source="host", level="info")
            return session.public_view()

        if step in ("expired", "failed", "cancelled"):
            with self._lock:
                session.state = step
                session.qr_matrix = None
            self._restore_prior(session, "expired" if step == "expired" else ("error" if step == "failed" else "signed_out"))
            return session.public_view()

        raise AuthFlowError(f"插件返回了未知登录步骤: {step!r}")
