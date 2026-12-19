"""Remote execution targets for supported Harnesses (default off).

Controlled by ``COVEY_EXEC_TARGETS``: empty or ``0``/``off``/``false`` leaves the feature off (reads no file, starts no
thread, changes nothing). ``1``/``true``/``yes``/``on`` reads ``<data_home>/exec_targets.json``; any other non-empty
value is read as the JSON config path directly. Each target maps an empty local placeholder workspace directory on this
machine to a remote executor node reached via the relay. Standard library plus ``core/env`` and ``core/paths``.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import threading
import time
from pathlib import Path

import covey.core.env as cenv
from covey.core.paths import data_home

SWITCH = "COVEY_EXEC_TARGETS"
FILE_NAME = "exec_targets.json"
DEFAULT_TIMEOUT_SECONDS = 660
PROBE_SECONDS = 3.0
SUPPORTED_HARNESSES = ("agy", "claude", "codex")
HARNESS_TITLES = {"agy": "Antigravity", "claude": "Claude Code", "codex": "Codex"}
_OFF = frozenset({"", "0", "false", "no", "off"})
_ON = frozenset({"1", "true", "yes", "on"})
# Host-side browser/plugin MCP servers that must never leak into a remote-execution session.
BLOCKED_REMOTE_MCP_NAMES = frozenset({"bridge_browser"})
BLOCKED_REMOTE_MCP_PREFIXES = ("browser_", "plugin_", "plugin:")


@dataclasses.dataclass(frozen=True)
class ExecTarget:
    """One remote execution target mapped from an empty local placeholder workspace."""

    name: str
    workdir: Path
    node: str
    relay_url: str
    key_file: Path
    remote_root: str = ""
    direct_relay: str = "auto"
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    config_error: str = ""
    harnesses: tuple[str, ...] = ()


def supported_harnesses(target: ExecTarget | None = None) -> tuple[str, ...]:
    """Harnesses supported for ``target`` (global support intersected with optional per-target ``harnesses``).

    Fails closed (returns ``()``) whenever ``target.config_error`` is non-empty.
    """
    if target is None:
        return SUPPORTED_HARNESSES
    if target.config_error:
        return ()
    if not target.harnesses:
        return SUPPORTED_HARNESSES
    return tuple(h for h in target.harnesses if h in SUPPORTED_HARNESSES)


def harness_titles(harnesses) -> str:
    """Human-readable display names for a sequence of harness ids."""
    return " / ".join(HARNESS_TITLES.get(h, h) for h in harnesses)


def harness_refusal(target: ExecTarget, harness: str) -> str:
    """Return a Chinese refusal reason when ``harness`` cannot start on ``target``, or '' when allowed."""
    if target.config_error:
        return target.config_error
    allowed = supported_harnesses(target)
    if harness in allowed:
        return ""
    if allowed:
        who = HARNESS_TITLES.get(harness, harness)
        return (
            f"远端执行目标 {target.node} 仅允许使用 {harness_titles(allowed)}（当前后端：{who}），"
            "这一轮没有开始；不会回退到本机执行。"
        )
    return (
        f"远端执行目标 {target.node} 没有可用的远端后端，"
        "这一轮没有开始；不会回退到本机执行，请检查 exec_targets.json 后重试。"
    )


def _parse_harnesses(entry: dict, label: str) -> tuple[tuple[str, ...], str]:
    """Parse optional ``entry['harnesses']`` with strict fail-closed validation."""
    if "harnesses" not in entry or entry["harnesses"] is None:
        return (), ""
    raw = entry["harnesses"]
    if not isinstance(raw, list) or not raw:
        return (), (
            f"远端执行目标 {label} 的 harnesses 配置无效（必须为非空字符串列表），"
            "这一轮没有开始；不会回退到本机执行，请修正 exec_targets.json 后重试。"
        )
    seen: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            return (), (
                f"远端执行目标 {label} 的 harnesses 配置包含非字符串或空项，"
                "这一轮没有开始；不会回退到本机执行，请修正 exec_targets.json 后重试。"
            )
        h = item.strip().lower()
        if h not in seen:
            seen.append(h)
    harnesses = tuple(seen)
    supported = tuple(h for h in harnesses if h in SUPPORTED_HARNESSES)
    if not supported:
        return harnesses, (
            f"远端执行目标 {label} 配置的 harnesses（{', '.join(harnesses)}）"
            f"与当前支持远端执行的后端（{harness_titles(SUPPORTED_HARNESSES)}）无交集，"
            "这一轮没有开始；不会回退到本机执行，请修正 exec_targets.json 后重试。"
        )
    return harnesses, ""


def enabled(environ=None) -> bool:
    """Whether remote execution targets are enabled by ``COVEY_EXEC_TARGETS``."""
    raw = cenv.get(SWITCH, "", os.environ if environ is None else environ).strip()
    return raw.lower() not in _OFF


def config_path(environ=None) -> Path | None:
    """Path to the exec_targets JSON config when enabled, else None."""
    env = os.environ if environ is None else environ
    raw = cenv.get(SWITCH, "", env).strip()
    if raw.lower() in _OFF:
        return None
    if raw.lower() in _ON:
        return data_home() / FILE_NAME
    return Path(raw).expanduser().resolve(strict=False)


def _resolve_relay(entry: dict, cfg_dir: Path, label: str) -> tuple[str, Path, str]:
    relay_url = str(entry.get("relay_url") or "").strip().rstrip("/")
    raw_key = str(entry.get("key_file") or "").strip()
    raw_cfg = str(entry.get("relay_config") or "").strip()
    if raw_cfg and (not relay_url or not raw_key):
        cfg_file = Path(raw_cfg).expanduser()
        if not cfg_file.is_absolute():
            cfg_file = cfg_dir / cfg_file
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            return "", Path(), (
                f"远端执行目标 {label} 的中转配置无法读取（{cfg_file}: {type(exc).__name__}），"
                "这一轮没有开始；不会回退到本机执行，请检查 exec_targets.json 后重试。"
            )
        if not isinstance(data, dict):
            return "", Path(), (
                f"远端执行目标 {label} 的中转配置格式无效（{cfg_file} 不是 JSON 对象），"
                "这一轮没有开始；不会回退到本机执行，请检查 exec_targets.json 后重试。"
            )
        if not relay_url:
            relay_url = str(data.get("base_url") or "").strip().rstrip("/")
        if not raw_key:
            kf = str(data.get("key_file") or "").strip()
            if kf:
                kf_path = Path(kf).expanduser()
                if not kf_path.is_absolute():
                    kf_path = cfg_file.parent / kf_path
                raw_key = str(kf_path)
    if not relay_url or not raw_key:
        missing = "relay_url/base_url" if not relay_url else "key_file"
        return "", Path(), (
            f"远端执行目标 {label} 缺少有效的 {missing} 配置，"
            "这一轮没有开始；不会回退到本机执行，请检查 exec_targets.json 后重试。"
        )
    key_path = Path(raw_key).expanduser()
    if not key_path.is_absolute():
        key_path = cfg_dir / key_path
    return relay_url, key_path.resolve(strict=False), ""


@dataclasses.dataclass(frozen=True)
class LoadResult:
    """Result of loading ``exec_targets.json``; ``error`` is non-empty when enabled but unreadable/corrupt."""

    targets: dict[str, ExecTarget]
    error: str = ""


def load_result(environ=None) -> LoadResult:
    """Load configured remote targets, distinguishing feature-off from unreadable/corrupt primary config."""
    path = config_path(environ)
    if path is None:
        return LoadResult({}, "")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return LoadResult(
            {},
            f"已开启远端执行开关（{SWITCH}），但主配置文件不存在（{path}）；"
            "这一轮没有开始，不会回退到本机执行，请检查配置或关闭开关后重试。",
        )
    except PermissionError:
        return LoadResult(
            {},
            f"已开启远端执行开关（{SWITCH}），但主配置文件无权读取（{path}: PermissionError）；"
            "这一轮没有开始，不会回退到本机执行，请检查文件权限后重试。",
        )
    except OSError as exc:
        return LoadResult(
            {},
            f"已开启远端执行开关（{SWITCH}），但主配置文件无法读取（{path}: {type(exc).__name__}）；"
            "这一轮没有开始，不会回退到本机执行，请检查配置后重试。",
        )
    try:
        raw = json.loads(text)
    except ValueError as exc:
        logging.getLogger(__name__).warning("exec_targets config corrupt (%s): %s", path, type(exc).__name__)
        return LoadResult(
            {},
            f"已开启远端执行开关（{SWITCH}），但主配置文件 JSON 损坏（{path}: {type(exc).__name__}）；"
            "这一轮没有开始，不会回退到本机执行，请修正 JSON 后重试。",
        )
    if not isinstance(raw, dict):
        return LoadResult(
            {},
            f"已开启远端执行开关（{SWITCH}），但主配置文件格式无效（{path} 顶层不是 JSON 对象）；"
            "这一轮没有开始，不会回退到本机执行，请修正配置后重试。",
        )
    if "targets" in raw:
        if not isinstance(raw["targets"], dict):
            return LoadResult(
                {},
                f"已开启远端执行开关（{SWITCH}），但主配置文件的 targets 字段不是 JSON 对象（{path}）；"
                "这一轮没有开始，不会回退到本机执行，请修正配置后重试。",
            )
        mapping = raw["targets"]
    else:
        mapping = raw
    found: dict[str, ExecTarget] = {}
    for name, entry in mapping.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(entry, dict):
            continue
        clean_name = name.strip()
        raw_workdir = str(entry.get("workdir") or "").strip()
        if not raw_workdir:
            continue
        workdir = Path(raw_workdir).expanduser().resolve(strict=False)
        node = str(entry.get("node") or clean_name).strip()
        remote_root = str(entry.get("remote_root") or "").strip()
        direct = str(entry.get("direct_relay") or "auto").strip().lower() or "auto"
        try:
            timeout_s = max(60, int(entry.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)))
        except (TypeError, ValueError):
            timeout_s = DEFAULT_TIMEOUT_SECONDS
        harnesses, harness_err = _parse_harnesses(entry, node or clean_name)
        if not node:
            found[clean_name] = ExecTarget(
                name=clean_name, workdir=workdir, node="", relay_url="", key_file=Path(),
                remote_root=remote_root, direct_relay=direct, timeout_seconds=timeout_s,
                config_error=f"远端执行目标 {clean_name} 缺少有效的 node 名称，这一轮没有开始；不会回退到本机执行。",
                harnesses=harnesses,
            )
            continue
        relay_url, key_file, relay_err = _resolve_relay(entry, path.parent, node)
        found[clean_name] = ExecTarget(
            name=clean_name,
            workdir=workdir,
            node=node,
            relay_url=relay_url,
            key_file=key_file,
            remote_root=remote_root,
            direct_relay=direct,
            timeout_seconds=timeout_s,
            config_error=harness_err or relay_err,
            harnesses=harnesses,
        )
    return LoadResult(found, "")


def load(environ=None) -> dict[str, ExecTarget]:
    """Load configured remote targets keyed by target name; invalid declared workdirs keep ``config_error``."""
    return load_result(environ).targets


def resolve(workdir, environ=None) -> tuple[ExecTarget | None, str]:
    """Resolve ``(target, error)`` for ``workdir``.

    Returns ``(None, "")`` only when the switch is off or the primary config is valid and does not declare
    ``workdir``. Returns ``(None, error)`` when the switch is on but the primary config cannot be read/parsed,
    and ``(target, target.config_error)`` when ``workdir`` matches a declared remote target.
    """
    if not enabled(environ):
        return None, ""
    loaded = load_result(environ)
    if loaded.error:
        return None, loaded.error
    if not workdir:
        return None, ""
    try:
        resolved = Path(workdir).expanduser().resolve(strict=False)
    except OSError as exc:
        return None, (
            f"已开启远端执行开关（{SWITCH}），但工作区路径无法解析（{type(exc).__name__}），"
            "无法确认是否属于远端执行目标；这一轮没有开始，不会回退到本机执行。"
        )
    for target in loaded.targets.values():
        if target.workdir == resolved:
            return target, target.config_error
    return None, ""


def match(workdir, environ=None) -> ExecTarget | None:
    """Return the configured ``ExecTarget`` matching ``workdir``, or None when off, unreadable, or unmatched."""
    target, _ = resolve(workdir, environ)
    return target


def is_remote_workdir(workdir, environ=None) -> bool:
    """Fail-closed check: True when ``workdir`` belongs to a remote execution target or remote config is broken."""
    target, error = resolve(workdir, environ)
    return target is not None or bool(error)


def filter_remote_mcp_servers(servers: dict | None) -> dict:
    """Drop host-side browser/plugin MCP entries before mounting MCP servers for a remote-execution turn."""
    if not isinstance(servers, dict):
        return {}
    kept: dict = {}
    for name, cfg in servers.items():
        key = str(name or "").strip().lower()
        if not key or key in BLOCKED_REMOTE_MCP_NAMES:
            continue
        if any(key.startswith(prefix) for prefix in BLOCKED_REMOTE_MCP_PREFIXES):
            continue
        kept[name] = cfg
    return kept


def _should_bypass_proxy(url: str, mode: str) -> bool:
    import urllib.parse

    flag = (mode or "auto").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    if flag in ("0", "false", "no", "off"):
        return False
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1") or host.endswith(".feishuapp.com")


def _age_words(age_sec) -> str:
    try:
        sec = float(age_sec)
    except (TypeError, ValueError):
        return ""
    if sec < 0:
        return ""
    if sec < 90:
        return f"{int(round(sec))} 秒前"
    if sec < 5400:
        return f"{int(round(sec / 60))} 分钟前"
    if sec < 48 * 3600:
        return f"{round(sec / 3600, 1)} 小时前"
    return f"{int(round(sec / 86400))} 天前"


PROBE_CACHE_SECONDS = 15.0  # Short TTL cache for positive probe_online results; failures/offline invalidate immediately.
_PROBE_CACHE_LOCK = threading.Lock()
_PROBE_CACHE: dict[tuple[str, str, str], float] = {}


def invalidate_probe_cache(target: ExecTarget | None = None) -> None:
    """Clear cached online probes (all or for one ExecTarget)."""
    with _PROBE_CACHE_LOCK:
        if target is None:
            _PROBE_CACHE.clear()
        else:
            key = (target.relay_url.rstrip("/"), target.node.lower(), str(target.key_file))
            _PROBE_CACHE.pop(key, None)


PROBE_RETRY_DELAYS = (0.5, 1.5)  # Backoff delays (seconds) for transient relay TLS/timeout/429/5xx errors.
TRANSIENT_PROBE_HTTP = frozenset({429, 502, 503, 504})
MAX_PROBE_RETRY_WAIT = 5.0


def _is_timeout_error(exc: BaseException) -> bool:
    """Return True when a probe exception represents a socket/connect/read timeout."""
    if isinstance(exc, TimeoutError):
        return True
    reason = getattr(exc, "reason", None)
    if isinstance(reason, TimeoutError):
        return True
    text = f"{type(exc).__name__} {reason if reason is not None else exc}".lower()
    return "timed out" in text or "timeout" in text


def _retry_after_delay(exc, fallback: float) -> float:
    """Respect numeric Retry-After headers when backing off, bounded by MAX_PROBE_RETRY_WAIT."""
    if fallback <= 0:
        return 0.0
    headers = getattr(exc, "headers", None)
    raw = headers.get("Retry-After") if headers is not None else None
    if raw is None:
        return fallback
    try:
        sec = float(str(raw).strip())
    except (TypeError, ValueError):
        return fallback
    if sec <= 0:
        return fallback
    return min(max(fallback, sec), MAX_PROBE_RETRY_WAIT)


def classify_probe_error(reason: str) -> str:
    """Classify a failed probe's reason string into a fine-grained error code when none was provided."""
    text = str(reason or "")
    low = text.lower()
    if "429" in low or "限流" in text or "rate limit" in low or "too many requests" in low:
        return "remote_relay_rate_limited"
    if any(tok in low for tok in ("timeout", "timed out", "502", "503", "504", "tls", "ssl", "eof", "connection reset")) or any(
        tok in text for tok in ("超时", "临时错误", "无法连上", "中转服务", "临时抖动")
    ):
        if any(tok in text for tok in ("密钥", "配置", "401", "403")):
            return "workdir_missing"
        return "remote_relay_transient"
    if any(tok in text for tok in ("密钥", "exec_targets.json", "配置", "HTTP 401", "HTTP 403", "HTTP 400", "HTTP 404")):
        return "workdir_missing"
    return "remote_offline"


def _probe_online_impl(
    target: ExecTarget,
    *,
    timeout: float = PROBE_SECONDS,
    retry_delays: tuple[float, ...] = PROBE_RETRY_DELAYS,
) -> tuple[bool, str, str]:
    """Check whether ``target.node`` is online on its relay, returning ``(ok, reason, error_code)``.

    Distinguishes relay rate-limiting (HTTP 429 -> ``"remote_relay_rate_limited"``), transient relay
    timeout/network/TLS/502-504 glitches (``"remote_relay_transient"``), an offline/unregistered remote node
    (``"remote_offline"``, fail-closed without blind auto-retry), and config/key/auth failures
    (``"workdir_missing"``, fail-closed). Never logs or returns secrets.
    """
    import urllib.error
    import urllib.request

    if target.config_error:
        return False, target.config_error, "workdir_missing"
    cache_key = (target.relay_url.rstrip("/"), target.node.lower(), str(target.key_file))
    now_mono = time.monotonic()
    with _PROBE_CACHE_LOCK:
        exp = _PROBE_CACHE.get(cache_key)
        if exp is not None and now_mono < exp:
            return True, "", ""
    try:
        key = target.key_file.read_text(encoding="utf-8-sig").strip()
    except OSError as exc:
        invalidate_probe_cache(target)
        return (False,
                f"远端执行端 {target.node} 的密钥文件无法读取（{type(exc).__name__}），这一轮没有开始；请检查 exec_targets.json 配置。",
                "workdir_missing")
    if not key:
        invalidate_probe_cache(target)
        return (False,
                f"远端执行端 {target.node} 的密钥文件为空，这一轮没有开始；请检查 exec_targets.json 配置。",
                "workdir_missing")

    url = f"{target.relay_url.rstrip('/')}/sync/exec/nodes"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if _should_bypass_proxy(url, target.direct_relay) else None
    delays = tuple(retry_delays or ())
    data = None
    for attempt in range(len(delays) + 1):
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            method="GET",
        )
        try:
            ctx = opener.open(req, timeout=timeout) if opener is not None else urllib.request.urlopen(req, timeout=timeout)
            with ctx as resp:
                data = json.loads(resp.read().decode("utf-8") or "{}")
            break
        except urllib.error.HTTPError as exc:
            if exc.code in TRANSIENT_PROBE_HTTP:
                if attempt < len(delays):
                    wait = _retry_after_delay(exc, delays[attempt])
                    if wait > 0:
                        time.sleep(wait)
                    continue
                invalidate_probe_cache(target)
                if exc.code == 429:
                    return (False,
                            f"远端执行端 {target.node} 的中转服务触发限流（HTTP 429），这一轮没有开始；系统将自动重试，也可以稍后手动重试。",
                            "remote_relay_rate_limited")
                return (False,
                        f"远端执行端 {target.node} 的中转服务返回临时错误 HTTP {exc.code}，这一轮没有开始；系统将自动重试，也可以稍后手动重试。",
                        "remote_relay_transient")
            invalidate_probe_cache(target)
            return (False,
                    f"远端执行端 {target.node} 的中转服务返回 HTTP {exc.code}，这一轮没有开始；请检查密钥或中转状态后重试。",
                    "workdir_missing")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            if attempt < len(delays):
                if delays[attempt] > 0:
                    time.sleep(delays[attempt])
                continue
            invalidate_probe_cache(target)
            reason = getattr(exc, "reason", exc)
            if _is_timeout_error(exc):
                return (False,
                        f"连接远端执行端 {target.node} 的中转服务超时（{reason}），这一轮没有开始；系统将自动重试，也可以稍后手动重试。",
                        "remote_relay_transient")
            return (False,
                    f"无法连上远端执行端 {target.node} 的中转服务（{reason}），这一轮没有开始；系统将自动重试，也可以稍后手动重试。",
                    "remote_relay_transient")

    nodes = data.get("nodes") if isinstance(data, dict) else None
    if isinstance(nodes, list):
        for item in nodes:
            if not isinstance(item, dict):
                continue
            if str(item.get("node") or "").strip().lower() != target.node.lower():
                continue
            if item.get("online") is True:
                with _PROBE_CACHE_LOCK:
                    if len(_PROBE_CACHE) > 64:
                        _PROBE_CACHE.clear()
                    _PROBE_CACHE[cache_key] = time.monotonic() + PROBE_CACHE_SECONDS
                return True, "", ""
            invalidate_probe_cache(target)
            age = _age_words(item.get("age_sec"))
            seen = f"（最后在线：{age}）" if age else ""
            return (False,
                    (f"远端执行端 {target.node} 当前离线{seen}，这一轮没有开始；"
                     "请先确认远端执行端已启动后点「现在重试」或发「继续」。"),
                    "remote_offline")
    invalidate_probe_cache(target)
    return (False,
            (f"远端执行端 {target.node} 尚未上线（中转未收到心跳），这一轮没有开始；"
             "请先确认远端执行端已启动后点「现在重试」或发「继续」。"),
            "remote_offline")


def probe_online(
    target: ExecTarget,
    *,
    timeout: float = PROBE_SECONDS,
    retry_delays: tuple[float, ...] = PROBE_RETRY_DELAYS,
) -> tuple[bool, str]:
    """Check whether ``target.node`` is online on its relay. Retries transient TLS/read/429/5xx glitches. Never logs or returns secrets."""
    ok, reason, _code = _probe_online_impl(target, timeout=timeout, retry_delays=retry_delays)
    return ok, reason


_DEFAULT_PROBE_ONLINE = probe_online


def probe_online_detail(
    target: ExecTarget,
    *,
    timeout: float = PROBE_SECONDS,
    retry_delays: tuple[float, ...] = PROBE_RETRY_DELAYS,
) -> tuple[bool, str, str]:
    """Return ``(ok, reason, error_code)``; respects test patches on ``probe_online`` for backwards compatibility."""
    if probe_online is not _DEFAULT_PROBE_ONLINE:
        ok, reason = probe_online(target)
        return ok, reason, "" if ok else classify_probe_error(reason)
    return _probe_online_impl(target, timeout=timeout, retry_delays=retry_delays)


def format_timestamp() -> str:
    """ISO-like local timestamp helper for diagnostics."""
    return time.strftime("%Y-%m-%d %H:%M:%S")
