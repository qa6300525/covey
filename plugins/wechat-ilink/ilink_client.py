"""Stateless Tencent WeChat iLink 3.0 HTTPS client (standard library only).

Enforces all five URL security checks (``https://*.weixin.qq.com(:443)`` without userinfo),
disables automatic HTTP 3xx redirects to prevent ``Bearer`` token leakage, caps JSON responses at
4 MiB and media payloads at 16 MiB, and implements all iLink 3.0 endpoints including dynamic
long-polling timeouts, ``getuploadurl`` + CDN encrypted media upload, ``ret == -2`` window expiry,
``errcode == -14`` session replacement, and ``weixin110.qq.com`` real-name external verification.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import socket
import struct
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

AUTH_ORIGIN = "https://ilinkai.weixin.qq.com"
CDN_ORIGIN = "https://novac2c.cdn.weixin.qq.com/c2c"
CLIENT_VERSION = "3.0.0"

API_TIMEOUT_SECONDS = 15.0
LIFECYCLE_TIMEOUT_SECONDS = 5.0
QR_POLL_TIMEOUT_SECONDS = 8.0
DEFAULT_LONGPOLL_TIMEOUT_SECONDS = 35.0
MIN_LONGPOLL_TIMEOUT_SECONDS = 10.0
MAX_LONGPOLL_TIMEOUT_SECONDS = 60.0
MEDIA_TIMEOUT_SECONDS = 60.0

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_MEDIA_BYTES = 16 * 1024 * 1024
MAX_POLL_MESSAGES = 100
MAX_MESSAGE_ITEMS = 20
MAX_LOCAL_TOKENS = 10
AES_BLOCK_SIZE = 16

MSG_TYPE_USER = 1
MSG_TYPE_BOT = 2
MSG_STATE_FINISH = 2

ITEM_TEXT = 1
ITEM_IMAGE = 2
ITEM_VOICE = 3
ITEM_FILE = 4
ITEM_VIDEO = 5

MEDIA_UPLOAD_IMAGE = 1
MEDIA_UPLOAD_VIDEO = 2
MEDIA_UPLOAD_FILE = 3

TYPING_ON = 1
TYPING_CANCEL = 2

QR_WAIT = "wait"
QR_SCANNED = "scaned"
QR_REDIRECT = "scaned_but_redirect"
QR_NEED_CODE = "need_verifycode"
QR_CODE_BLOCKED = "verify_code_blocked"
QR_BOUND_ALREADY = "binded_redirect"
QR_CONFIRMED = "confirmed"
QR_EXPIRED = "expired"
QR_EXTERNAL_VERIFY = "external_verify"

_EXTERNAL_VERIFY_STATUSES = frozenset({
    "need_realname_verify",
    "realname_verify",
    "need_realname",
    "need_verify",
    "external_verify",
    "verify_required",
    "auth_verify",
})
_EXTERNAL_URL_FIELDS = ("verify_url", "auth_url", "realname_url", "redirect_url", "action_url", "url")
_REDIRECT_HOST_RE = re.compile(r"^[A-Za-z0-9.-]+$")
_AGENT_PART_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
_AGENT_VER_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,32}$")

CODE_ABORTED = "aborted"
CODE_TIMEOUT = "timeout"
CODE_NETWORK = "network"
CODE_HTTP = "http"
CODE_BAD_RESPONSE = "bad_response"
CODE_PROTOCOL = "protocol"
CODE_REPLACED = "replaced"
CODE_WINDOW_EXPIRED = "reply_window_expired"
CODE_REDIRECT_FORBIDDEN = "redirect_forbidden"


class ILinkError(RuntimeError):
    """Structured iLink protocol or transport error (never includes tokens or message text)."""

    def __init__(self, code: str, message: str, retryable: bool = False, ret_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.retryable = bool(retryable)
        self.ret_code = ret_code


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse every HTTP 3xx redirect so ``Bearer`` tokens never leave Tencent origins."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ILinkError(CODE_REDIRECT_FORBIDDEN, f"HTTP {code} redirect is forbidden for iLink requests", retryable=False)


def _is_weixin_host(hostname: str) -> bool:
    host = str(hostname or "").strip().lower().rstrip(".")
    return host == "weixin.qq.com" or host.endswith(".weixin.qq.com")


def _check_port_and_userinfo(parts: urllib.parse.SplitResult, label: str) -> None:
    if parts.scheme != "https":
        raise ILinkError(CODE_PROTOCOL, f"{label} must use https://")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ILinkError(CODE_PROTOCOL, f"{label} must not contain userinfo")
    try:
        port = parts.port
    except ValueError as exc:
        raise ILinkError(CODE_PROTOCOL, f"{label} has an invalid port") from exc
    if port is not None and port != 443:
        raise ILinkError(CODE_PROTOCOL, f"{label} port must be 443")


def validate_base_url(raw: str) -> str:
    """Validate an iLink API origin: ``https://(*.weixin.qq.com|weixin.qq.com)[:443][/]``."""
    cleaned = str(raw or "").strip()
    parts = urllib.parse.urlsplit(cleaned)
    _check_port_and_userinfo(parts, "iLink base URL")
    if not _is_weixin_host(parts.hostname or ""):
        raise ILinkError(CODE_PROTOCOL, "iLink base URL host must be *.weixin.qq.com")
    if parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ILinkError(CODE_PROTOCOL, "iLink base URL must not carry path, query, or fragment")
    host = (parts.hostname or "").lower()
    return f"https://{host}"


def validate_weixin_url(raw: str, label: str = "iLink URL") -> str:
    """Validate a full ``https://*.weixin.qq.com(:443)/...`` URL (QR content or CDN media URL)."""
    cleaned = str(raw or "").strip()
    parts = urllib.parse.urlsplit(cleaned)
    _check_port_and_userinfo(parts, label)
    if not _is_weixin_host(parts.hostname or ""):
        raise ILinkError(CODE_PROTOCOL, f"{label} host must be *.weixin.qq.com")
    return cleaned


def validate_redirect_host(raw_host: str) -> str:
    """Validate ``redirect_host`` from ``scaned_but_redirect`` and return normalized HTTPS origin."""
    host = str(raw_host or "").strip()
    if not host or not _REDIRECT_HOST_RE.fullmatch(host):
        raise ILinkError(CODE_BAD_RESPONSE, "iLink returned an invalid redirect_host", retryable=True)
    return validate_base_url(f"https://{host}")


def validate_external_verify_url(raw: str) -> str:
    """Validate an external verification link, allowing only ``weixin110.qq.com`` and ``*.weixin.qq.com``."""
    cleaned = str(raw or "").strip()
    parts = urllib.parse.urlsplit(cleaned)
    _check_port_and_userinfo(parts, "external verify URL")
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if host != "weixin110.qq.com" and not _is_weixin_host(host):
        raise ILinkError(CODE_PROTOCOL, "external verify URL host must be weixin110.qq.com or *.weixin.qq.com")
    return cleaned


def encode_client_version(version: str) -> int:
    """Encode ``MAJOR.MINOR.PATCH`` into iLink's uint32 ``0x00MMNNPP`` wire integer."""
    parts = str(version or "0.0.0").split(".", 2)
    value = 0
    for idx in range(3):
        seg = 0
        if idx < len(parts) and parts[idx].isdigit():
            seg = int(parts[idx])
        value = (value << 8) | (seg & 0xFF)
    return value


def sanitize_bot_agent(raw: str) -> str:
    """Keep valid ``name/version`` product tokens up to 256 bytes."""
    tokens: list[str] = []
    total = 0
    for tok in str(raw or "").split():
        if "/" not in tok:
            continue
        name, ver = tok.split("/", 1)
        if not _AGENT_PART_RE.fullmatch(name) or not _AGENT_VER_RE.fullmatch(ver):
            continue
        added = len(tok) + (1 if tokens else 0)
        if total + added > 256:
            break
        tokens.append(tok)
        total += added
    return " ".join(tokens) if tokens else "Covey/1.0.0"


def random_wechat_uin() -> str:
    """Generate ``X-WECHAT-UIN``: Base64 of decimal ASCII for a random 4-byte big-endian uint32."""
    num = struct.unpack(">I", os.urandom(4))[0]
    return base64.b64encode(str(num).encode("ascii")).decode("ascii")


def clamp_longpoll_timeout(timeout_ms: int | float | None) -> float:
    """Clamp server-advised ``longpolling_timeout_ms`` into ``10s..60s`` (default ``35s``)."""
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, (int, float)) or timeout_ms <= 0:
        return DEFAULT_LONGPOLL_TIMEOUT_SECONDS
    seconds = float(timeout_ms) / 1000.0
    return max(MIN_LONGPOLL_TIMEOUT_SECONDS, min(MAX_LONGPOLL_TIMEOUT_SECONDS, seconds))


@dataclass(frozen=True)
class QRCodeHandle:
    qrcode: str
    content: str


@dataclass(frozen=True)
class Credentials:
    token: str
    bot_id: str
    user_id: str
    base_url: str


@dataclass(frozen=True)
class QRStatus:
    state: str
    redirect_base: str = ""
    verify_url: str = ""
    credentials: Credentials | None = None


@dataclass(frozen=True)
class InboundMedia:
    kind: str
    url: str = ""
    query: str = ""
    key_b64: str = ""
    key_hex: str = ""
    file_name: str = ""
    size: int = 0


@dataclass(frozen=True)
class InboundMessage:
    msg_id: str
    raw_msg_id: str
    svr_id: str
    client_id: str
    from_user_id: str
    context_token: str
    create_time_ms: int
    text: str
    voice_text: str
    quote: str
    ref_ids: tuple[str, ...]
    media: tuple[InboundMedia, ...]


@dataclass(frozen=True)
class PollBatch:
    cursor: str
    messages: tuple[InboundMessage, ...]
    next_timeout_seconds: float


@dataclass(frozen=True)
class UploadedMedia:
    filekey: str
    download_param: str
    aes_key_b64: str
    raw_size: int
    cipher_size: int


def _extract_id_text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    return ""


def _extract_ref_ids(ref_msg: dict[str, Any]) -> tuple[str, ...]:
    ids: list[str] = []
    for key in ("svr_id", "msg_id", "message_id", "client_id", "ref_msg_id", "new_msg_id"):
        val = _extract_id_text(ref_msg.get(key))
        if val and val not in ids:
            ids.append(val)
    nested = ref_msg.get("message_item")
    if isinstance(nested, dict):
        for key in ("svr_id", "msg_id", "message_id", "client_id"):
            val = _extract_id_text(nested.get(key))
            if val and val not in ids:
                ids.append(val)
    return tuple(ids)


def _decode_quote(item: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    ref = item.get("ref_msg")
    if not isinstance(ref, dict):
        return "", ()
    parts: list[str] = []
    title = str(ref.get("title") or "").strip()
    if title:
        parts.append(title)
    nested = ref.get("message_item")
    if isinstance(nested, dict):
        ntype = nested.get("type")
        if ntype == ITEM_TEXT and isinstance(nested.get("text_item"), dict):
            ntext = str(nested["text_item"].get("text") or "").strip()
            if ntext:
                parts.append(ntext)
        elif ntype == ITEM_VOICE and isinstance(nested.get("voice_item"), dict):
            vtext = str(nested["voice_item"].get("text") or "").strip()
            if vtext:
                parts.append(vtext)
    return "\n".join(parts).strip(), _extract_ref_ids(ref)


def _decode_media_item(item: dict[str, Any]) -> InboundMedia | None:
    itype = item.get("type")
    if itype == ITEM_IMAGE and isinstance(item.get("image_item"), dict):
        body = item["image_item"]
        media = body.get("media") if isinstance(body.get("media"), dict) else {}
        return InboundMedia(
            kind="image",
            url=str(media.get("full_url") or "").strip(),
            query=str(media.get("encrypt_query_param") or "").strip(),
            key_b64=str(media.get("aes_key") or "").strip(),
            key_hex=str(body.get("aeskey") or "").strip(),
        )
    if itype == ITEM_VOICE and isinstance(item.get("voice_item"), dict):
        body = item["voice_item"]
        media = body.get("media") if isinstance(body.get("media"), dict) else {}
        return InboundMedia(
            kind="voice",
            url=str(media.get("full_url") or "").strip(),
            query=str(media.get("encrypt_query_param") or "").strip(),
            key_b64=str(media.get("aes_key") or "").strip(),
        )
    if itype == ITEM_FILE and isinstance(item.get("file_item"), dict):
        body = item["file_item"]
        media = body.get("media") if isinstance(body.get("media"), dict) else {}
        raw_len = str(body.get("len") or "").strip()
        size = int(raw_len) if raw_len.isdigit() else 0
        return InboundMedia(
            kind="file",
            url=str(media.get("full_url") or "").strip(),
            query=str(media.get("encrypt_query_param") or "").strip(),
            key_b64=str(media.get("aes_key") or "").strip(),
            file_name=str(body.get("file_name") or "").strip(),
            size=size,
        )
    if itype == ITEM_VIDEO and isinstance(item.get("video_item"), dict):
        body = item["video_item"]
        media = body.get("media") if isinstance(body.get("media"), dict) else {}
        return InboundMedia(
            kind="video",
            url=str(media.get("full_url") or "").strip(),
            query=str(media.get("encrypt_query_param") or "").strip(),
            key_b64=str(media.get("aes_key") or "").strip(),
        )
    return None


def decode_wire_message(raw: Any) -> InboundMessage | None:
    """Decode one ``getupdates`` wire message; returns None for bot echoes or incomplete payloads."""
    if not isinstance(raw, dict):
        return None
    msg_type = raw.get("message_type")
    if msg_type is not None and msg_type != MSG_TYPE_USER:
        return None
    items = raw.get("item_list")
    if items is None:
        items = []
    if not isinstance(items, list):
        raise ILinkError(CODE_BAD_RESPONSE, "iLink message item_list is not a list", retryable=True)
    if len(items) > MAX_MESSAGE_ITEMS:
        raise ILinkError(CODE_BAD_RESPONSE, "iLink answered too many items in a message", retryable=True)

    client_id = _extract_id_text(raw.get("client_id"))
    raw_msg_id = _extract_id_text(raw.get("message_id"))
    svr_id = _extract_id_text(raw.get("svr_id"))
    seq_val = _extract_id_text(raw.get("seq"))

    if client_id:
        stable_id = f"client:{client_id}"
    elif raw_msg_id:
        stable_id = f"message:{raw_msg_id}"
    elif svr_id:
        stable_id = f"svr:{svr_id}"
    elif seq_val:
        stable_id = f"seq:{seq_val}"
    else:
        return None

    from_user = str(raw.get("from_user_id") or "").strip()
    context_token = str(raw.get("context_token") or "").strip()
    if not from_user or not context_token:
        return None

    text_parts: list[str] = []
    voice_parts: list[str] = []
    media_list: list[InboundMedia] = []
    quote_text = ""
    ref_ids: list[str] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        q_text, q_refs = _decode_quote(item)
        if q_text and not quote_text:
            quote_text = q_text
        for rid in q_refs:
            if rid not in ref_ids:
                ref_ids.append(rid)
        itype = item.get("type")
        if itype == ITEM_TEXT and isinstance(item.get("text_item"), dict):
            txt = str(item["text_item"].get("text") or "")
            if txt:
                text_parts.append(txt)
        elif itype == ITEM_VOICE and isinstance(item.get("voice_item"), dict):
            vtxt = str(item["voice_item"].get("text") or "")
            if vtxt:
                voice_parts.append(vtxt)
        md = _decode_media_item(item)
        if md is not None:
            media_list.append(md)

    raw_ts = raw.get("create_time_ms")
    create_time_ms = int(raw_ts) if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) else 0

    return InboundMessage(
        msg_id=stable_id,
        raw_msg_id=raw_msg_id,
        svr_id=svr_id,
        client_id=client_id,
        from_user_id=from_user,
        context_token=context_token,
        create_time_ms=create_time_ms,
        text="\n".join(text_parts),
        voice_text="\n".join(voice_parts),
        quote=quote_text,
        ref_ids=tuple(ref_ids),
        media=tuple(media_list),
    )


def _check_ret(out: dict[str, Any], what: str, treat_minus_two_as_window: bool = False) -> None:
    if "ret" not in out:
        return
    val = out["ret"]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ILinkError(CODE_BAD_RESPONSE, f"iLink answered an invalid status for {what}", retryable=True)
    ret_int = int(val)
    if ret_int == 0:
        return
    if treat_minus_two_as_window and ret_int == -2:
        raise ILinkError(
            CODE_WINDOW_EXPIRED,
            "iLink rejected message with ret=-2 (24h reply window expired)",
            retryable=False,
            ret_code=-2,
        )
    raise ILinkError(CODE_PROTOCOL, f"iLink rejected {what} (ret={ret_int})", retryable=True, ret_code=ret_int)


def _extract_verify_url(out: dict[str, Any]) -> str:
    for field in _EXTERNAL_URL_FIELDS:
        val = out.get(field)
        if isinstance(val, str) and val.strip().startswith("https://"):
            return val.strip()
    return ""


class ILinkClient:
    """Thread-safe stateless iLink 3.0 HTTP client enforcing strict Tencent HTTPS boundaries."""

    def __init__(self, base_url: str = AUTH_ORIGIN, token: str = "", agent: str = "Covey/1.0.0"):
        self.base_url = validate_base_url(base_url or AUTH_ORIGIN)
        self.token = str(token or "").strip()
        self.agent = sanitize_bot_agent(agent)
        self._opener = urllib.request.build_opener(_NoRedirectHandler())

    def base_info(self) -> dict[str, str]:
        return {"channel_version": CLIENT_VERSION, "bot_agent": self.agent}

    def _open_request(self, req: urllib.request.Request, timeout: float):
        return self._opener.open(req, timeout=timeout)

    def _read_bounded(self, resp: Any, limit_bytes: int, label: str) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            block = resp.read(65536)
            if not block:
                break
            total += len(block)
            if total > limit_bytes:
                raise ILinkError(CODE_BAD_RESPONSE, f"{label} exceeded {limit_bytes} bytes", retryable=False)
            chunks.append(block)
        return b"".join(chunks)

    def _request_raw(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
        max_bytes: int,
        label: str,
    ) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with self._open_request(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200))
                if 300 <= status < 400:
                    raise ILinkError(CODE_REDIRECT_FORBIDDEN, f"HTTP {status} redirect rejected", retryable=False)
                raw = self._read_bounded(resp, max_bytes, label)
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return status, resp_headers, raw
        except ILinkError:
            raise
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            try:
                exc.close()
            except OSError:
                pass
            if 300 <= status < 400:
                raise ILinkError(CODE_REDIRECT_FORBIDDEN, f"HTTP {status} redirect rejected", retryable=False) from exc
            raise ILinkError(
                CODE_HTTP,
                f"{label} answered HTTP {status}",
                retryable=(status >= 500 or status == 429),
            ) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise ILinkError(CODE_TIMEOUT, f"{label} timed out", retryable=True) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise ILinkError(CODE_TIMEOUT, f"{label} timed out", retryable=True) from exc
            raise ILinkError(CODE_NETWORK, f"{label} network error", retryable=True) from exc
        except OSError as exc:
            raise ILinkError(CODE_NETWORK, f"{label} I/O error", retryable=True) from exc

    def _call_json(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        authed: bool,
        timeout: float,
        base_override: str = "",
    ) -> dict[str, Any]:
        origin = validate_base_url(base_override) if base_override else self.base_url
        url = f"{origin}/{path.lstrip('/')}"
        headers = {
            "iLink-App-Id": "bot",
            "iLink-App-ClientVersion": str(encode_client_version(CLIENT_VERSION)),
            "X-WECHAT-UIN": random_wechat_uin(),
        }
        payload: bytes | None = None
        if method == "POST":
            headers["Content-Type"] = "application/json"
            headers["AuthorizationType"] = "ilink_bot_token"
            payload = json.dumps(body or {}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if authed and self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        status, _, raw = self._request_raw(method, url, headers, payload, timeout, MAX_RESPONSE_BYTES, "iLink API")
        if status < 200 or status > 299:
            raise ILinkError(
                CODE_HTTP,
                f"iLink API answered HTTP {status}",
                retryable=(status >= 500 or status == 429),
            )
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ILinkError(CODE_BAD_RESPONSE, "iLink answered invalid JSON", retryable=True) from exc
        if not isinstance(decoded, dict):
            raise ILinkError(CODE_BAD_RESPONSE, "iLink answered non-object JSON", retryable=True)
        return decoded

    def begin_qr(self, local_tokens: list[str] | tuple[str, ...] = ()) -> QRCodeHandle:
        """Request a login QR code from ``AUTH_ORIGIN`` carrying up to the 10 most recent old tokens."""
        deduped: list[str] = []
        for tok in local_tokens:
            cleaned = str(tok or "").strip()
            if cleaned:
                if cleaned in deduped:
                    deduped.remove(cleaned)
                deduped.append(cleaned)
        recent = deduped[-MAX_LOCAL_TOKENS:]
        out = self._call_json(
            "POST",
            "ilink/bot/get_bot_qrcode?bot_type=3",
            {"local_token_list": recent},
            authed=False,
            timeout=API_TIMEOUT_SECONDS,
            base_override=AUTH_ORIGIN,
        )
        _check_ret(out, "get_bot_qrcode")
        qrcode = str(out.get("qrcode") or "").strip()
        content = str(out.get("qrcode_img_content") or "").strip()
        if not qrcode:
            raise ILinkError(CODE_BAD_RESPONSE, "iLink answered no QR code", retryable=True)
        valid_content = validate_weixin_url(content, "qrcode_img_content")
        return QRCodeHandle(qrcode=qrcode, content=valid_content)

    def poll_qr(
        self,
        qrcode: str,
        verify_code: str = "",
        base_url: str = "",
        wait_seconds: float = QR_POLL_TIMEOUT_SECONDS,
    ) -> QRStatus:
        """Poll ``get_qrcode_status`` covering all 8 standard states plus ``weixin110.qq.com`` verify."""
        origin = validate_base_url(base_url or AUTH_ORIGIN)
        query_params = {"qrcode": str(qrcode or "").strip()}
        if verify_code:
            query_params["verify_code"] = str(verify_code).strip()
        path = "ilink/bot/get_qrcode_status?" + urllib.parse.urlencode(query_params)
        try:
            out = self._call_json("GET", path, None, authed=False, timeout=wait_seconds, base_override=origin)
        except ILinkError as exc:
            if exc.code == CODE_TIMEOUT:
                return QRStatus(state=QR_WAIT)
            raise

        status = str(out.get("status") or "").strip()
        verify_url = _extract_verify_url(out)
        if status in _EXTERNAL_VERIFY_STATUSES or (verify_url and "weixin110.qq.com" in verify_url.lower()):
            checked = validate_external_verify_url(verify_url) if verify_url else ""
            return QRStatus(state=QR_EXTERNAL_VERIFY, verify_url=checked)
        if status in (QR_WAIT, QR_SCANNED, QR_EXPIRED, QR_NEED_CODE, QR_CODE_BLOCKED, QR_BOUND_ALREADY):
            return QRStatus(state=status)
        if status == QR_REDIRECT:
            redirect_base = validate_redirect_host(str(out.get("redirect_host") or ""))
            return QRStatus(state=QR_REDIRECT, redirect_base=redirect_base)
        if status == QR_CONFIRMED:
            token = str(out.get("bot_token") or "").strip()
            bot_id = str(out.get("ilink_bot_id") or "").strip()
            user_id = str(out.get("ilink_user_id") or "").strip()
            raw_base = str(out.get("baseurl") or "").strip()
            if not (token and bot_id and user_id and raw_base):
                raise ILinkError(CODE_BAD_RESPONSE, "iLink confirmed without complete credentials", retryable=True)
            valid_base = validate_base_url(raw_base)
            return QRStatus(
                state=QR_CONFIRMED,
                credentials=Credentials(token=token, bot_id=bot_id, user_id=user_id, base_url=valid_base),
            )
        raise ILinkError(CODE_BAD_RESPONSE, f"iLink answered unknown QR status: {status!r}", retryable=True)

    def notify_start(self) -> None:
        out = self._call_json(
            "POST",
            "ilink/bot/msg/notifystart",
            {"base_info": self.base_info()},
            authed=True,
            timeout=LIFECYCLE_TIMEOUT_SECONDS,
        )
        _check_ret(out, "notifystart")

    def notify_stop(self) -> None:
        out = self._call_json(
            "POST",
            "ilink/bot/msg/notifystop",
            {"base_info": self.base_info()},
            authed=True,
            timeout=LIFECYCLE_TIMEOUT_SECONDS,
        )
        _check_ret(out, "notifystop")

    def get_updates(self, cursor: str, timeout_seconds: float = DEFAULT_LONGPOLL_TIMEOUT_SECONDS) -> PollBatch:
        """Long-poll ``getupdates`` with dynamic timeout and ``errcode == -14`` replacement detection."""
        bounded_timeout = max(MIN_LONGPOLL_TIMEOUT_SECONDS, min(MAX_LONGPOLL_TIMEOUT_SECONDS, float(timeout_seconds)))
        try:
            out = self._call_json(
                "POST",
                "ilink/bot/getupdates",
                {"get_updates_buf": str(cursor or ""), "base_info": self.base_info()},
                authed=True,
                timeout=bounded_timeout,
            )
        except ILinkError as exc:
            if exc.code == CODE_TIMEOUT:
                return PollBatch(cursor=cursor, messages=(), next_timeout_seconds=bounded_timeout)
            raise

        errcode = out.get("errcode")
        if isinstance(errcode, (int, float)) and not isinstance(errcode, bool) and int(errcode) == -14:
            raise ILinkError(CODE_REPLACED, "errcode -14: iLink session replaced or revoked", retryable=False, ret_code=-14)
        _check_ret(out, "getupdates")

        next_cursor = str(out["get_updates_buf"]) if isinstance(out.get("get_updates_buf"), str) else cursor
        next_timeout = clamp_longpoll_timeout(out.get("longpolling_timeout_ms"))
        raw_msgs = out.get("msgs")
        if raw_msgs is None:
            raw_msgs = []
        if not isinstance(raw_msgs, list):
            raise ILinkError(CODE_BAD_RESPONSE, "iLink getupdates msgs is not a list", retryable=True)
        if len(raw_msgs) > MAX_POLL_MESSAGES:
            raise ILinkError(CODE_BAD_RESPONSE, "iLink answered too many messages in one poll", retryable=True)

        decoded: list[InboundMessage] = []
        for raw in raw_msgs:
            msg = decode_wire_message(raw)
            if msg is not None:
                decoded.append(msg)
        return PollBatch(cursor=next_cursor, messages=tuple(decoded), next_timeout_seconds=next_timeout)

    def _send_single_item(self, peer: str, context_token: str, client_id: str, item: dict[str, Any]) -> None:
        if not str(peer or "").strip() or not str(context_token or "").strip() or not str(client_id or "").strip():
            raise ILinkError(CODE_PROTOCOL, "incomplete sendmessage envelope", retryable=False)
        body = {
            "msg": {
                "from_user_id": "",
                "to_user_id": peer,
                "client_id": client_id,
                "message_type": MSG_TYPE_BOT,
                "message_state": MSG_STATE_FINISH,
                "item_list": [item],
                "context_token": context_token,
            },
            "base_info": self.base_info(),
        }
        out = self._call_json("POST", "ilink/bot/sendmessage", body, authed=True, timeout=API_TIMEOUT_SECONDS)
        errcode = out.get("errcode")
        if isinstance(errcode, (int, float)) and not isinstance(errcode, bool) and int(errcode) == -14:
            raise ILinkError(CODE_REPLACED, "errcode -14: iLink session replaced or revoked", retryable=False, ret_code=-14)
        _check_ret(out, "sendmessage", treat_minus_two_as_window=True)

    def send_text(self, peer: str, context_token: str, client_id: str, text: str) -> None:
        """Send one single-element text message via ``sendmessage``."""
        if not text:
            raise ILinkError(CODE_PROTOCOL, "text message must not be empty", retryable=False)
        self._send_single_item(peer, context_token, client_id, {"type": ITEM_TEXT, "text_item": {"text": text}})

    def send_image_item(self, peer: str, context_token: str, client_id: str, uploaded: UploadedMedia) -> None:
        """Send one single-element encrypted image message via ``sendmessage``."""
        item = {
            "type": ITEM_IMAGE,
            "image_item": {
                "media": {
                    "encrypt_query_param": uploaded.download_param,
                    "aes_key": uploaded.aes_key_b64,
                    "encrypt_type": 1,
                },
                "mid_size": uploaded.cipher_size,
            },
        }
        self._send_single_item(peer, context_token, client_id, item)

    def send_file_item(
        self,
        peer: str,
        context_token: str,
        client_id: str,
        uploaded: UploadedMedia,
        file_name: str,
    ) -> None:
        """Send one single-element encrypted file message via ``sendmessage``."""
        item = {
            "type": ITEM_FILE,
            "file_item": {
                "media": {
                    "encrypt_query_param": uploaded.download_param,
                    "aes_key": uploaded.aes_key_b64,
                    "encrypt_type": 1,
                },
                "file_name": file_name or "attachment.bin",
                "len": str(uploaded.raw_size),
            },
        }
        self._send_single_item(peer, context_token, client_id, item)

    def send_video_item(self, peer: str, context_token: str, client_id: str, uploaded: UploadedMedia) -> None:
        """Send one single-element encrypted video message via ``sendmessage``."""
        item = {
            "type": ITEM_VIDEO,
            "video_item": {
                "media": {
                    "encrypt_query_param": uploaded.download_param,
                    "aes_key": uploaded.aes_key_b64,
                    "encrypt_type": 1,
                },
                "video_size": uploaded.cipher_size,
            },
        }
        self._send_single_item(peer, context_token, client_id, item)

    def get_typing_ticket(self, peer: str, context_token: str) -> str:
        """Fetch ``typing_ticket`` from ``getconfig``."""
        if not str(peer or "").strip() or not str(context_token or "").strip():
            raise ILinkError(CODE_PROTOCOL, "incomplete getconfig request", retryable=False)
        out = self._call_json(
            "POST",
            "ilink/bot/getconfig",
            {"ilink_user_id": peer, "context_token": context_token, "base_info": self.base_info()},
            authed=True,
            timeout=API_TIMEOUT_SECONDS,
        )
        _check_ret(out, "getconfig")
        ticket = str(out.get("typing_ticket") or "").strip()
        if not ticket:
            raise ILinkError(CODE_BAD_RESPONSE, "iLink answered no typing_ticket", retryable=True)
        return ticket

    def send_typing(self, peer: str, ticket: str, on: bool) -> None:
        """Send typing pulse (``status=1``) or cancel typing (``status=2``)."""
        if not str(peer or "").strip() or not str(ticket or "").strip():
            raise ILinkError(CODE_PROTOCOL, "incomplete sendtyping request", retryable=False)
        out = self._call_json(
            "POST",
            "ilink/bot/sendtyping",
            {
                "ilink_user_id": peer,
                "typing_ticket": ticket,
                "status": TYPING_ON if on else TYPING_CANCEL,
                "base_info": self.base_info(),
            },
            authed=True,
            timeout=API_TIMEOUT_SECONDS,
        )
        _check_ret(out, "sendtyping")

    def get_upload_url(
        self,
        *,
        peer: str,
        filekey: str,
        media_type: int,
        raw_size: int,
        raw_md5: str,
        cipher_size: int,
        aes_key_hex: str,
    ) -> tuple[str, str]:
        """Call ``getuploadurl`` and return ``(upload_param, upload_full_url)``."""
        body = {
            "filekey": filekey,
            "media_type": int(media_type),
            "to_user_id": peer,
            "rawsize": int(raw_size),
            "rawfilemd5": raw_md5,
            "filesize": int(cipher_size),
            "no_need_thumb": True,
            "aeskey": aes_key_hex,
            "base_info": self.base_info(),
        }
        out = self._call_json("POST", "ilink/bot/getuploadurl", body, authed=True, timeout=API_TIMEOUT_SECONDS)
        errcode = out.get("errcode")
        if isinstance(errcode, (int, float)) and not isinstance(errcode, bool) and int(errcode) == -14:
            raise ILinkError(CODE_REPLACED, "errcode -14: iLink session replaced or revoked", retryable=False, ret_code=-14)
        _check_ret(out, "getuploadurl")
        upload_param = str(out.get("upload_param") or "").strip()
        full_url = str(out.get("upload_full_url") or "").strip()
        if full_url:
            full_url = validate_weixin_url(full_url, "upload_full_url")
        if not upload_param and not full_url:
            raise ILinkError(CODE_BAD_RESPONSE, "getuploadurl missing upload_param", retryable=True)
        return upload_param, full_url

    def upload_media(self, peer: str, data: bytes, media_type: int, crypto_mod: Any) -> UploadedMedia:
        """Encrypt ``data`` with a fresh AES-128-ECB key, call ``getuploadurl``, and POST to CDN."""
        raw_bytes = bytes(data)
        if len(raw_bytes) > MAX_MEDIA_BYTES:
            raise ILinkError(CODE_PROTOCOL, f"outbound media exceeds {MAX_MEDIA_BYTES} bytes", retryable=False)
        aes_key = os.urandom(16)
        aes_key_hex = aes_key.hex()
        filekey = secrets.token_hex(16)
        ciphertext = crypto_mod.encrypt_aes_ecb(raw_bytes, aes_key)
        raw_md5 = hashlib.md5(raw_bytes).hexdigest()
        upload_param, full_url = self.get_upload_url(
            peer=peer,
            filekey=filekey,
            media_type=media_type,
            raw_size=len(raw_bytes),
            raw_md5=raw_md5,
            cipher_size=len(ciphertext),
            aes_key_hex=aes_key_hex,
        )
        if full_url:
            upload_url = full_url
        else:
            qs = urllib.parse.urlencode({"encrypted_query_param": upload_param, "filekey": filekey})
            upload_url = validate_weixin_url(f"{CDN_ORIGIN}/upload?{qs}", "CDN upload URL")

        status, resp_headers, _ = self._request_raw(
            "POST",
            upload_url,
            {"Content-Type": "application/octet-stream"},
            ciphertext,
            MEDIA_TIMEOUT_SECONDS,
            MAX_RESPONSE_BYTES,
            "iLink CDN upload",
        )
        if status < 200 or status > 299:
            raise ILinkError(CODE_HTTP, f"CDN upload answered HTTP {status}", retryable=(status >= 500))
        download_param = str(resp_headers.get("x-encrypted-param") or "").strip()
        if not download_param:
            raise ILinkError(CODE_BAD_RESPONSE, "CDN upload missing x-encrypted-param header", retryable=True)
        return UploadedMedia(
            filekey=filekey,
            download_param=download_param,
            aes_key_b64=crypto_mod.encode_outbound_aes_key(aes_key),
            raw_size=len(raw_bytes),
            cipher_size=len(ciphertext),
        )

    def media_download_url(self, media: InboundMedia) -> str:
        """Resolve and strictly validate a Tencent CDN download URL for ``media``."""
        if media.url:
            return validate_weixin_url(media.url, "media full_url")
        if not media.query:
            raise ILinkError(CODE_PROTOCOL, "media item has neither full_url nor encrypt_query_param", retryable=False)
        qs = urllib.parse.urlencode({"encrypted_query_param": media.query})
        return validate_weixin_url(f"{CDN_ORIGIN}/download?{qs}", "CDN download URL")

    def download_media(self, media: InboundMedia, crypto_mod: Any) -> bytes:
        """Download encrypted media from Tencent CDN (no Bearer header, no redirects) and decrypt."""
        url = self.media_download_url(media)
        key = crypto_mod.parse_media_key(key_hex=media.key_hex, key_b64=media.key_b64)
        status, _, raw = self._request_raw(
            "GET",
            url,
            {},
            None,
            MEDIA_TIMEOUT_SECONDS,
            MAX_MEDIA_BYTES + AES_BLOCK_SIZE,
            "iLink CDN download",
        )
        if status < 200 or status > 299:
            raise ILinkError(CODE_HTTP, f"CDN download answered HTTP {status}", retryable=(status >= 500))
        plain = crypto_mod.decrypt_aes_ecb(raw, key)
        if len(plain) > MAX_MEDIA_BYTES:
            raise ILinkError(CODE_BAD_RESPONSE, f"decrypted media exceeds {MAX_MEDIA_BYTES} bytes", retryable=False)
        return plain


def guess_mime_and_ext(data: bytes, file_name: str = "") -> tuple[str, str]:
    """Detect image/file MIME type and extension from magic bytes or filename."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if data.startswith(b"%PDF-"):
        return "application/pdf", ".pdf"
    if file_name:
        ext = Path(file_name).suffix.lower()
        mime, _ = mimetypes.guess_type(file_name)
        return mime or "application/octet-stream", ext or ".bin"
    return "application/octet-stream", ".bin"
