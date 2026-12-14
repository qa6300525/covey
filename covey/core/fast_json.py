"""Fast JSON serialization and parsing backed by Rust orjson, falling back to stdlib json when unavailable."""
from __future__ import annotations

import importlib
import json
from typing import Any

try:
    _orjson = importlib.import_module("orjson")
except ImportError:
    _orjson = None

HAS_ORJSON: bool = _orjson is not None


def loads(data: bytes | bytearray | memoryview | str) -> Any:
    """Parse UTF-8 bytes or str into Python objects using Rust orjson when available."""
    if _orjson is not None:
        try:
            return _orjson.loads(data)
        except _orjson.JSONDecodeError:
            # Preserve stdlib json compatibility for non-RFC NaN / Infinity literals if ever encountered.
            if isinstance(data, (bytes, bytearray, memoryview)):
                raw_bytes = bytes(data)
                if b"NaN" in raw_bytes or b"Infinity" in raw_bytes:
                    return json.loads(raw_bytes.decode("utf-8"))
            elif isinstance(data, str) and ("NaN" in data or "Infinity" in data):
                return json.loads(data)
            raise
    return json.loads(data)


def _stringify_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _stringify_keys(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_stringify_keys(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_stringify_keys(item) for item in value)
    return value


def dumps_bytes(
    value: Any,
    *,
    indent: bool = False,
    sort_keys: bool = False,
    default: Any = None,
) -> bytes:
    """Serialize Python objects directly to UTF-8 bytes using Rust orjson when available."""
    if _orjson is not None:
        opt = _orjson.OPT_NON_STR_KEYS
        if indent:
            opt |= _orjson.OPT_INDENT_2
        if sort_keys:
            opt |= _orjson.OPT_SORT_KEYS
        try:
            return _orjson.dumps(value, default=default, option=opt)
        except TypeError:
            # Fallback for >64-bit integers or custom types handled differently by stdlib json.
            pass
    try:
        text = json.dumps(
            value,
            ensure_ascii=False,
            indent=2 if indent else None,
            sort_keys=sort_keys,
            separators=None if indent else (",", ":"),
            default=default,
        )
    except TypeError:
        if not sort_keys:
            raise
        text = json.dumps(
            _stringify_keys(value),
            ensure_ascii=False,
            indent=2 if indent else None,
            sort_keys=True,
            separators=None if indent else (",", ":"),
            default=default,
        )
    return text.encode("utf-8")


def dumps_str(
    value: Any,
    *,
    indent: bool = False,
    sort_keys: bool = False,
    default: Any = None,
) -> str:
    """Serialize Python objects to str via dumps_bytes."""
    return dumps_bytes(value, indent=indent, sort_keys=sort_keys, default=default).decode("utf-8")
