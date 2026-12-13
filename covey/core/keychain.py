"""macOS security-session and login-keychain health checks, error classification and stale-session detection.

Read-only queries against Security.framework (SessionGetInfo, SecKeychainCopyDefault, SecKeychainGetStatus):
never prompts for a password, never reads or prints any keychain item or credential, and returns None on
non-macOS platforms. Standard library only so the Manager, Bridge and task runners can all share it.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import re
import sys
import threading
import time

# Security/AuthSession.h (callerSecuritySession = -1; SessionAttributeBits).
_CALLER_SECURITY_SESSION = -1
_SESSION_HAS_GRAPHIC_ACCESS = 0x0010
_SESSION_IS_REMOTE = 0x1000

# Security/SecKeychain.h (SecKeychainStatus bits & common OSStatus error codes).
_SEC_UNLOCK_STATE_STATUS = 0x1
_SEC_READ_PERM_STATUS = 0x2
_ERR_SEC_AUTH_FAILED = -25293
_ERR_SEC_NO_DEFAULT_KEYCHAIN = -25307
_ERR_SEC_INTERACTION_NOT_ALLOWED = -25308

_KEYCHAIN_RE = re.compile(
    r"keychain\s+get\s+failed\s*:\s*keychain\s+(?:not\s+initialized|access\s+blocked|is\s+locked)"
    r"|keychain\s+not\s+initialized"
    r"|keychain\s+access\s+blocked"
    r"|sdk\s+app\s+keychain\s+item\s+unavailable"
    r"|user\s+interaction\s+is\s+not\s+allowed"
    r"|the\s+specified\s+keychain\s+could\s+not\s+be\s+found"
    r"|no\s+default\s+keychain"
    r"|seckeychain[^\n]{0,80}(?:not\s+initialized|locked|not\s+allowed|unavailable|-25308|-25307|-25293)",
    re.I,
)

# Persisted runtime-error grace: require repeated local keychain failures so one isolated blip never restarts Bridge.
RUNTIME_ERROR_MAX_AGE = 600.0
RUNTIME_ERROR_MIN_COUNT = 2

# Error types from Feishu/HTTP/remote APIs that must never be reclassified as local macOS keychain failures.
_REMOTE_ERROR_TYPES = frozenset({
    "rate_limit", "auth", "authentication", "authorization", "permission",
    "network", "validation", "api", "business", "policy",
})
_LOCAL_CLI_ERROR_TYPES = frozenset({"", "internal", "cli"})

_REASON_WORDS = {
    "session_mismatch": "Bridge 仍停留在旧的 macOS 桌面会话中，登录钥匙串会话已失效",
    "keychain_unavailable": "Bridge 当前进程无法访问已解锁的 macOS 登录钥匙串",
    "keychain_error": "Bridge 持续遇到 macOS 钥匙串读写错误（如 keychain not initialized / access blocked）",
}

_SECURITY_LOCK = threading.Lock()
_SECURITY_INIT = False
_SECURITY_LIB = None
_CF_LIB = None

_RUNTIME_LOCK = threading.Lock()
_RUNTIME_ERROR: dict | None = None


def is_keychain_error(text: object) -> bool:
    """Whether ``text`` reports a macOS/OS keychain session failure (never generic OAuth expiry or network errors)."""
    if not text:
        return False
    return _KEYCHAIN_RE.search(str(text)) is not None


def is_local_cli_keychain_error(payload=None, *, text: object = "", returncode: int = 1,
                                local_cli: bool = True) -> bool:
    """Whether a failure came from a local macOS CLI keychain error (never a remote Feishu/HTTP/SDK error).

    Always returns False on non-macOS platforms so Linux/other hosts keep exact baseline error classification.
    Rejects any payload carrying a non-zero Feishu API code, HTTP status code, exit code 3 (remote auth),
    remote error type (permission/auth/network/api/validation/rate_limit/business/policy), or SDK transport.
    """
    if sys.platform != "darwin" or not local_cli or returncode == 3:
        return False
    if isinstance(payload, dict):
        error = payload.get("error") or payload
        error = error if isinstance(error, dict) else {}
        code = str(error.get("code") or payload.get("code") or "").strip()
        status = str(error.get("status_code") or error.get("status") or payload.get("status_code") or "").strip()
        if code not in ("", "0") or status not in ("", "0"):
            return False
        kind = str(error.get("type") or "").strip().lower()
        subtype = str(error.get("subtype") or "").strip().lower()
        if kind in _REMOTE_ERROR_TYPES:
            return False
        if kind not in _LOCAL_CLI_ERROR_TYPES and subtype != "storage":
            return False
        message = str(error.get("message") or error.get("msg") or payload.get("msg") or "")
        return is_keychain_error(message)
    return is_keychain_error(text)


def error_kind(text: object) -> str:
    """Coarse safe category for a keychain failure string; never echoes raw stderr or secret material."""
    low = str(text or "").lower()
    if "not initialized" in low:
        return "not_initialized"
    if "access blocked" in low or "interaction is not allowed" in low or "-25308" in low:
        return "access_blocked"
    if "no default keychain" in low or "could not be found" in low or "-25307" in low:
        return "no_default_keychain"
    if "locked" in low:
        return "locked"
    return "unavailable"


def note_runtime_error(detail: object = "", *, source: str = "", now: float | None = None) -> None:
    """Record a process-local macOS keychain error observed by a local CLI call (counts and kind only, no raw text)."""
    global _RUNTIME_ERROR
    if sys.platform != "darwin":
        return
    stamp = time.time() if now is None else float(now)
    kind = error_kind(detail)
    src = str(source or "cli")[:32]
    with _RUNTIME_LOCK:
        cur = _RUNTIME_ERROR
        if cur is None or stamp - float(cur.get("last_at") or 0) > RUNTIME_ERROR_MAX_AGE:
            _RUNTIME_ERROR = {"kind": kind, "source": src, "count": 1, "first_at": stamp, "last_at": stamp}
        else:
            _RUNTIME_ERROR = {
                "kind": kind,
                "source": src,
                "count": int(cur.get("count") or 0) + 1,
                "first_at": float(cur.get("first_at") or stamp),
                "last_at": stamp,
            }


def clear_runtime_error() -> None:
    """Clear the process-local keychain error marker once a keychain-backed CLI/SDK call succeeds."""
    global _RUNTIME_ERROR
    with _RUNTIME_LOCK:
        _RUNTIME_ERROR = None


def runtime_error(*, now: float | None = None, max_age: float = RUNTIME_ERROR_MAX_AGE) -> dict | None:
    """The active process-local keychain error summary if observed within ``max_age`` seconds, else None."""
    stamp = time.time() if now is None else float(now)
    with _RUNTIME_LOCK:
        cur = _RUNTIME_ERROR
        if cur is None:
            return None
        if stamp - float(cur.get("last_at") or 0) > max_age:
            return None
        return dict(cur)


def _load_darwin_security():
    """Load Security.framework and CoreFoundation once on macOS; returns (sec, cf) or (None, None)."""
    global _SECURITY_INIT, _SECURITY_LIB, _CF_LIB
    if _SECURITY_INIT:
        return _SECURITY_LIB, _CF_LIB
    with _SECURITY_LOCK:
        if _SECURITY_INIT:
            return _SECURITY_LIB, _CF_LIB
        _SECURITY_INIT = True
        if sys.platform != "darwin":
            return None, None
        try:
            sec = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
            cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            sec.SessionGetInfo.argtypes = [ctypes.c_int32, ctypes.POINTER(ctypes.c_uint32),
                                           ctypes.POINTER(ctypes.c_uint32)]
            sec.SessionGetInfo.restype = ctypes.c_int32
            sec.SecKeychainCopyDefault.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
            sec.SecKeychainCopyDefault.restype = ctypes.c_int32
            sec.SecKeychainGetStatus.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            sec.SecKeychainGetStatus.restype = ctypes.c_int32
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            cf.CFRelease.restype = None
            _SECURITY_LIB, _CF_LIB = sec, cf
        except (OSError, AttributeError):
            _SECURITY_LIB, _CF_LIB = None, None
        return _SECURITY_LIB, _CF_LIB


_NON_FAILURE_REASONS = frozenset({"probe_unavailable", "no_keychain_dir"})


def _has_keychain_dir() -> bool:
    home = os.environ.get("HOME")
    base = Path(home) if home else Path.home()
    return (base / "Library" / "Keychains").exists()


def _osstatus_reason(code: int) -> str:
    if code == _ERR_SEC_NO_DEFAULT_KEYCHAIN:
        return "no_default_keychain" if _has_keychain_dir() else "no_keychain_dir"
    if code == _ERR_SEC_INTERACTION_NOT_ALLOWED:
        return "interaction_not_allowed"
    if code == _ERR_SEC_AUTH_FAILED:
        return "auth_failed"
    return f"osstatus_{code}"


def session_info(*, include_runtime: bool = False, now: float | None = None) -> dict | None:
    """Read-only macOS security-session and default-keychain status; None on non-macOS platforms."""
    if sys.platform != "darwin":
        return None
    sec, cf = _load_darwin_security()
    if sec is None or cf is None:
        info = {
            "ok": False,
            "reason": "probe_unavailable",
            "has_graphic_access": None,
            "graphic_access_verified": False,
        }
    else:
        sid = ctypes.c_uint32(0)
        attrs = ctypes.c_uint32(0)
        sess_rc = int(sec.SessionGetInfo(_CALLER_SECURITY_SESSION, ctypes.byref(sid), ctypes.byref(attrs)))
        kc = ctypes.c_void_p()
        copy_rc = int(sec.SecKeychainCopyDefault(ctypes.byref(kc)))
        status_bits = ctypes.c_uint32(0)
        get_rc = -1
        try:
            if copy_rc == 0 and kc.value:
                get_rc = int(sec.SecKeychainGetStatus(kc, ctypes.byref(status_bits)))
        finally:
            if kc.value:
                cf.CFRelease(kc)
        unlocked = copy_rc == 0 and get_rc == 0 and bool(status_bits.value & _SEC_UNLOCK_STATE_STATUS)
        readable = copy_rc == 0 and get_rc == 0 and bool(status_bits.value & _SEC_READ_PERM_STATUS)
        ok = unlocked and readable
        if ok:
            reason = "ok"
        elif copy_rc != 0:
            reason = _osstatus_reason(copy_rc)
        elif get_rc != 0:
            reason = _osstatus_reason(get_rc)
        elif not unlocked:
            reason = "locked"
        else:
            reason = "unreadable"
        if sess_rc == 0:
            session_fields = {
                "session_id": int(sid.value),
                "has_graphic_access": bool(attrs.value & _SESSION_HAS_GRAPHIC_ACCESS),
                "graphic_access_verified": True,
                "is_remote": bool(attrs.value & _SESSION_IS_REMOTE),
            }
        else:
            session_fields = {
                "has_graphic_access": None,
                "graphic_access_verified": False,
            }
        info = {
            "ok": ok,
            "unlocked": unlocked,
            "readable": readable,
            "reason": reason,
            **session_fields,
        }
    if include_runtime:
        err = runtime_error(now=now)
        if err is not None:
            info["runtime_error"] = err
    return info


def is_session_broken(stderr: object = "", *, now: float | None = None) -> bool:
    """Whether the current macOS process is experiencing a local keychain session failure (vs a real OAuth logout).

    Always returns False on non-macOS platforms. Never consults Feishu/lark-cli runtime markers so an
    unrelated CLI error cannot reclassify a Harness's own OAuth expiry.
    """
    if sys.platform != "darwin":
        return False
    if is_keychain_error(stderr):
        return True
    info = session_info(include_runtime=False, now=now)
    if not isinstance(info, dict):
        return False
    return info.get("ok") is False and info.get("reason") not in _NON_FAILURE_REASONS


def stale_session_reason(manager_info, bridge_info, *, now: float | None = None) -> str | None:
    """Why a running Bridge should be replaced into the Manager's macOS GUI session, or None.

    Never returns a reason unless the Manager itself holds an unlocked, readable keychain session with
    explicitly verified GUI (Aqua) graphic access (``has_graphic_access is True``), preventing restarts
    while the Mac is locked, when Manager is outside Aqua, or when graphic access could not be verified.
    """
    if not isinstance(manager_info, dict) or not isinstance(bridge_info, dict):
        return None
    if manager_info.get("ok") is not True or manager_info.get("has_graphic_access") is not True:
        return None
    mgr_sid = manager_info.get("session_id")
    brg_sid = bridge_info.get("session_id")
    if (isinstance(mgr_sid, int) and not isinstance(mgr_sid, bool) and mgr_sid > 0
            and isinstance(brg_sid, int) and not isinstance(brg_sid, bool) and brg_sid > 0
            and brg_sid != mgr_sid):
        return "session_mismatch"
    if bridge_info.get("ok") is False and bridge_info.get("reason") not in _NON_FAILURE_REASONS:
        return "keychain_unavailable"
    err = bridge_info.get("runtime_error")
    if isinstance(err, dict):
        stamp = time.time() if now is None else float(now)
        count = int(err.get("count") or 0)
        last_at = float(err.get("last_at") or 0)
        if count >= RUNTIME_ERROR_MIN_COUNT and stamp - last_at <= RUNTIME_ERROR_MAX_AGE:
            return "keychain_error"
    return None


def reason_words(reason: str) -> str:
    """Plain Chinese explanation of a ``stale_session_reason`` code for logs, diagnostics and notices."""
    return _REASON_WORDS.get(str(reason or ""), "macOS 钥匙串访问会话异常")
