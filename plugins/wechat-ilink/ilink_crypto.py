"""AES-128-ECB + PKCS#7 media cryptography and iLink key decoding.

Uses ``cryptography`` when installed inside the plugin's isolated virtual environment and falls back
to a pure-Python FIPS-197 AES-128 implementation so unit tests and minimal runtimes work without
external wheels.
"""
from __future__ import annotations

import base64
import binascii
import re

try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    _HAS_CRYPTOGRAPHY = True
except ImportError:
    Cipher = None  # type: ignore[assignment]
    algorithms = None  # type: ignore[assignment]
    modes = None  # type: ignore[assignment]
    _HAS_CRYPTOGRAPHY = False

AES_BLOCK_SIZE = 16
AES_KEY_SIZE = 16
_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")

# FIPS-197 AES S-box, inverse S-box, and round constants.
_SBOX = (
    0x63, 0x7C, 0x77, 0x7B, 0xF2, 0x6B, 0x6F, 0xC5, 0x30, 0x01, 0x67, 0x2B, 0xFE, 0xD7, 0xAB, 0x76,
    0xCA, 0x82, 0xC9, 0x7D, 0xFA, 0x59, 0x47, 0xF0, 0xAD, 0xD4, 0xA2, 0xAF, 0x9C, 0xA4, 0x72, 0xC0,
    0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
    0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
    0x09, 0x83, 0x2C, 0x1A, 0x1B, 0x6E, 0x5A, 0xA0, 0x52, 0x3B, 0xD6, 0xB3, 0x29, 0xE3, 0x2F, 0x84,
    0x53, 0xD1, 0x00, 0xED, 0x20, 0xFC, 0xB1, 0x5B, 0x6A, 0xCB, 0xBE, 0x39, 0x4A, 0x4C, 0x58, 0xCF,
    0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
    0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
    0xCD, 0x0C, 0x13, 0xEC, 0x5F, 0x97, 0x44, 0x17, 0xC4, 0xA7, 0x7E, 0x3D, 0x64, 0x5D, 0x19, 0x73,
    0x60, 0x81, 0x4F, 0xDC, 0x22, 0x2A, 0x90, 0x88, 0x46, 0xEE, 0xB8, 0x14, 0xDE, 0x5E, 0x0B, 0xDB,
    0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
    0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
    0xBA, 0x78, 0x25, 0x2E, 0x1C, 0xA6, 0xB4, 0xC6, 0xE8, 0xDD, 0x74, 0x1F, 0x4B, 0xBD, 0x8B, 0x8A,
    0x70, 0x3E, 0xB5, 0x66, 0x48, 0x03, 0xF6, 0x0E, 0x61, 0x35, 0x57, 0xB9, 0x86, 0xC1, 0x1D, 0x9E,
    0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
    0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16,
)
_INV_SBOX = tuple(_SBOX.index(i) for i in range(256))
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


class CryptoError(ValueError):
    """Raised on invalid AES key encoding, malformed ciphertext length, or bad PKCS#7 padding."""


def _xtime(val: int) -> int:
    return ((val << 1) ^ 0x1B) & 0xFF if (val & 0x80) else (val << 1)


def _gmul(a: int, b: int) -> int:
    res = 0
    for _ in range(8):
        if b & 1:
            res ^= a
        a = _xtime(a)
        b >>= 1
    return res


def _expand_key_128(key: bytes) -> list[bytes]:
    words = [list(key[i : i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        temp = list(words[i - 1])
        if i % 4 == 0:
            temp = [_SBOX[b] for b in (temp[1], temp[2], temp[3], temp[0])]
            temp[0] ^= _RCON[i // 4 - 1]
        words.append([a ^ b for a, b in zip(words[i - 4], temp)])
    return [bytes(b for w in words[r : r + 4] for b in w) for r in range(0, 44, 4)]


def _aes128_encrypt_block(block: bytes, round_keys: list[bytes]) -> bytes:
    s = [block[i] ^ round_keys[0][i] for i in range(16)]
    for r in range(1, 10):
        s = [_SBOX[b] for b in s]
        s = [
            s[0], s[5], s[10], s[15],
            s[4], s[9], s[14], s[3],
            s[8], s[13], s[2], s[7],
            s[12], s[1], s[6], s[11],
        ]
        mixed = [0] * 16
        for c in range(4):
            i = c * 4
            a0, a1, a2, a3 = s[i], s[i + 1], s[i + 2], s[i + 3]
            t = a0 ^ a1 ^ a2 ^ a3
            mixed[i] = a0 ^ t ^ _xtime(a0 ^ a1)
            mixed[i + 1] = a1 ^ t ^ _xtime(a1 ^ a2)
            mixed[i + 2] = a2 ^ t ^ _xtime(a2 ^ a3)
            mixed[i + 3] = a3 ^ t ^ _xtime(a3 ^ a0)
        rk = round_keys[r]
        s = [mixed[i] ^ rk[i] for i in range(16)]
    s = [_SBOX[b] for b in s]
    s = [
        s[0], s[5], s[10], s[15],
        s[4], s[9], s[14], s[3],
        s[8], s[13], s[2], s[7],
        s[12], s[1], s[6], s[11],
    ]
    rk = round_keys[10]
    return bytes(s[i] ^ rk[i] for i in range(16))


def _aes128_decrypt_block(block: bytes, round_keys: list[bytes]) -> bytes:
    rk = round_keys[10]
    s = [block[i] ^ rk[i] for i in range(16)]
    for r in range(9, 0, -1):
        s = [
            s[0], s[13], s[10], s[7],
            s[4], s[1], s[14], s[11],
            s[8], s[5], s[2], s[15],
            s[12], s[9], s[6], s[3],
        ]
        s = [_INV_SBOX[b] for b in s]
        rk = round_keys[r]
        s = [s[i] ^ rk[i] for i in range(16)]
        mixed = [0] * 16
        for c in range(4):
            i = c * 4
            a0, a1, a2, a3 = s[i], s[i + 1], s[i + 2], s[i + 3]
            mixed[i] = _gmul(a0, 14) ^ _gmul(a1, 11) ^ _gmul(a2, 13) ^ _gmul(a3, 9)
            mixed[i + 1] = _gmul(a0, 9) ^ _gmul(a1, 14) ^ _gmul(a2, 11) ^ _gmul(a3, 13)
            mixed[i + 2] = _gmul(a0, 13) ^ _gmul(a1, 9) ^ _gmul(a2, 14) ^ _gmul(a3, 11)
            mixed[i + 3] = _gmul(a0, 11) ^ _gmul(a1, 13) ^ _gmul(a2, 9) ^ _gmul(a3, 14)
        s = mixed
    s = [
        s[0], s[13], s[10], s[7],
        s[4], s[1], s[14], s[11],
        s[8], s[5], s[2], s[15],
        s[12], s[9], s[6], s[3],
    ]
    s = [_INV_SBOX[b] for b in s]
    rk = round_keys[0]
    return bytes(s[i] ^ rk[i] for i in range(16))


def aes_ecb_padded_size(plaintext_size: int) -> int:
    """Return exact AES-128-ECB + PKCS#7 ciphertext byte length for ``plaintext_size``."""
    if plaintext_size < 0:
        raise CryptoError("plaintext size must not be negative")
    return ((plaintext_size // AES_BLOCK_SIZE) + 1) * AES_BLOCK_SIZE


def pkcs7_pad(data: bytes) -> bytes:
    """Apply PKCS#7 padding to a 16-byte AES block boundary."""
    pad_len = AES_BLOCK_SIZE - (len(data) % AES_BLOCK_SIZE)
    return data + bytes([pad_len]) * pad_len


def pkcs7_unpad(data: bytes) -> bytes:
    """Validate and strip PKCS#7 padding; raises ``CryptoError`` on any malformed trailer."""
    if not data or (len(data) % AES_BLOCK_SIZE) != 0:
        raise CryptoError("ciphertext is not a non-empty multiple of 16 bytes")
    pad_len = data[-1]
    if pad_len < 1 or pad_len > AES_BLOCK_SIZE:
        raise CryptoError("invalid PKCS#7 padding length")
    if any(b != pad_len for b in data[-pad_len:]):
        raise CryptoError("invalid PKCS#7 padding bytes")
    return data[:-pad_len]


def encrypt_aes_ecb(plaintext: bytes, key: bytes, force_pure_python: bool = False) -> bytes:
    """Encrypt ``plaintext`` with AES-128-ECB + PKCS#7 padding using a 16-byte key."""
    if not isinstance(key, (bytes, bytearray)) or len(key) != AES_KEY_SIZE:
        raise CryptoError("AES-128 key must be exactly 16 bytes")
    padded = pkcs7_pad(bytes(plaintext))
    if _HAS_CRYPTOGRAPHY and not force_pure_python:
        encryptor = Cipher(algorithms.AES(bytes(key)), modes.ECB()).encryptor()
        return encryptor.update(padded) + encryptor.finalize()
    round_keys = _expand_key_128(bytes(key))
    return b"".join(_aes128_encrypt_block(padded[i : i + 16], round_keys) for i in range(0, len(padded), 16))


def decrypt_aes_ecb(ciphertext: bytes, key: bytes, force_pure_python: bool = False) -> bytes:
    """Decrypt AES-128-ECB + PKCS#7 ciphertext, verifying block alignment and padding strictly."""
    if not isinstance(key, (bytes, bytearray)) or len(key) != AES_KEY_SIZE:
        raise CryptoError("AES-128 key must be exactly 16 bytes")
    raw = bytes(ciphertext)
    if not raw or (len(raw) % AES_BLOCK_SIZE) != 0:
        raise CryptoError("ciphertext is not a non-empty multiple of 16 bytes")
    if _HAS_CRYPTOGRAPHY and not force_pure_python:
        decryptor = Cipher(algorithms.AES(bytes(key)), modes.ECB()).decryptor()
        plain_padded = decryptor.update(raw) + decryptor.finalize()
    else:
        round_keys = _expand_key_128(bytes(key))
        plain_padded = b"".join(_aes128_decrypt_block(raw[i : i + 16], round_keys) for i in range(0, len(raw), 16))
    return pkcs7_unpad(plain_padded)


def parse_media_key(key_hex: str = "", key_b64: str = "") -> bytes:
    """Decode a 16-byte iLink media AES key.

    Supports both iLink conventions:
    1. ``image_item.aeskey`` as 32-character hex string;
    2. ``media.aes_key`` as Base64 encoding either raw 16 bytes or 32 ASCII hex characters.
    """
    hex_clean = str(key_hex or "").strip()
    if hex_clean:
        if _HEX32_RE.fullmatch(hex_clean):
            return bytes.fromhex(hex_clean)
        raise CryptoError("invalid 32-hex media aeskey")

    b64_clean = str(key_b64 or "").strip()
    if not b64_clean:
        raise CryptoError("media item has no AES key")
    try:
        decoded = base64.b64decode(b64_clean, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise CryptoError("media aes_key is not valid base64") from exc
    if len(decoded) == AES_KEY_SIZE:
        return decoded
    if len(decoded) == 32:
        try:
            text = decoded.decode("ascii")
        except UnicodeDecodeError as exc:
            raise CryptoError("32-byte decoded media key is not ASCII hex") from exc
        if _HEX32_RE.fullmatch(text):
            return bytes.fromhex(text)
    raise CryptoError(f"unsupported decoded media key length: {len(decoded)}")


def encode_outbound_aes_key(key: bytes) -> str:
    """Encode a 16-byte AES key into iLink's outbound ``media.aes_key`` format: base64(32-char hex)."""
    if not isinstance(key, (bytes, bytearray)) or len(key) != AES_KEY_SIZE:
        raise CryptoError("AES-128 key must be exactly 16 bytes")
    return base64.b64encode(bytes(key).hex().encode("ascii")).decode("ascii")
