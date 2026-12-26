"""Single-source detection, restart scrubbing and plain-Chinese guidance for external model overrides."""
from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from pathlib import Path
import re
import shlex
from typing import Any

from covey.core import claude_retention, procfs
from covey.core.state import read_object, write_json

EXACT_OVERRIDE_ENVS = frozenset({
    "ANTHROPIC_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_DEFAULT_FABLE_MODEL",
})

TIER_ORDER = ("default", "opus", "sonnet", "fable", "haiku")
TIER_LABELS = {
    "default": "默认模型",
    "opus": "Opus",
    "sonnet": "Sonnet",
    "fable": "Fable",
    "haiku": "Haiku",
}
SOURCE_LABELS = {
    "bridge_env": "Bridge 运行环境",
    "manager_env": "服务管理器运行环境",
    "shell_env": "当前终端环境变量",
    "claude_settings": "Claude Code 配置文件（settings.json）",
    "wrapper": "外部启动脚本或包装环境",
}

OVERRIDE_CACHE_FILE = "claude-overrides.json"
_CUSTOM_DESC_RE = re.compile(r"^Custom\s+([A-Za-z]+)\s+model\s*\(([^()]+)\)", re.I)
_CLAUDE_VER_RE = re.compile(r"^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$", re.I)
_SECRET_SHAPE_RE = re.compile(r"(?i)^(?:sk-|bearer\s+|[a-z0-9_+/=]{48,}$)")


def is_model_override_env(name: str) -> bool:
    """Whether ``name`` is a Claude/Anthropic model-pinning environment variable."""
    return name in EXACT_OVERRIDE_ENVS or (
        name.startswith("ANTHROPIC_DEFAULT_") and name.endswith("_MODEL")
    )


def strip_model_override_env(mapping: MutableMapping[str, Any]) -> list[str]:
    """Remove all model-pinning variables from ``mapping`` in place; return sorted removed names."""
    removed = sorted(name for name in list(mapping) if isinstance(name, str) and is_model_override_env(name))
    for name in removed:
        del mapping[name]
    return removed


def extract_model_override_env(environ: Mapping[str, Any] | None) -> dict[str, str]:
    """Return ``{var: value}`` of non-empty model-pinning variables in ``environ`` without reading other keys."""
    if not isinstance(environ, Mapping):
        return {}
    found: dict[str, str] = {}
    for name, raw in environ.items():
        if not isinstance(name, str) or not is_model_override_env(name):
            continue
        value = _clean_model_value(raw)
        if value:
            found[name] = value
    return found


def tier_of_env(name: str) -> str:
    """Map an override variable name to its logical Claude tier (``default``, ``opus``, ``sonnet``, ...)."""
    if name == "ANTHROPIC_MODEL":
        return "default"
    if name == "ANTHROPIC_SMALL_FAST_MODEL":
        return "haiku"
    if name.startswith("ANTHROPIC_DEFAULT_") and name.endswith("_MODEL"):
        tier = name[len("ANTHROPIC_DEFAULT_"):-len("_MODEL")].strip("_").lower()
        if tier:
            return tier
    return "default"


def parse_claude_version(model_id: str) -> tuple[str, tuple[int, int]] | None:
    """Parse ``(family, (major, minor))`` from a versioned Claude model id, stripping any route prefix or ``[1m]``."""
    text = str(model_id or "").strip().rsplit("/", 1)[-1]
    text = re.sub(r"\[[^\]]*\]$", "", text).strip()
    match = _CLAUDE_VER_RE.fullmatch(text)
    if not match:
        return None
    return match[1].lower(), (int(match[2]), int(match[3] or 0))


def is_older_version(pinned_id: str, candidate_id: str) -> bool:
    """Whether ``pinned_id`` and ``candidate_id`` belong to the same Claude family with ``pinned < candidate``."""
    pinned = parse_claude_version(pinned_id)
    candidate = parse_claude_version(candidate_id)
    return pinned is not None and candidate is not None and pinned[0] == candidate[0] and pinned[1] < candidate[1]


def custom_override_from_description(description: str) -> tuple[str, str] | None:
    """Extract ``(tier, model_id)`` when Claude CLI reports ``Custom <Tier> model (<id>)``, else None."""
    match = _CUSTOM_DESC_RE.match(str(description or "").strip())
    if not match:
        return None
    model_id = _clean_model_value(match[2])
    return (match[1].lower(), model_id) if model_id else None


def read_settings_overrides(environ: Mapping[str, Any] | None = None) -> tuple[Path, list[tuple[str, str, str]]]:
    """Read-only scan of Claude Code's user ``settings.json`` for model-pinning entries.

    Only inspects model override variables under ``env`` and a versioned top-level ``model`` field;
    never reads or exposes credentials or modifies the file.
    """
    path = claude_retention.settings_path(environ)
    data = read_object(path)
    if not data:
        return path, []
    found: list[tuple[str, str, str]] = []
    env_block = data.get("env")
    if isinstance(env_block, dict):
        for name in sorted(env_block):
            if not isinstance(name, str) or not is_model_override_env(name):
                continue
            value = _clean_model_value(env_block.get(name))
            if value:
                found.append((tier_of_env(name), name, value))
    top_model = _clean_model_value(data.get("model"))
    if top_model and parse_claude_version(top_model) is not None:
        found.append(("default", "model", top_model))
    return path, found


def family_max_versions(catalog_models: dict) -> dict[str, tuple[tuple[int, int], str]]:
    """Highest known ``(version_tuple, model_id)`` per Claude family seen in ``catalog_models``."""
    best: dict[str, tuple[tuple[int, int], str]] = {}
    if not isinstance(catalog_models, dict):
        return best
    for slug, row in catalog_models.items():
        candidates = [slug]
        if isinstance(row, dict) and isinstance(row.get("resolved_model"), str):
            candidates.append(row["resolved_model"])
        for candidate in candidates:
            parsed = parse_claude_version(str(candidate or ""))
            if parsed is None:
                continue
            family, version = parsed
            prev = best.get(family)
            if prev is None or version > prev[0]:
                best[family] = (version, str(candidate).strip())
    return best


def refresh_cache_path(state_dir) -> Path:
    """Path to ``<state_dir>/native-models/claude-overrides.json``."""
    return Path(state_dir) / "native-models" / OVERRIDE_CACHE_FILE


def read_refresh_cache(state_dir) -> dict:
    """Read ``native-models/claude-overrides.json`` cache; {} when absent or unreadable."""
    if not state_dir:
        return {}
    try:
        return read_object(refresh_cache_path(state_dir))
    except OSError:
        return {}


def write_refresh_cache(state_dir, payload: dict) -> None:
    """Persist public override-comparison metadata to ``native-models/claude-overrides.json``."""
    if not state_dir:
        return
    write_json(refresh_cache_path(state_dir), payload, ensure_ascii=False)


def _clean_model_value(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    value = " ".join(raw.split()).strip()
    if not value or _SECRET_SHAPE_RE.match(value):
        return ""
    return (value[:119] + "…") if len(value) > 120 else value


def _short_path(path: Path, environ: Mapping[str, Any] | None = None) -> str:
    home = str(environ.get("HOME") or "").strip() if isinstance(environ, Mapping) else ""
    base = Path(home).expanduser() if home else Path.home()
    try:
        rel = path.relative_to(base)
        return f"~/{rel}"
    except ValueError:
        return str(path)


def _best_native_upgrade(
    tier: str,
    pinned: str,
    native_defaults: dict[str, str],
    catalog_max: dict[str, tuple[tuple[int, int], str]],
) -> str:
    candidates: list[str] = []
    if tier in native_defaults and native_defaults[tier]:
        candidates.append(native_defaults[tier])
    parsed_pinned = parse_claude_version(pinned)
    if parsed_pinned is not None:
        family = parsed_pinned[0]
        if family in native_defaults and native_defaults[family]:
            candidates.append(native_defaults[family])
        if family in catalog_max:
            candidates.append(catalog_max[family][1])
    best_ver: tuple[int, int] | None = None
    best_id = ""
    for candidate in candidates:
        if not is_older_version(pinned, candidate):
            continue
        parsed = parse_claude_version(candidate)
        if parsed is not None and (best_ver is None or parsed[1] > best_ver):
            best_ver = parsed[1]
            best_id = candidate
    return best_id


def _guidance_steps(sources: set[str], settings_display: str, state_dir=None) -> list[str]:
    steps: list[str] = []
    if "bridge_env" in sources or "manager_env" in sources:
        state_text = str(state_dir or "").strip()
        state_arg = f" --state-dir {shlex.quote(state_text)}" if state_text else ""
        steps.append(
            "重启 Covey 服务以清掉进程里残留的旧模型变量："
            f"python3 -B bin/covey_service.py restart{state_arg}"
            "（若服务管理器环境里仍残留，先按 docs/deploy.md 重启服务管理器）。"
        )
    if "claude_settings" in sources:
        target = settings_display or "~/.claude/settings.json"
        steps.append(
            f"打开 {target}，删掉 env 里的 ANTHROPIC_DEFAULT_*_MODEL / ANTHROPIC_MODEL"
            "（或去掉顶层写死的 model 字段）后保存；Covey 不会自动改你的配置文件。"
        )
    if "wrapper" in sources:
        steps.append(
            "检查启动 Claude Code 的外部包装脚本或网关配置，移除不再需要的 ANTHROPIC_DEFAULT_*_MODEL / "
            "ANTHROPIC_MODEL 固定映射（若网关必须带路由前缀，则把脚本里的版本号同步更新到新版）；"
            "改完后无需重启 Covey，等待模型目录自动刷新即可。"
        )
    if "shell_env" in sources:
        steps.append(
            "检查终端启动脚本（如 ~/.bashrc、~/.zshrc）里的 export ANTHROPIC_DEFAULT_*_MODEL / "
            "ANTHROPIC_MODEL 并移除，避免后续手动启动服务时再次带入旧版本。"
        )
    return steps


def report(
    state_dir,
    *,
    environ: Mapping[str, Any] | None = None,
    bridge_env: Mapping[str, Any] | None = None,
    manager_env: Mapping[str, Any] | None = None,
    shell_env: Mapping[str, Any] | None = None,
) -> dict | None:
    """Inspect all read-only sources for external Claude model pins; return structured report or None when clean.

    Never spawns subprocesses, never modifies external files, and never exposes non-model environment variables.
    """
    saved_models: dict = {}
    if state_dir:
        try:
            saved = read_object(Path(state_dir) / "launch-models" / "claude.json")
            if isinstance(saved.get("models"), dict):
                saved_models = saved["models"]
        except OSError:
            saved_models = {}

    refresh_cache = read_refresh_cache(state_dir)
    raw_native = refresh_cache.get("native_defaults")
    native_defaults = (
        {str(k).lower(): _clean_model_value(v) for k, v in raw_native.items() if isinstance(k, str) and _clean_model_value(v)}
        if isinstance(raw_native, dict)
        else {}
    )
    catalog_max = family_max_versions(saved_models)

    raw_items: list[dict[str, str]] = []
    explained_tiers: set[str] = set()
    seen_keys: set[tuple[str, str, str]] = set()

    def add(tier: str, var: str, source: str, pinned: str, path: str = "") -> None:
        key = (tier, source, var)
        if key in seen_keys or not pinned:
            return
        seen_keys.add(key)
        raw_items.append({
            "tier": tier,
            "var": var,
            "source": source,
            "pinned": pinned,
            "path": path,
        })

    for source, mapping in (("bridge_env", bridge_env), ("manager_env", manager_env), ("shell_env", shell_env)):
        for var, pinned in sorted(extract_model_override_env(mapping).items()):
            tier = tier_of_env(var)
            explained_tiers.add(tier)
            add(tier, var, source, pinned)

    settings_path, settings_entries = read_settings_overrides(environ)
    settings_display = _short_path(settings_path, environ)
    for tier, var, pinned in settings_entries:
        explained_tiers.add(tier)
        add(tier, var, "claude_settings", pinned, path=settings_display)

    # Wrapper-injected overrides: only report tiers not already explained by process env or settings.json.
    wrapper_sources: dict[str, str] = {}
    cached_wrappers = refresh_cache.get("wrapper_pins")
    if isinstance(cached_wrappers, dict):
        for tier, pinned in cached_wrappers.items():
            cleaned = _clean_model_value(pinned)
            if isinstance(tier, str) and cleaned:
                wrapper_sources[tier.lower()] = cleaned
    for slug, row in saved_models.items():
        if not isinstance(row, dict) or not row.get("override_pinned"):
            continue
        tier = str(slug).lower()
        pinned = _clean_model_value(row.get("resolved_model") or "")
        if tier in TIER_LABELS and pinned:
            wrapper_sources.setdefault(tier, pinned)
    for tier, pinned in sorted(wrapper_sources.items()):
        if tier not in explained_tiers:
            add(tier, "", "wrapper", pinned)

    if not raw_items:
        return None

    from covey.core import model_names

    items: list[dict[str, Any]] = []
    for entry in raw_items:
        tier = entry["tier"]
        pinned = entry["pinned"]
        native = _best_native_upgrade(tier, pinned, native_defaults, catalog_max)
        stale = bool(native)
        pinned_display = model_names.model_name(pinned) or pinned
        native_display = (model_names.model_name(native) or native) if native else ""
        tier_label = TIER_LABELS.get(tier, tier.capitalize())
        summary = (
            f"{tier_label} 被锁在 {pinned_display}，但新版 CLI 原生已支持 {native_display}"
            if stale
            else f"{tier_label} 被固定为 {pinned_display}（升级 CLI 后可能停在旧版）"
        )
        item: dict[str, Any] = {
            "harness": "claude",
            "tier": tier,
            "var": entry["var"],
            "source": entry["source"],
            "source_label": SOURCE_LABELS.get(entry["source"], entry["source"]),
            "pinned": pinned,
            "pinned_display": pinned_display,
            "native": native,
            "native_display": native_display,
            "stale": stale,
            "summary": summary,
        }
        if entry["path"]:
            item["path"] = entry["path"]
        items.append(item)

    tier_rank = {name: idx for idx, name in enumerate(TIER_ORDER)}
    items.sort(key=lambda it: (not it["stale"], tier_rank.get(it["tier"], len(TIER_ORDER)), it["source"], it["var"]))

    any_stale = any(item["stale"] for item in items)
    status = "stale" if any_stale else "pinned"
    headline = (
        "外部配置把 Claude Code 钉死在旧版"
        if any_stale
        else "检测到外部固定了 Claude Code 模型版本"
    )
    detail = (
        "新版 CLI 已支持更高版本模型，但以下外部覆写把默认档位锁在了旧版；Covey 不会自动改动你的外部环境或脚本，请按步骤手动解除。"
        if any_stale
        else "以下外部覆写指定了固定模型版本，升级 CLI 后菜单和默认档位可能停在旧版；Covey 不会自动改动你的外部环境或脚本。"
    )
    steps = _guidance_steps({item["source"] for item in items}, settings_display, state_dir=state_dir)
    return {
        "status": status,
        "headline": headline,
        "detail": detail,
        "items": items,
        "steps": steps,
    }


def read_proc_model_overrides(pid: int | None) -> dict[str, str]:
    """Read only model-pinning variables from process ``pid``'s environment; {} on permission or OS error."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return {}
    raw_env = procfs.pid_environ(pid)
    return extract_model_override_env(raw_env) if raw_env else {}
