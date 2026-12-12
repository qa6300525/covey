"""模型网关的连接：个人密钥、模型目录、请求头与可选适配器挂接（网关由 core/gateways.py 的配置描述，可以有多个）。

支持按协议面发现和缓存模型目录（OpenAI Responses / Anthropic Messages / Gemini GenAI），并兼容
``env``（密钥进子进程环境变量）和 ``relay_lazy``（由本机回环中继惰性读取密钥、不暴露给子进程）两种鉴权方式。
密钥从不进 argv、配置文件或日志。

扩展网关的适配器（``Gateway.adapter``，插件网关是它目录里的一条命令，见 core/plugin_gateways.py）按需定义这些钩子，没定义的走核心默认：``ensure_ready``（每次读目录、每轮转发
前先调，比如冷启动本机常驻网关）、``base_url``（运行时才知道的地址，见 core/gateways.py ``upstream_url``）、
``discover_models``（非标准的模型目录）、``token_loader``/``api_key`` 与 ``headers``（惰性读凭据、另带请求头）、
``is_ready``（不联网判断能不能用）、``resolve_upstream_model``（公开 id 还原成上游 id）。

目录读不到时分两种（``CatalogError``）：网关拒了密钥（401、403、密钥没配）照常报错，启动卡上不再列它的模型；
别的失败（超时、连不上、5xx、回的不是目录）沿用上次读到的目录并在 ``<名字>/relay.log`` 记一行，网络抖一下不会把
启动卡上这个网关的模型清空。适配器的 ``discover_models`` 想要同样的待遇就抛 ``CatalogError``；插件的适配器命令不用
自己抛：没答复、出错都按别的失败算，以退出码 3 退出才算网关拒了密钥（两样都在 core/plugin_gateways.py）。
"""
from __future__ import annotations

import ipaddress
import json
import math
import time
import urllib.parse
from pathlib import Path

from covey.core import gateways, http_upstream
from covey.core.gateways import (  # api_key lives in core/gateways.py where the app reads it too.
    PROTO_GENAI,
    PROTO_MESSAGES,
    PROTO_RESPONSES,
    adapter_module,
    api_key,
    upstream_url,
)
from covey.core.logs import line_log
from covey.core.plugin_gateways import CatalogError
from covey.core.state import read_json, write_json

RESPONSES, MESSAGES, GENAI = PROTO_RESPONSES, PROTO_MESSAGES, PROTO_GENAI
PROTOCOL_ALIASES = gateways.PROTOCOL_ALIASES
CACHE_SECONDS = 900
# Where a directory row gives a model's context window: max_tokens, or the names some directories use instead.
WINDOW_KEYS = ("max_tokens", "context_window", "max_context_tokens", "context_length")
DESCRIPTION_CHARS = 200  # A model's description on the launch card's choices, its notes added.
# 没有固定上游模型的路由别名，从不是手选的启动选项。
DISABLED_MODELS = frozenset({"auto", "auto-max"})
# 429 表示上游容量不足或密钥请求太频繁，不是额度用完（那是 403）。dsh 一轮重试多久：见过的故障最长约
# 40 分钟，所以定一小时。Codex 与统一中继（relay.py）没有上限。
BUSY_WINDOW = 60 * 60
# dsh 的请求重试：2、4、8、16、32，然后 60 s（±20 %），次数以填满 BUSY_WINDOW 为准（一小时 64 次）。dsh 用 maxDelayMs
# 封顶每次等待（dsh-llm-retry, 0.2.1-rc.2）。
RETRY_POLICY = {"mode": "normal", "maxRetries": 5 + math.ceil((BUSY_WINDOW - 62) / 60),
                "backoff": {"initialDelayMs": 2000, "maxDelayMs": 60000, "jitterRatio": 0.2}}


def is_loopback(url: str) -> bool:
    """Whether ``url`` targets localhost or a loopback IP address."""
    host = urllib.parse.urlsplit(str(url or "")).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def busy_text(gateway):
    """dsh 失败卡的详情（core/result.py 的恢复步骤跟在后面）。"""
    return (f"{gateway.display} 当前繁忙（通常是上游资源不足、用的人多），本轮已自动重试约 {BUSY_WINDOW // 60} 分钟仍未成功，"
            "与任务内容无关。" + (gateway.busy_hint + "。" if gateway.busy_hint else ""))


def child_env(gateway, env):
    key = api_key(gateway)
    if not key:
        raise ValueError(gateway.missing_key)
    if not gateway.key_env:
        return dict(env)
    return {**env, gateway.key_env: key}


LOG_LIMIT = 1024 * 1024


def relay_log(gateway, state_dir):
    """Lines about busy runs in <state>/<name>/relay.log: counts, timing and the gateway's error code and
    message (emails masked), never headers or request bodies; one older file kept."""
    return line_log(Path(state_dir) / gateway.name / "relay.log", max_bytes=LOG_LIMIT)


NO_REDIRECT = http_upstream.opener()  # 密钥只发往网关地址：3xx 就是答案，不跟随。
DIRECT_NO_REDIRECT = http_upstream.opener(direct=True)


def catalog_error(gateway, error) -> CatalogError:
    """What a failed directory read says, in words that point at the fix; never the response body or a header."""
    import urllib.error  # Here, as urllib.request in fetch_models: a task runner's start never reads a directory.
    name = gateway.display
    if isinstance(error, urllib.error.HTTPError):
        code = error.code
        if code == 401:
            return CatalogError(f"{name} 不认这个个人密钥（HTTP 401）：密钥无效或已过期，请换一个新密钥", auth=True)
        if code == 403:
            return CatalogError(f"{name} 拒绝访问（HTTP 403）：这个密钥没有权限，或请求头里的租户和密钥对不上", auth=True)
        if code >= 500:
            return CatalogError(f"{name} 模型目录暂时不可用（HTTP {code}）")
        return CatalogError(f"{name} 模型目录不可用（HTTP {code}），请检查网关地址")
    reason = getattr(error, "reason", error)
    if isinstance(error, TimeoutError) or isinstance(reason, TimeoutError):
        return CatalogError(f"{name} 模型目录请求超时，请检查网络或代理")
    if isinstance(error, OSError):
        return CatalogError(f"{name} 连不上模型目录（{type(reason).__name__}），请检查网络或代理")
    return CatalogError(f"{name} 模型目录格式无效")


def ensure_ready(gateway, env=None):
    """Invoke an adapter's optional ``ensure_ready(gateway, env)`` hook (e.g. cold-starting a local resident gateway)."""
    mod = adapter_module(gateway)
    if mod is None:
        return None
    hook = getattr(mod, "ensure_ready", None)
    if not callable(hook):
        return None
    return hook(gateway, env)


def token_loader(gateway, env=None):
    """Return a zero-arg callable that lazily reads the current gateway credential on every upstream request."""
    mod = adapter_module(gateway)
    if mod is not None:
        factory = getattr(mod, "token_loader", None)
        if callable(factory):
            return factory(gateway, env)
        reader = getattr(mod, "api_key", None)
        if callable(reader):
            return lambda: str(reader(gateway, env) or "").strip()

    def load() -> str:
        return api_key(gateway, env)

    return load


def gateway_headers(gateway, env=None) -> dict[str, str]:
    """Static + env-expanded gateway headers, merged with an adapter's optional ``headers(gateway, env)`` hook."""
    merged = gateway.header_dict()
    mod = adapter_module(gateway)
    if mod is not None:
        hook = getattr(mod, "headers", None)
        if callable(hook):
            extra = hook(gateway, env)
            if isinstance(extra, dict):
                merged.update({str(k): str(v) for k, v in extra.items() if isinstance(k, str) and isinstance(v, str)})
    return merged


def _models_url(gateway, protocol: str = "", env=None) -> str:
    path = gateway.models_path
    if not path:
        return ""
    base = upstream_url(gateway, protocol, env)
    if base.endswith("/v1") and path.startswith("/v1/"):
        return base + path[3:]
    return base + path


def fetch_models(gateway, timeout=20, env=None, protocol: str = ""):
    ensure_ready(gateway, env)
    mod = adapter_module(gateway)
    if mod is not None:
        discover = getattr(mod, "discover_models", None)
        if callable(discover):
            rows = discover(gateway, env=env, timeout=timeout)
            if not isinstance(rows, list):
                raise ValueError(f"{gateway.display} 模型目录格式无效")
            return [row for row in rows if isinstance(row, dict)]
    url = _models_url(gateway, protocol, env)
    if not url:
        return []
    key = token_loader(gateway, env)()
    if not key and not gateway.has_adapter:
        raise CatalogError(gateway.missing_key, auth=True)
    import urllib.error
    import urllib.request  # Here: the Bridge's startup and a model-catalog read use it, a task runner's start does not.
    headers = {**gateway_headers(gateway, env), "Accept": "application/json"}
    if key and not any(k.lower() == "authorization" for k in headers):
        headers["Authorization"] = "Bearer " + key
    request = urllib.request.Request(url, headers=headers)
    http = DIRECT_NO_REDIRECT if is_loopback(url) else NO_REDIRECT
    try:
        with http.open(request, timeout=timeout) as response:
            data = json.loads(response.read(8 * 1024 * 1024))
    except (OSError, ValueError) as error:
        if isinstance(error, urllib.error.HTTPError):
            error.close()
        # Response bodies and request headers never reach cards or logs.
        raise catalog_error(gateway, error) from None
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = data.get("data")
        if not isinstance(rows, list):
            rows = data.get("models")
    else:
        rows = None
    if not isinstance(rows, list):
        raise CatalogError(f"{gateway.display} 模型目录格式无效")
    return [row for row in rows if isinstance(row, dict)]


def _row_model_id(row: dict) -> str:
    raw = row.get("id")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    slug = row.get("slug")
    if isinstance(slug, str) and slug.strip():
        return slug.strip()
    return ""


def _row_efforts(row: dict) -> tuple[list[str] | None, str]:
    """The reasoning levels a row lists and its default. The levels are None when it has no list or none of the list
    can be read, which is not the same as an empty list: that is a model that takes no reasoning setting."""
    raw_levels = row.get("supported_reasoning_levels")
    if not isinstance(raw_levels, list):
        raw_levels = row.get("efforts")
    if not isinstance(raw_levels, list):
        return None, ""
    levels: list[str] = []
    for value in raw_levels:
        effort = value.get("effort") if isinstance(value, dict) else value
        if isinstance(effort, str) and effort and effort not in levels:
            levels.append(effort)
    if raw_levels and not levels:
        return None, ""
    default = row.get("default_reasoning_level")
    if not isinstance(default, str) or not default:
        default = row.get("default_effort")
    default_str = default if isinstance(default, str) and default in levels else ""
    return levels, default_str


def parse_catalog(rows, protocol, protocol_mode: str = "field", default_protocols: tuple = (),
                  reasoning_levels: tuple = ()):
    """Manual models served over one wire protocol, in launch-catalog form. ``reasoning_levels``: the levels the
    gateway declares every model takes (core/gateways.py), added to the ones a row lists: a directory that writes
    none or only some of them would otherwise narrow the launch card and refuse a level the upstream serves.

    A row whose level list is there and empty (``"supported_reasoning_levels": []``) is a model without reasoning,
    an ordinary chat model: it gets no levels, the gateway's included, and ``no_reasoning`` so the Harnesses do not
    offer their standard ones for it either nor a protocol bridge send it one (backends/gateway/catalog.py)."""
    catalog = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        model = _row_model_id(row)
        if not model or model in DISABLED_MODELS or row.get("status") in {"deprecated", "removed"} or row.get("hidden"):
            continue
        # A row names its wire protocol in ``protocol``; a model served over several lists them all in
        # ``supported_protocols`` too, and is offered on each of them.
        listed = row.get("supported_protocols")
        named = [row.get("protocol"), *(listed if isinstance(listed, list) else ())]
        named = [raw for raw in named if isinstance(raw, str) and raw.strip()]
        if named:
            if protocol not in {gateways.normalize_protocol(raw) for raw in named}:
                continue
        elif protocol_mode == "default":
            if default_protocols and protocol not in default_protocols:
                continue
        else:
            continue
        listed, default = _row_efforts(row)
        levels = listed or []
        if reasoning_levels and listed != []:
            # Levels below low (none, minimal) as the row has them, then low..max in order.
            levels = [level for level in levels if level not in gateways.REASONING_LEVELS] + [
                level for level in gateways.REASONING_LEVELS if level in levels or level in reasoning_levels]
        display_raw = row.get("display_name")
        entry = {
            "display_name": display_raw if isinstance(display_raw, str) and display_raw else model,
            "supported_reasoning_levels": [{"effort": value} for value in levels],
            "default_reasoning_level": default,
        }
        if listed == []:
            entry["no_reasoning"] = True
        upstream_id = row.get("upstream_id")
        if isinstance(upstream_id, str) and upstream_id.strip() and upstream_id.strip() != model:
            entry["upstream_id"] = upstream_id.strip()
        # The context window: some directories name it context_window or max_context_tokens instead of max_tokens.
        window = next((row[key] for key in WINDOW_KEYS if _count(row.get(key))), None)
        if window is not None:
            entry["max_tokens"] = window
        if _count(row.get("max_output_tokens")):
            entry["max_output_tokens"] = row["max_output_tokens"]
        desc = row_description(row)
        if desc:
            entry["description"] = desc
        catalog[model] = entry
    return catalog


def _count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def row_description(row: dict) -> str:
    """A row's ``description`` with what else the directory says of the model that helps pick one: its price factor
    (``display_factor``, like ``0.25x``) and its live health (``realtime_content.text``, like ``99.5% · 192 req/5m``)."""
    parts = []
    desc = row.get("description")
    if isinstance(desc, str) and desc.strip():
        parts.append(desc.strip())
    factor = row.get("display_factor")
    if isinstance(factor, (int, float)) and not isinstance(factor, bool) and math.isfinite(factor) and factor > 0:
        factor = f"{factor:g}x"
    if isinstance(factor, str) and factor.strip():
        parts.append("倍率 " + factor.strip())
    live = row.get("realtime_content")
    health = live.get("text") if isinstance(live, dict) else None
    if isinstance(health, str) and health.strip():
        parts.append(" ".join(health.split()))
    text = " · ".join(parts)
    return text if len(text) <= DESCRIPTION_CHARS else text[:DESCRIPTION_CHARS - 1] + "…"


def cache_path(gateway, state_dir):
    return Path(state_dir) / "native-models" / (gateway.name + ".json")


def saved_rows(gateway, state_dir, max_age=None):
    """The rows of the last directory read, when it is at most ``max_age`` seconds old (any age without one); else None."""
    try:
        saved = read_json(cache_path(gateway, state_dir))
        age = time.time() - saved["updated_at"]
        if 0 <= age and (max_age is None or age <= max_age) and isinstance(saved["rows"], list):
            return [row for row in saved["rows"] if isinstance(row, dict)]
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def cached_catalog(gateway, state_dir, protocol):
    rows = saved_rows(gateway, state_dir, CACHE_SECONDS)
    if rows is None:
        return {}
    return parse_catalog(rows, protocol, protocol_mode=gateway.protocol_mode, default_protocols=gateway.protocols,
                         reasoning_levels=gateway.reasoning_levels)


def refresh_catalog(gateway, state_dir, protocol):
    """The directory read now. A failure other than the gateway refusing the key (``CatalogError.auth``) keeps the last
    directory read, whatever its age, and says so in the gateway's relay.log: a network blip or a 5xx must not empty
    the launch card of the gateway's models. The cache keeps its time, so the next refresh tries the gateway again."""
    try:
        rows = fetch_models(gateway, protocol=protocol)
    except CatalogError as error:
        rows = None if error.auth else saved_rows(gateway, state_dir)
        if rows is None:
            raise
        relay_log(gateway, state_dir)(f"{gateway.name} catalog unavailable, the last one read stands in: {error}")
    else:
        write_json(cache_path(gateway, state_dir), {"updated_at": time.time(), "rows": rows}, ensure_ascii=False)
    return parse_catalog(rows, protocol, protocol_mode=gateway.protocol_mode, default_protocols=gateway.protocols,
                         reasoning_levels=gateway.reasoning_levels)


def catalog(gateway, state_dir, protocol):
    """A fresh cached directory, refreshed when expired; for validating a task's model."""
    return cached_catalog(gateway, state_dir, protocol) or refresh_catalog(gateway, state_dir, protocol)


def catalog_for_harness(gateway, state_dir, harness, *, refresh: bool = False):
    """Cached or refreshed catalog for ``harness`` using ``gateway.wire_for(harness)``."""
    proto, _bridged = gateway.wire_for(harness)
    if not proto:
        return {}
    return refresh_catalog(gateway, state_dir, proto) if refresh else cached_catalog(gateway, state_dir, proto)


def resolve_upstream_model(gateway, model: str, state_dir=None, catalog_rows=None) -> str:
    """Resolve a public catalog model id to its upstream id via adapter hook or cached catalog ``upstream_id``."""
    mod = adapter_module(gateway)
    if mod is not None:
        resolver = getattr(mod, "resolve_upstream_model", None)
        if callable(resolver):
            mapped = resolver(gateway, model)
            if isinstance(mapped, str) and mapped.strip():
                return mapped.strip()
    if isinstance(catalog_rows, dict):
        row = catalog_rows.get(model)
        if isinstance(row, dict) and isinstance(row.get("upstream_id"), str) and row["upstream_id"].strip():
            return row["upstream_id"].strip()
    if state_dir:
        try:
            saved = read_json(cache_path(gateway, state_dir))
            for row in saved.get("rows") or ():
                if isinstance(row, dict) and _row_model_id(row) == model:
                    uid = row.get("upstream_id")
                    if isinstance(uid, str) and uid.strip():
                        return uid.strip()
        except (OSError, ValueError, TypeError, KeyError):
            pass
    return model


def check_model(gateway, state_dir, protocol, model, effort):
    models = catalog(gateway, state_dir, protocol)
    if model not in models:
        raise ValueError(f"模型已不在 {gateway.display} 目录中；请在主聊天发送新消息，在启动卡上选择其他模型")
    supported = [row["effort"] for row in models[model]["supported_reasoning_levels"]]
    if effort and (supported or gateway.protocol_mode == "field") and effort not in supported:
        raise ValueError(f"{gateway.display} 的模型 {model} 不支持推理档位 {effort}"
                         f"（它可选：{'、'.join(supported) or '无'}），请换模型或档位后再发")
    return models
