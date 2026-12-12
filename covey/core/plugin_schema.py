"""Restricted JSON Schema subset for plugin configuration forms, value validation and upgrade checks.

Plugins declare a bounded JSON Schema object in ``covey-plugin.json`` under ``configuration`` so the host can
validate saved values, render a consistent form without plugin-side frontend code, enforce ``clears_secrets`` when
endpoint fields change, and block incompatible upgrades before committing. Standard library only.
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

MAX_SCHEMA_BYTES = 64 * 1024
MAX_TOP_FIELDS = 32
MAX_GROUP_FIELDS = 16
MAX_ARRAY_ITEMS = 64
MAX_ARRAY_ITEM_CHARS = 120
DEFAULT_STRING_MAX = 500
TEXTAREA_STRING_MAX = 4000

FORBIDDEN_KEYWORDS = frozenset({
    "$ref",
    "allOf",
    "anyOf",
    "not",
    "if",
    "then",
    "else",
    "patternProperties",
    "dependencies",
    "dependentSchemas",
    "dependentRequired",
    "unevaluatedProperties",
    "prefixItems",
    "html",
    "script",
    "iframe",
})
ALLOWED_STRING_FORMATS = frozenset({
    "textarea",
    "uri",
    "email",
    "hostname",
    "regex",
    "model_picker",
    "model_binding",
    "connection",
})
MODEL_BINDING_KEYS = frozenset({"harness", "provider", "model", "effort"})
MODEL_BINDING_VALUE_MAX = 120
CONFIRM_OFF_KEYS = frozenset({"text", "confirm_label", "cancel_label"})
ALLOWED_SCALAR_TYPES = frozenset({"string", "number", "integer", "boolean", "array"})
ALLOWED_ROOT_KEYS = frozenset({"type", "title", "description", "properties", "required", "additionalProperties"})
ALLOWED_GROUP_KEYS = frozenset({"type", "title", "description", "properties", "required", "additionalProperties"})
ALLOWED_FIELD_KEYS = frozenset({
    "type",
    "title",
    "description",
    "default",
    "format",
    "minLength",
    "maxLength",
    "pattern",
    "enum",
    "oneOf",
    "minimum",
    "maximum",
    "items",
    "maxItems",
    "minItems",
    "clears_secrets",
    "connection_provider",
    "placeholder",
    "confirm_off",
})
ALLOWED_ITEMS_KEYS = frozenset({"type", "maxLength", "minLength", "enum"})

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
_FIELD_KEY_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")
_SECRET_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class SchemaError(ValueError):
    """Raised when a plugin configuration schema violates the restricted host subset."""

    def __init__(self, path: str, message: str):
        super().__init__(f"{path}: {message}" if path else message)
        self.path = path
        self.detail = message


def _check_forbidden(mapping: dict[str, Any], path: str) -> None:
    for key in mapping:
        if key in FORBIDDEN_KEYWORDS:
            raise SchemaError(f"{path}.{key}" if path else key, f"不支持的 Schema 关键字 {key!r}")


def _validate_one_of(items: Any, path: str) -> list[dict[str, str]]:
    if not isinstance(items, list) or not items:
        raise SchemaError(path, "oneOf 必须是非空数组")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict) or set(entry) - {"const", "title"}:
            raise SchemaError(f"{path}[{idx}]", "oneOf 项只允许 const 和 title 字段")
        const = entry.get("const")
        title = entry.get("title")
        if not isinstance(const, str) or not isinstance(title, str) or not title.strip():
            raise SchemaError(f"{path}[{idx}]", "oneOf 项需要非空字符串 const 和 title")
        if const in seen:
            raise SchemaError(f"{path}[{idx}]", f"oneOf 选项值重复: {const!r}")
        seen.add(const)
        out.append({"const": const, "title": title})
    return out


def _validate_clears_secrets(raw: Any, path: str, declared_secrets: frozenset[str]) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(k, str) and _SECRET_KEY_RE.fullmatch(k) for k in raw):
        raise SchemaError(path, "clears_secrets 必须是合法密钥名列表")
    if declared_secrets:
        unknown = [k for k in raw if k not in declared_secrets]
        if unknown:
            raise SchemaError(path, f"clears_secrets 引用了未声明密钥: {', '.join(unknown)}")
    return list(dict.fromkeys(raw))


def _is_model_binding_object(spec: Any) -> bool:
    """Return True when ``spec`` is a leaf ``type: "object", format: "model_binding"`` field (not a UI group)."""
    return isinstance(spec, dict) and spec.get("type") == "object" and spec.get("format") == "model_binding"


def _validate_confirm_off(raw: Any, path: str) -> None:
    if isinstance(raw, str):
        if not raw.strip() or len(raw.strip()) > 160:
            raise SchemaError(path, "confirm_off 文案须为 1..160 字非空字符串")
        return
    if not isinstance(raw, dict):
        raise SchemaError(path, "confirm_off 须为字符串或包含 text 的对象")
    bad = set(raw) - CONFIRM_OFF_KEYS
    if bad:
        raise SchemaError(path, f"confirm_off 包含不支持属性: {', '.join(sorted(bad))}")
    text = raw.get("text")
    if not isinstance(text, str) or not text.strip() or len(text.strip()) > 160:
        raise SchemaError(f"{path}.text", "confirm_off.text 须为 1..160 字非空字符串")
    for label_key in ("confirm_label", "cancel_label"):
        if label_key in raw:
            val = raw[label_key]
            if not isinstance(val, str) or not val.strip() or len(val.strip()) > 24:
                raise SchemaError(f"{path}.{label_key}", f"{label_key} 须为 1..24 字非空字符串")


def _validate_field_spec(name: str, spec: Any, path: str, declared_secrets: frozenset[str]) -> dict[str, Any]:
    if not _FIELD_KEY_RE.fullmatch(name):
        raise SchemaError(path, f"字段名不合法: {name!r}")
    if not isinstance(spec, dict):
        raise SchemaError(path, "字段定义必须是对象")
    _check_forbidden(spec, path)
    unknown = set(spec) - ALLOWED_FIELD_KEYS
    if unknown:
        raise SchemaError(path, f"包含不支持的字段属性: {', '.join(sorted(unknown))}")
    ftype = spec.get("type")
    is_binding_obj = _is_model_binding_object(spec)
    if ftype not in ALLOWED_SCALAR_TYPES and not is_binding_obj:
        raise SchemaError(path, f"字段类型不支持: {ftype!r}")

    if "title" in spec and (not isinstance(spec["title"], str) or len(spec["title"]) > 80):
        raise SchemaError(f"{path}.title", "title 必须是 80 字以内字符串")
    if "description" in spec and (not isinstance(spec["description"], str) or len(spec["description"]) > 300):
        raise SchemaError(f"{path}.description", "description 必须是 300 字以内字符串")
    if "clears_secrets" in spec:
        _validate_clears_secrets(spec["clears_secrets"], f"{path}.clears_secrets", declared_secrets)
    if "confirm_off" in spec:
        if ftype != "boolean":
            raise SchemaError(f"{path}.confirm_off", "confirm_off 仅支持 boolean 开关字段")
        _validate_confirm_off(spec["confirm_off"], f"{path}.confirm_off")

    if ftype == "string":
        fmt = spec.get("format")
        if fmt is not None and fmt not in ALLOWED_STRING_FORMATS:
            raise SchemaError(f"{path}.format", f"不支持的字符串格式: {fmt!r}")
        cap = TEXTAREA_STRING_MAX if fmt == "textarea" else DEFAULT_STRING_MAX
        max_len = spec.get("maxLength")
        if max_len is not None:
            if isinstance(max_len, bool) or not isinstance(max_len, int) or max_len < 1 or max_len > cap:
                raise SchemaError(f"{path}.maxLength", f"maxLength 须为 1..{cap} 的整数")
        min_len = spec.get("minLength")
        if min_len is not None:
            if isinstance(min_len, bool) or not isinstance(min_len, int) or min_len < 0:
                raise SchemaError(f"{path}.minLength", "minLength 须为非负整数")
            if max_len is not None and min_len > max_len:
                raise SchemaError(f"{path}.minLength", "minLength 不能大于 maxLength")
        if "enum" in spec:
            enum_vals = spec["enum"]
            if not isinstance(enum_vals, list) or not enum_vals or not all(isinstance(v, str) for v in enum_vals):
                raise SchemaError(f"{path}.enum", "enum 必须是非空字符串列表")
        if "oneOf" in spec:
            _validate_one_of(spec["oneOf"], f"{path}.oneOf")
        if "pattern" in spec:
            if not isinstance(spec["pattern"], str):
                raise SchemaError(f"{path}.pattern", "pattern 必须是字符串")
            try:
                re.compile(spec["pattern"])
            except re.error as exc:
                raise SchemaError(f"{path}.pattern", f"无效正则: {exc}") from exc
        if "connection_provider" in spec and not isinstance(spec["connection_provider"], str):
            raise SchemaError(f"{path}.connection_provider", "connection_provider 必须是字符串")
    elif ftype in ("number", "integer"):
        for bound in ("minimum", "maximum"):
            if bound in spec:
                val = spec[bound]
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    raise SchemaError(f"{path}.{bound}", f"{bound} 必须是数字")
        if "minimum" in spec and "maximum" in spec and spec["minimum"] > spec["maximum"]:
            raise SchemaError(path, "minimum 不能大于 maximum")
    elif ftype == "array":
        items = spec.get("items")
        if not isinstance(items, dict):
            raise SchemaError(f"{path}.items", "array 必须声明 items 对象")
        _check_forbidden(items, f"{path}.items")
        bad_item_keys = set(items) - ALLOWED_ITEMS_KEYS
        if bad_item_keys:
            raise SchemaError(f"{path}.items", f"array.items 包含不支持属性: {', '.join(sorted(bad_item_keys))}")
        if items.get("type") != "string":
            raise SchemaError(f"{path}.items.type", "array 只支持字符串元素（禁止对象数组）")
        item_max = items.get("maxLength")
        if item_max is not None:
            if isinstance(item_max, bool) or not isinstance(item_max, int) or not (1 <= item_max <= MAX_ARRAY_ITEM_CHARS):
                raise SchemaError(f"{path}.items.maxLength", f"array 元素长度上限不能超过 {MAX_ARRAY_ITEM_CHARS}")
        if "enum" in items:
            item_enum = items["enum"]
            if not isinstance(item_enum, list) or not item_enum or not all(isinstance(v, str) for v in item_enum):
                raise SchemaError(f"{path}.items.enum", "array.items.enum 必须是非空字符串列表")
        max_items = spec.get("maxItems")
        if max_items is not None:
            if isinstance(max_items, bool) or not isinstance(max_items, int) or not (1 <= max_items <= MAX_ARRAY_ITEMS):
                raise SchemaError(f"{path}.maxItems", f"maxItems 须在 1..{MAX_ARRAY_ITEMS} 之间")

    if "default" in spec:
        _, errs = _validate_value(spec, spec["default"], f"{path}.default")
        if errs:
            raise SchemaError(f"{path}.default", errs[0])
    return dict(spec)


def _validate_object_node(node: Any, path: str, max_fields: int, allow_nested: bool,
                          declared_secrets: frozenset[str]) -> dict[str, Any]:
    if not isinstance(node, dict):
        raise SchemaError(path, "Schema 对象定义必须是字典")
    _check_forbidden(node, path)
    allowed = ALLOWED_ROOT_KEYS if allow_nested else ALLOWED_GROUP_KEYS
    unknown = set(node) - allowed
    if unknown:
        raise SchemaError(path, f"对象节点包含不支持的关键字: {', '.join(sorted(unknown))}")
    if node.get("type") != "object":
        raise SchemaError(f"{path}.type", "Schema 根节点和分组节点 type 必须为 'object'")
    if node.get("additionalProperties") is True:
        raise SchemaError(f"{path}.additionalProperties", "禁止 additionalProperties: true")
    props = node.get("properties")
    if not isinstance(props, dict):
        raise SchemaError(f"{path}.properties", "properties 必须是对象")
    if len(props) > max_fields:
        raise SchemaError(f"{path}.properties", f"字段数量超出上限 {max_fields}")

    normalized_props: dict[str, Any] = {}
    for key, sub in props.items():
        child_path = f"{path}.properties.{key}" if path else f"properties.{key}"
        if not isinstance(key, str) or not _FIELD_KEY_RE.fullmatch(key):
            raise SchemaError(child_path, f"属性名不合法: {key!r}")
        if isinstance(sub, dict) and sub.get("type") == "object" and not _is_model_binding_object(sub):
            if not allow_nested:
                raise SchemaError(child_path, "配置表单最多只允许 1 层嵌套对象分组")
            normalized_props[key] = _validate_object_node(sub, child_path, MAX_GROUP_FIELDS, False, declared_secrets)
        else:
            normalized_props[key] = _validate_field_spec(key, sub, child_path, declared_secrets)

    required = node.get("required")
    if required is not None:
        if not isinstance(required, list) or not all(isinstance(k, str) for k in required):
            raise SchemaError(f"{path}.required", "required 必须是字符串列表")
        missing = [k for k in required if k not in normalized_props]
        if missing:
            raise SchemaError(f"{path}.required", f"required 引用了不存在的字段: {', '.join(missing)}")

    out = dict(node)
    out["properties"] = normalized_props
    return out


def validate_schema(schema: Any, secret_keys: tuple[str, ...] | list[str] = ()) -> dict[str, Any]:
    """Validate and normalize a plugin ``configuration`` schema against the restricted subset."""
    if not isinstance(schema, dict):
        raise SchemaError("configuration", "configuration 必须是 JSON 对象")
    encoded = json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_SCHEMA_BYTES:
        raise SchemaError("configuration", f"Schema 体积超过上限 {MAX_SCHEMA_BYTES} 字节")
    return _validate_object_node(schema, "configuration", MAX_TOP_FIELDS, True, frozenset(secret_keys))


def extract_defaults(schema: dict[str, Any] | None) -> dict[str, Any]:
    """Build the default configuration dictionary from a validated schema."""
    if not schema:
        return {}
    defaults: dict[str, Any] = {}
    for key, spec in schema.get("properties", {}).items():
        if spec.get("type") == "object" and not _is_model_binding_object(spec):
            nested = extract_defaults(spec)
            if nested:
                defaults[key] = nested
        elif "default" in spec:
            value = spec["default"]
            if isinstance(value, list):
                defaults[key] = list(value)
            elif isinstance(value, dict):
                defaults[key] = dict(value)
            else:
                defaults[key] = value
    return defaults


def _validate_uri(value: str, path: str) -> list[str]:
    if not value:
        return []
    parts = urlsplit(value)
    if parts.scheme == "https" and parts.netloc:
        return []
    if parts.scheme == "http" and parts.hostname == "127.0.0.1":
        return []
    return [f"{path}: 仅允许 https:// 或 http://127.0.0.1 地址"]


def _validate_value(spec: dict[str, Any], value: Any, path: str) -> tuple[Any, list[str]]:
    ftype = spec.get("type")
    if ftype == "string":
        if not isinstance(value, str):
            return value, [f"{path}: 需要字符串"]
        fmt = spec.get("format")
        cap = spec.get("maxLength") or (TEXTAREA_STRING_MAX if fmt == "textarea" else DEFAULT_STRING_MAX)
        if len(value) > cap:
            return value, [f"{path}: 长度超过上限 {cap}"]
        min_len = spec.get("minLength", 0)
        if len(value) < min_len:
            return value, [f"{path}: 长度不能少于 {min_len}"]
        if "enum" in spec and value not in spec["enum"]:
            return value, [f"{path}: 取值不在允许列表内"]
        if "oneOf" in spec and value not in {item["const"] for item in spec["oneOf"]}:
            return value, [f"{path}: 取值不在可选下拉项内"]
        if "pattern" in spec and value and not re.search(spec["pattern"], value):
            return value, [f"{path}: 格式不匹配规则"]
        if fmt == "uri":
            errs = _validate_uri(value, path)
            if errs:
                return value, errs
        elif fmt == "email" and value and not _EMAIL_RE.fullmatch(value):
            return value, [f"{path}: 邮箱格式不正确"]
        elif fmt == "hostname" and value and not _HOSTNAME_RE.fullmatch(value):
            return value, [f"{path}: 主机名格式不正确"]
        elif fmt == "regex" and value:
            try:
                re.compile(value)
            except re.error as exc:
                return value, [f"{path}: 正则表达式无效（{exc}）"]
        return value, []

    if ftype == "boolean":
        if not isinstance(value, bool):
            return value, [f"{path}: 需要布尔值"]
        return value, []

    if ftype == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return value, [f"{path}: 需要整数"]
        if "minimum" in spec and value < spec["minimum"]:
            return value, [f"{path}: 不能小于 {spec['minimum']}"]
        if "maximum" in spec and value > spec["maximum"]:
            return value, [f"{path}: 不能大于 {spec['maximum']}"]
        return value, []

    if ftype == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return value, [f"{path}: 需要数字"]
        if "minimum" in spec and value < spec["minimum"]:
            return value, [f"{path}: 不能小于 {spec['minimum']}"]
        if "maximum" in spec and value > spec["maximum"]:
            return value, [f"{path}: 不能大于 {spec['maximum']}"]
        return value, []

    if ftype == "array":
        if not isinstance(value, list):
            return value, [f"{path}: 需要列表"]
        max_items = spec.get("maxItems", MAX_ARRAY_ITEMS)
        min_items = spec.get("minItems", 0)
        if len(value) > max_items:
            return value, [f"{path}: 数量超过上限 {max_items}"]
        if len(value) < min_items:
            return value, [f"{path}: 数量不能少于 {min_items}"]
        items_spec = spec.get("items", {})
        item_cap = items_spec.get("maxLength", MAX_ARRAY_ITEM_CHARS)
        item_min = items_spec.get("minLength", 0)
        item_enum = items_spec.get("enum")
        errs: list[str] = []
        for idx, elem in enumerate(value):
            if not isinstance(elem, str):
                errs.append(f"{path}[{idx}]: 元素必须是字符串")
                continue
            if len(elem) > item_cap:
                errs.append(f"{path}[{idx}]: 元素长度超过上限 {item_cap}")
            if len(elem) < item_min:
                errs.append(f"{path}[{idx}]: 元素长度不能少于 {item_min}")
            if item_enum is not None and elem not in item_enum:
                errs.append(f"{path}[{idx}]: 元素不在允许选项内")
        return list(value), errs

    if _is_model_binding_object(spec):
        if not isinstance(value, dict):
            return value, [f"{path}: 模型绑定值必须是对象"]
        errs: list[str] = []
        clean_binding: dict[str, str] = {}
        for bk, bv in value.items():
            if bk not in MODEL_BINDING_KEYS:
                errs.append(f"{path}.{bk}: 不支持的模型绑定字段")
                continue
            if not isinstance(bv, str):
                errs.append(f"{path}.{bk}: 模型绑定字段须为字符串")
                continue
            if len(bv) > MODEL_BINDING_VALUE_MAX:
                errs.append(f"{path}.{bk}: 长度超过上限 {MODEL_BINDING_VALUE_MAX}")
                continue
            if bv.strip():
                clean_binding[bk] = bv.strip()
        return clean_binding, errs

    return value, [f"{path}: 未知字段类型 {ftype!r}"]


def _validate_object_values(schema: dict[str, Any], values: Any, path: str,
                            require_required: bool) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(values, dict):
        return {}, [f"{path}: 配置值必须是对象"]
    props = schema.get("properties", {})
    errors: list[str] = []
    normalized: dict[str, Any] = {}
    for key in values:
        if key not in props:
            errors.append(f"{path}.{key}: 存在未声明的配置项" if path else f"{key}: 存在未声明的配置项")
    for key, spec in props.items():
        field_path = f"{path}.{key}" if path else key
        if key not in values:
            if require_required and key in schema.get("required", ()):
                errors.append(f"{field_path}: 必填项不能为空")
            elif "default" in spec:
                default = spec["default"]
                if isinstance(default, list):
                    normalized[key] = list(default)
                elif isinstance(default, dict):
                    normalized[key] = dict(default)
                else:
                    normalized[key] = default
            continue
        raw_val = values[key]
        if spec.get("type") == "object" and not _is_model_binding_object(spec):
            sub_norm, sub_errs = _validate_object_values(spec, raw_val, field_path, require_required)
            normalized[key] = sub_norm
            errors.extend(sub_errs)
        else:
            norm_val, val_errs = _validate_value(spec, raw_val, field_path)
            normalized[key] = norm_val
            errors.extend(val_errs)
            if require_required and key in schema.get("required", ()):
                if norm_val == "" or (_is_model_binding_object(spec) and not norm_val):
                    errors.append(f"{field_path}: 必填项不能为空")
    return normalized, errors


def validate_config(schema: dict[str, Any] | None, values: dict[str, Any],
                    require_required: bool = True) -> tuple[dict[str, Any], list[str]]:
    """Validate ``values`` against a plugin configuration schema; return ``(normalized, errors)``."""
    if not schema:
        if values:
            return {}, ["该插件未声明可配置字段"]
        return {}, []
    return _validate_object_values(schema, values, "", require_required)


def clears_secrets_for_change(schema: dict[str, Any] | None, old_config: dict[str, Any],
                              new_config: dict[str, Any]) -> list[str]:
    """Return secret keys that must be cleared before persisting ``new_config`` over ``old_config``."""
    if not schema:
        return []
    keys: list[str] = []

    def walk(node: dict[str, Any], old_map: dict[str, Any], new_map: dict[str, Any]) -> None:
        for prop, spec in node.get("properties", {}).items():
            if spec.get("type") == "object" and not _is_model_binding_object(spec):
                old_sub = old_map.get(prop) if isinstance(old_map.get(prop), dict) else {}
                new_sub = new_map.get(prop) if isinstance(new_map.get(prop), dict) else {}
                walk(spec, old_sub, new_sub)
                continue
            declared = spec.get("clears_secrets")
            if not declared:
                continue
            old_val = old_map.get(prop, spec.get("default"))
            new_val = new_map.get(prop, spec.get("default"))
            if old_val != new_val:
                for secret_key in declared:
                    if secret_key not in keys:
                        keys.append(secret_key)

    walk(schema, old_config if isinstance(old_config, dict) else {}, new_config if isinstance(new_config, dict) else {})
    return keys


def prune_undeclared(config: dict[str, Any], schema: dict[str, Any] | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Split saved ``config`` into what ``schema`` still declares and the obsolete entries it no longer declares.

    A newer plugin version that deletes a setting would otherwise leave the old value behind as an undeclared key,
    and the upgrade would refuse it forever. Each obsolete entry is ``{"path": [key, ...], "value": old value}`` so
    ``restore_pruned`` can put it back on rollback. A group emptied only because all of its keys were obsolete is
    dropped as well; a declared key keeps its value whatever its type, so type conflicts still reach ``check_saved``.
    """
    pruned: list[dict[str, Any]] = []

    def walk(values: dict[str, Any], node: dict[str, Any] | None, prefix: list[str]) -> dict[str, Any]:
        props = node.get("properties", {}) if node else {}
        kept: dict[str, Any] = {}
        for key, value in values.items():
            spec = props.get(key)
            if spec is None:
                pruned.append({"path": [*prefix, key], "value": value})
                continue
            is_group = spec.get("type") == "object" and not _is_model_binding_object(spec)
            if is_group and isinstance(value, dict) and value:
                value = walk(value, spec, [*prefix, key])
                if not value:
                    continue
            kept[key] = value
        return kept

    return walk(config, schema, []), pruned


def restore_pruned(config: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Put entries removed by ``prune_undeclared`` back into ``config``, recreating the groups they lived in."""
    out = dict(config)
    for entry in entries:
        *parents, leaf = entry["path"]
        node = out
        for key in parents:
            child = node.get(key)
            node[key] = dict(child) if isinstance(child, dict) else {}
            node = node[key]
        node[leaf] = entry["value"]
    return out


def check_saved(old_config: dict[str, Any], new_schema: dict[str, Any] | None) -> list[str]:
    """Report saved settings whose value no longer fits a key the upgraded plugin schema still declares.

    Keys the new schema no longer declares are not conflicts: the upgrade prunes them (``prune_undeclared``).
    """
    kept, _ = prune_undeclared(old_config, new_schema)
    if not kept:
        return []
    _, errors = validate_config(new_schema, kept, require_required=False)
    return errors
