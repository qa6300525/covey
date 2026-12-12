"""Sealed credential storage for plugins and shared account connections.

Enforces ``O_NOFOLLOW | O_NONBLOCK`` regular-file owner-only ``0o600`` checks on every read, derives per-scope
keys with pure-stdlib HKDF-SHA256 from ``credentials/master.key``, and seals payloads with AES-256-GCM by importing
``cryptography`` lazily inside encrypt/decrypt functions so core import stays standard-library only. Fails closed
when ``cryptography`` is missing (never falls back to plaintext) and provides Fail-Closed ``SetConfigClearing``.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import stat
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from covey.core import plugin_cache, plugin_schema, plugin_store
from covey.core.file_lock import file_lock
from covey.core.plugin_manifest import Manifest, SecretSpec
from covey.core.state import atomic_write_bytes, ensure_private_dir, read_for_write, update_json

ENVELOPE_VERSION = 1
CIPHER_NAME = "aes256gcm-hkdf-v1"
MASTER_KEY_BYTES = 32
NONCE_BYTES = 12
HKDF_SALT = b"covey-plugin-secrets-v1"
MIN_HINT_LENGTH = 12


class CredentialError(RuntimeError):
    """Base error for sealed plugin credential operations."""


class CredentialPermissionError(CredentialError):
    """Raised when a secret or key file fails owner, regular-file, symlink, hardlink or 0o600 checks."""


class CryptoUnavailableError(CredentialError):
    """Raised when cryptography is not installed and a sealed credential must be encrypted or decrypted."""


class SecretEnvelopeError(CredentialError):
    """Raised when a sealed envelope is corrupted, tampered with, or bound to a different scope."""


def open_private_file_read(path: Path) -> bytes:
    """Open ``path`` safely with ``O_NOFOLLOW | O_NONBLOCK`` and verify owner-only ``0o600`` regular file."""
    target = Path(path)
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise CredentialPermissionError(f"无法安全打开凭据文件 {target.name}（可能是符号链接或权限异常）: {exc}") from exc
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise CredentialPermissionError(f"凭据文件 {target.name} 不是普通文件，已拒绝读取")
        if info.st_uid != os.getuid():
            raise CredentialPermissionError(f"凭据文件 {target.name} 属主不是当前用户，请检查所有权后重试")
        if info.st_mode & 0o077:
            raise CredentialPermissionError(
                f"凭据文件 {target.name} 权限过宽（当前 {oct(stat.S_IMODE(info.st_mode))}），请执行 chmod 600 修复"
            )
        if info.st_nlink != 1:
            raise CredentialPermissionError(f"凭据文件 {target.name} 存在硬链接（nlink={info.st_nlink}），已拒绝读取")
        return handle.read()


def read_external_token_file(path: Path) -> str:
    """Read an external ``0o600`` read-only token file (for example a private market auth token)."""
    raw = open_private_file_read(path)
    return raw.decode("utf-8").strip()


def _hkdf_sha256(master_key: bytes, scope: str) -> bytes:
    prk = hmac.new(HKDF_SALT, master_key, hashlib.sha256).digest()
    info = scope.encode("utf-8") + b"\x01"
    return hmac.new(prk, info, hashlib.sha256).digest()


def _load_aesgcm():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise CryptoUnavailableError(
            "当前 Python 环境缺少 cryptography 依赖，无法加密或解密密封凭据；请先安装 cryptography（绝不退回明文保存）"
        ) from exc
    return AESGCM


def ensure_master_key(paths: plugin_store.PluginPaths) -> bytes:
    """Load or atomically create the 32-byte ``0o600`` master key under ``credentials/master.key``."""
    ensure_private_dir(paths.credentials_dir)
    key_path = paths.master_key_file
    lock_path = paths.credentials_dir / "master.lock"
    with file_lock(lock_path):
        if key_path.exists() or key_path.is_symlink():
            raw = open_private_file_read(key_path)
            if len(raw) != MASTER_KEY_BYTES:
                raise SecretEnvelopeError(f"主密钥长度异常（期望 {MASTER_KEY_BYTES} 字节，实际 {len(raw)} 字节）")
            return raw
        key = os.urandom(MASTER_KEY_BYTES)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            fd = os.open(key_path, flags, 0o600)
        except FileExistsError:
            raw = open_private_file_read(key_path)
            if len(raw) != MASTER_KEY_BYTES:
                raise SecretEnvelopeError("主密钥长度异常") from None
            return raw
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(key)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            try:
                key_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return key


def seal_payload(paths: plugin_store.PluginPaths, scope: str, payload: Mapping[str, Any]) -> bytes:
    """Encrypt ``payload`` into a JSON AES-256-GCM envelope bound via AAD to ``scope``."""
    aesgcm_cls = _load_aesgcm()
    master = ensure_master_key(paths)
    subkey = _hkdf_sha256(master, scope)
    nonce = os.urandom(NONCE_BYTES)
    plaintext = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    aad = f"{scope}:v{ENVELOPE_VERSION}".encode("utf-8")
    ciphertext = aesgcm_cls(subkey).encrypt(nonce, plaintext, aad)
    envelope = {
        "version": ENVELOPE_VERSION,
        "cipher": CIPHER_NAME,
        "scope": scope,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }
    return (json.dumps(envelope, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def unseal_payload(paths: plugin_store.PluginPaths, scope: str, raw: bytes) -> dict[str, Any]:
    """Verify envelope metadata, authenticate AAD against ``scope`` and decrypt payload."""
    aesgcm_cls = _load_aesgcm()
    try:
        envelope = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SecretEnvelopeError(f"凭据信封格式损坏: {exc}") from exc
    if not isinstance(envelope, dict):
        raise SecretEnvelopeError("凭据信封必须是 JSON 对象")
    if envelope.get("version") != ENVELOPE_VERSION or envelope.get("cipher") != CIPHER_NAME:
        raise SecretEnvelopeError(f"不支持的凭据信封版本或算法: {envelope.get('cipher')!r}")
    if envelope.get("scope") != scope:
        raise SecretEnvelopeError(f"凭据信封作用域不匹配（期望 {scope}，实际 {envelope.get('scope')!r}）")
    try:
        nonce = base64.b64decode(envelope["nonce"], validate=True)
        ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
    except (KeyError, ValueError, TypeError) as exc:
        raise SecretEnvelopeError(f"凭据信封编码损坏: {exc}") from exc
    master = ensure_master_key(paths)
    subkey = _hkdf_sha256(master, scope)
    aad = f"{scope}:v{ENVELOPE_VERSION}".encode("utf-8")
    try:
        plaintext = aesgcm_cls(subkey).decrypt(nonce, ciphertext, aad)
    except Exception as exc:  # noqa: BLE001 - cryptography raises InvalidTag
        raise SecretEnvelopeError("凭据解密校验失败（密钥不匹配或文件被篡改）") from exc
    try:
        decoded = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SecretEnvelopeError(f"解密后的凭据内容损坏: {exc}") from exc
    if not isinstance(decoded, dict):
        raise SecretEnvelopeError("解密后的凭据内容必须是对象")
    return decoded


def secret_hint(value: str) -> str:
    """Return masked last-4 hint for display, or ``''`` when shorter than 12 characters."""
    if not isinstance(value, str) or len(value) < MIN_HINT_LENGTH:
        return ""
    return "…" + value[-4:]


def describe_secrets(declared: Sequence[SecretSpec], stored: Mapping[str, str]) -> list[dict[str, Any]]:
    """Return write-only metadata ``{key, title, managed_by, required, set, hint}`` without plaintext."""
    out: list[dict[str, Any]] = []
    for item in declared:
        val = stored.get(item.key)
        is_set = isinstance(val, str) and bool(val)
        out.append({
            "key": item.key,
            "title": item.title,
            "managed_by": item.managed_by,
            "required": item.required,
            "set": is_set,
            "hint": secret_hint(val) if is_set else "",
        })
    return out


def _shred_file(path: Path) -> bool:
    if not path.exists() and not path.is_symlink():
        return False
    if path.is_symlink():
        path.unlink(missing_ok=True)
        return True
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            size = os.fstat(fd).st_size
            if size > 0:
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b"\x00" * size)
                os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass
    path.unlink(missing_ok=True)
    return True


def _write_sealed_file(path: Path, data: bytes) -> None:
    ensure_private_dir(path.parent)
    atomic_write_bytes(path, data, prefix=f".{path.name}.", notify=False)
    os.chmod(path, 0o600)


# --- Plugin-scoped secrets (credentials/plugins/<plugin_id>.enc) ---


def read_plugin_secrets(paths: plugin_store.PluginPaths, plugin_id: str) -> dict[str, str]:
    """Decrypt and return a plugin's sealed secrets, or ``{}`` when no secret file exists."""
    target = paths.plugin_secret_file(plugin_id)
    scope = f"plugin:{plugin_id}"
    try:
        raw = open_private_file_read(target)
    except FileNotFoundError:
        return {}
    decoded = unseal_payload(paths, scope, raw)
    return {str(k): str(v) for k, v in decoded.items() if isinstance(v, str)}


def write_plugin_secrets(paths: plugin_store.PluginPaths, plugin_id: str,
                         updates: Mapping[str, str | None], *, keep_empty: bool = False) -> dict[str, dict[str, Any]]:
    """Merge ``updates`` into ``credentials/plugins/<plugin_id>.enc``; ``None`` deletes a key.

    Returns masked ``{key: {set, hint}}`` metadata and never echoes plaintext.
    """
    target = paths.plugin_secret_file(plugin_id)
    ensure_private_dir(paths.plugin_secrets_dir)
    lock_path = target.with_name(f"{plugin_id}.lock")
    scope = f"plugin:{plugin_id}"
    with file_lock(lock_path):
        current = read_plugin_secrets(paths, plugin_id)
        for key, value in updates.items():
            if value is None:
                current.pop(key, None)
            elif value == "" and keep_empty:
                continue
            else:
                current[str(key)] = str(value)
        if not current:
            _shred_file(target)
        else:
            sealed = seal_payload(paths, scope, current)
            _write_sealed_file(target, sealed)
        return {k: {"set": True, "hint": secret_hint(v)} for k, v in current.items()}


def clear_plugin_secret_keys(paths: plugin_store.PluginPaths, plugin_id: str, keys: Iterable[str]) -> list[str]:
    """Delete specified keys from ``credentials/plugins/<plugin_id>.enc``; return actually cleared keys."""
    key_list = [str(k) for k in keys]
    if not key_list:
        return []
    target = paths.plugin_secret_file(plugin_id)
    ensure_private_dir(paths.plugin_secrets_dir)
    lock_path = target.with_name(f"{plugin_id}.lock")
    scope = f"plugin:{plugin_id}"
    with file_lock(lock_path):
        if not target.exists() and not target.is_symlink():
            return []
        current = read_plugin_secrets(paths, plugin_id)
        cleared = [k for k in key_list if k in current]
        if not cleared:
            return []
        for k in cleared:
            current.pop(k, None)
        if not current:
            _shred_file(target)
        else:
            sealed = seal_payload(paths, scope, current)
            _write_sealed_file(target, sealed)
        return cleared


def shred_plugin_secrets(paths: plugin_store.PluginPaths, plugin_id: str) -> bool:
    """Zero-overwrite and unlink ``credentials/plugins/<plugin_id>.enc`` under lock."""
    target = paths.plugin_secret_file(plugin_id)
    ensure_private_dir(paths.plugin_secrets_dir)
    lock_path = target.with_name(f"{plugin_id}.lock")
    with file_lock(lock_path):
        return _shred_file(target)


# --- Connection-scoped secrets (credentials/connections/<connection_id>.enc) ---


def read_connection_secrets(paths: plugin_store.PluginPaths, connection_id: str) -> dict[str, Any]:
    """Decrypt and return sealed credentials for ``connection_id``, or ``{}`` when absent."""
    target = paths.connection_secret_file(connection_id)
    scope = f"connection:{connection_id}"
    try:
        raw = open_private_file_read(target)
    except FileNotFoundError:
        return {}
    return unseal_payload(paths, scope, raw)


def write_connection_secrets(paths: plugin_store.PluginPaths, connection_id: str,
                             payload: Mapping[str, Any]) -> None:
    """Encrypt and write sealed credentials for ``connection_id`` under lock."""
    target = paths.connection_secret_file(connection_id)
    ensure_private_dir(paths.connection_secrets_dir)
    lock_path = target.with_name(f"{target.stem}.lock")
    scope = f"connection:{connection_id}"
    with file_lock(lock_path):
        sealed = seal_payload(paths, scope, payload)
        _write_sealed_file(target, sealed)


def shred_connection_secrets(paths: plugin_store.PluginPaths, connection_id: str) -> bool:
    """Zero-overwrite and unlink ``credentials/connections/<connection_id>.enc`` under lock."""
    target = paths.connection_secret_file(connection_id)
    ensure_private_dir(paths.connection_secrets_dir)
    lock_path = target.with_name(f"{target.stem}.lock")
    with file_lock(lock_path):
        return _shred_file(target)


# --- Fail-Closed SetConfigClearing ---


def save_config_with_clearing(
    paths: plugin_store.PluginPaths,
    plugin_id: str,
    manifest: Manifest,
    new_config: dict[str, Any],
    *,
    secret_updates: Mapping[str, str | None] | None = None,
    require_required: bool = True,
) -> tuple[dict[str, Any], list[str]]:
    """Validate and save plugin configuration, clearing bound secrets FIRST (Fail-Closed).

    When a field declaring ``clears_secrets`` changes (for example an upstream ``base_url``), the bound sealed
    secrets are deleted and persisted to disk *before* ``config/<plugin_id>.json`` is updated. Any failure while
    clearing secrets aborts the entire save so old secrets can never be sent to a new host.
    """
    schema = manifest.configuration()
    normalized, errors = plugin_schema.validate_config(schema, new_config, require_required=require_required)
    if errors:
        raise ValueError("；".join(errors))

    cfg_path = paths.plugin_config_file(plugin_id)
    ensure_private_dir(paths.config_dir)
    ensure_private_dir(paths.plugin_secrets_dir)
    lock_path = cfg_path.with_name(f"{plugin_id}.lock")

    with plugin_cache.writing(), file_lock(lock_path):
        old_config = read_for_write(cfg_path, expect=dict)
        to_clear = plugin_schema.clears_secrets_for_change(schema, old_config, normalized)
        cleared: list[str] = []
        if to_clear:
            cleared = clear_plugin_secret_keys(paths, plugin_id, to_clear)
        if secret_updates:
            write_plugin_secrets(paths, plugin_id, secret_updates, keep_empty=True)
        saved = update_json(cfg_path, lambda _old: dict(normalized), ensure_ascii=False, indent=2)
    return saved, cleared
