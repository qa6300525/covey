"""Model resource attribution and USD/1M-token pricing table (builtin reference rates + local overrides)."""
from __future__ import annotations

import math
import re
import time
from pathlib import Path

from covey.core import gateways, providers
from covey.core.locks import resource_lock
from covey.core.model_names import PRESET_RE, readable_model, vendor_of
from covey.core.paths import data_home
from covey.core.state import read_object, write_json

PRICING_FILE = "model-pricing.json"
MAX_RATE_USD = 10_000.0
RATE_FIELDS = ("input", "output", "cache_read", "cache_write")
FULL_TOKEN_FIELDS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")

# Short tier aliases used by Claude Code before resolution.
TIER_ALIASES = {
    "opus": "claude-opus",
    "sonnet": "claude-sonnet",
    "haiku": "claude-haiku",
    "fable": "claude-fable",
}

ACRONYMS = frozenset({
    "sso", "api", "llm", "llmgw", "maso", "ai", "ny", "us", "eu", "uk", "cn",
    "sg", "jp", "hk", "id", "vip", "sdk", "cli", "aws", "gcp",
})

MODEL_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9.:/_-]{0,127}$")


def pricing_path(state_dir=None) -> Path:
    """Path to ``model-pricing.json`` inside ``state_dir`` when given, else ``data_home()``."""
    if state_dir is not None:
        return Path(state_dir) / PRICING_FILE
    return data_home() / PRICING_FILE


def _finite_nonneg(value) -> float | None:
    if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= MAX_RATE_USD:
        return round(float(value), 6)
    return None


def _clean_bare_model(raw: str) -> str:
    """Strip route prefixes, ``[1m]`` context brackets, ``-YYYY-MM-DD`` dates and reasoning budget suffixes."""
    text = str(raw or "").strip().rsplit("/", 1)[-1]
    text = re.sub(r"\[[^\]]*\]$", "", text).strip()
    if not text or text.startswith("<"):
        return ""
    m_date = re.fullmatch(r"(.+?)[-_](\d{4}-?\d{2}-?\d{2})", text)
    if m_date and len(m_date.group(2).replace("-", "")) == 8 and m_date.group(2).replace("-", "").startswith("20"):
        text = m_date.group(1)
    preset = PRESET_RE.fullmatch(text)
    if preset:
        text = preset["base"]
    text = text.strip().lower()
    if not text or text == "default":
        return ""
    if text in TIER_ALIASES:
        return TIER_ALIASES[text]
    parts = [w for w in re.split(r"[-_]+", text) if w]
    if parts[:1] == ["ali"] and len(parts) > 1:
        parts = parts[1:]
    norm = []
    for word in parts:
        ver = re.fullmatch(r"gpt(\d)(\d?)", word)
        if ver:
            norm.extend(["gpt", ver.group(1) + ("." + ver.group(2) if ver.group(2) else "")])
        else:
            norm.append(word)
    if len(norm) >= 3 and norm[0] == "gpt" and re.fullmatch(r"\d+", norm[1]) and re.fullmatch(r"\d", norm[2]):
        norm[1:3] = [norm[1] + "." + norm[2]]
    while len(norm) > 2 and re.fullmatch(r"\d", norm[-1]) and re.fullmatch(r"\d+", norm[-2]):
        norm[-2:] = [norm[-2] + "." + norm[-1]]
    return "-".join(norm)


def _format_model_title(key: str) -> str:
    """Readable full model name including brand (e.g. ``claude-opus-5.5`` -> ``Claude Opus 5.5``)."""
    base = readable_model(key)
    replacements = (
        (r"\bQwq\b", "QwQ"),
        (r"\bGlm\b", "GLM"),
    )
    for pattern, repl in replacements:
        base = re.sub(pattern, repl, base)
    return base


def model_identity(harness: str, model: str = "", resolved_model: str = "", harness_title: str = "") -> dict:
    """Canonical ``{key, title, vendor}`` for the model a job ran."""
    h_id = str(harness or "").strip().lower() or "unknown"
    h_label = str(harness_title or "").strip() or h_id.upper()
    res_clean = _clean_bare_model(resolved_model)
    req_clean = _clean_bare_model(model)
    chosen = res_clean if (res_clean and (not req_clean or req_clean in TIER_ALIASES.values())) else (req_clean or res_clean)
    if not chosen:
        return {
            "key": f"{h_id}:default",
            "title": f"{h_label}（默认模型）",
            "vendor": vendor_of(h_id, "", ""),
        }
    title = _format_model_title(chosen)
    return {
        "key": chosen,
        "title": title,
        "vendor": vendor_of(h_id, chosen, title),
    }


def _slug_title(slug: str) -> str:
    words = [w for w in re.split(r"[-_]+", slug.strip()) if w]
    out = []
    for w in words:
        low = w.lower()
        if low in ACRONYMS:
            out.append(low.upper())
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out) if out else slug


def provider_identity(harness: str, model: str = "", harness_title: str = "") -> dict:
    """Canonical ``{key, title}`` for the gateway / account route serving ``model``."""
    h_id = str(harness or "").strip().lower() or "unknown"
    h_label = str(harness_title or "").strip() or h_id.upper()
    raw = str(model or "").strip()
    if "/" in raw:
        slug = raw.split("/", 1)[0].strip().lower()
        if slug:
            for gw in gateways.all_gateways():
                if gw.name.lower() == slug or gw.prefix.rstrip("/").lower() == slug:
                    return {"key": gw.name, "title": gw.display}
            if slug == "auto":
                return {"key": "auto", "title": "Auto 路由"}
            if slug in ("codex", "claude", "gemini", "openai", "anthropic"):
                return {"key": slug, "title": f"{_slug_title(slug)} 路由"}
            return {"key": slug, "title": _slug_title(slug)}
    if h_id == "maso":
        # MASO Cowork direct sessions and maso-cowork/<model> gateway calls share one MASO Cowork provider pool.
        return {"key": "maso-cowork", "title": "MASO Cowork"}
    if h_id == "dsh":
        gw = gateways.dsh_gateway()
        if gw is not None:
            return {"key": gw.name, "title": gw.display}
    prov = providers.provider_of(h_id, raw)
    if prov is not None:
        return {"key": f"{h_id}:{prov.key}", "title": providers.menu_name(prov, h_label)}
    return {"key": h_id, "title": h_label}


def _rate(inp: float, out: float, cache_read: float | None = None, cache_write: float | None = None) -> dict:
    return {
        "input": round(float(inp), 4),
        "output": round(float(out), 4),
        "cache_read": round(float(inp * 0.1 if cache_read is None else cache_read), 4),
        "cache_write": round(float(inp if cache_write is None else cache_write), 4),
    }


def builtin_rate(model_key: str) -> dict | None:
    """Reference USD / 1M-token rate for known public model families; ``None`` when unknown."""
    key = str(model_key or "").strip().lower()
    if not key or ":" in key or "dev-test" in key or "mock" in key or "dummy" in key:
        return None

    # Anthropic Claude family
    if "opus" in key:
        if any(tag in key for tag in ("opus-4.0", "opus-4.1")) or key in ("claude-opus-4", "opus-4"):
            return _rate(15.0, 75.0, 1.50, 18.75)
        return _rate(5.0, 25.0, 0.50, 6.25)
    if "sonnet" in key or "fable" in key:
        return _rate(3.0, 15.0, 0.30, 3.75)
    if "haiku" in key:
        return _rate(1.0, 5.0, 0.10, 1.25)

    # OpenAI GPT & reasoning family
    if key.startswith("o1-pro") or "-o1-pro" in key:
        return _rate(150.0, 600.0, 75.0, 150.0)
    if (key.startswith("o1") or "-o1" in key) and "mini" not in key:
        return _rate(15.0, 60.0, 7.50, 15.0)
    if key.startswith("o3-pro") or "-o3-pro" in key:
        return _rate(20.0, 80.0, 5.0, 20.0)
    if any(tag in key for tag in ("o3-mini", "o4-mini")):
        return _rate(1.10, 4.40, 0.275, 1.10)
    if key.startswith("o3") or "-o3" in key:
        return _rate(2.0, 8.0, 0.50, 2.0)
    if "gpt" in key or "codex" in key:
        if "nano" in key:
            return _rate(0.10, 0.40, 0.01, 0.10)
        if "mini" in key:
            return _rate(0.40, 1.60, 0.04, 0.40)
        # OpenAI GPT-6.3 Astra standard API pricing (<=272k context):
        # input $8.00 / cached input $0.40 / output $40.00 per 1M tokens.
        if "gpt-6.3-astra" in key:
            return _rate(8.0, 40.0, 0.40, 8.0)
        if "gpt-4.1" in key:
            return _rate(2.0, 8.0, 0.50, 2.0)
        if "gpt-4o" in key:
            return _rate(2.50, 10.0, 1.25, 2.50)
        return _rate(2.50, 10.0, 0.25, 2.50)

    # Google Gemini family
    if "gemini" in key:
        if "lite" in key:
            return _rate(0.10, 0.40, 0.01, 0.10)
        if "flash" in key or "neon" in key:
            return _rate(0.50, 3.0, 0.05, 0.50)
        return _rate(2.0, 12.0, 0.20, 2.0)

    # DeepSeek family
    if "deepseek" in key:
        if "flash" in key:
            return _rate(0.14, 0.56, 0.014, 0.14)
        return _rate(0.28, 1.10, 0.028, 0.28)

    # Other common open/cloud families
    if any(tag in key for tag in ("qwen", "qwq", "kimi", "moonshot", "glm", "chatglm")):
        return _rate(0.60, 2.40, 0.12, 0.60)

    return None


def _parse_rate_entry(entry) -> dict | None:
    if not isinstance(entry, dict):
        return None
    inp = _finite_nonneg(entry.get("input"))
    out = _finite_nonneg(entry.get("output"))
    if inp is None or out is None:
        return None
    c_read = _finite_nonneg(entry.get("cache_read"))
    c_write = _finite_nonneg(entry.get("cache_write"))
    return _rate(inp, out, c_read, c_write)


def load_custom_rates(state_dir=None) -> dict[str, dict]:
    """Load owner-configured custom model rates (USD / 1M tokens) from ``state_dir`` (or ``data_home()`` fallback)."""
    candidates = [pricing_path(state_dir)] if state_dir is not None else []
    default_file = data_home() / PRICING_FILE
    if not candidates or candidates[0] != default_file:
        candidates.append(default_file)
    for path in candidates:
        if not path.is_file():
            continue
        raw = read_object(path)
        models = raw.get("models") if isinstance(raw.get("models"), dict) else {}
        parsed = {}
        for k, v in models.items():
            clean_k = str(k or "").strip().lower()
            rate = _parse_rate_entry(v)
            if clean_k and MODEL_KEY_RE.fullmatch(clean_k) and rate is not None:
                parsed[clean_k] = rate
        return parsed
    return {}


def stamp(state_dir=None) -> int:
    """File modification stamp of ``model-pricing.json`` so web sync detects pricing edits immediately."""
    total = 0
    for path in ({pricing_path(state_dir), data_home() / PRICING_FILE} if state_dir is not None else {data_home() / PRICING_FILE}):
        try:
            total ^= path.stat().st_mtime_ns
        except OSError:
            pass
    return total


def update_custom_rate(state_dir, model_key: str, rate_fields: dict | None) -> str:
    """Save or clear a custom USD/1M-token rate for ``model_key`` under ``state_dir/model-pricing.json``."""
    key = str(model_key or "").strip().lower()
    if not MODEL_KEY_RE.fullmatch(key):
        raise ValueError("模型标识格式不正确")
    path = pricing_path(state_dir)
    with resource_lock("model-pricing", str(path)):
        current = load_custom_rates(state_dir)
        if rate_fields is None:
            if key not in current:
                return "已使用默认单价"
            current.pop(key, None)
            write_json(path, {"models": current, "updated_at": time.time()}, ensure_ascii=False)
            return f"已恢复 {key} 默认单价"
        parsed = _parse_rate_entry(rate_fields)
        if parsed is None:
            raise ValueError("单价须为 0 到 10000 之间的数字（美元 / 百万 token）")
        current[key] = parsed
        write_json(path, {"models": current, "updated_at": time.time()}, ensure_ascii=False)
        return f"已保存 {key} 单价（输入 ${parsed['input']:g} / 输出 ${parsed['output']:g} 每百万 token）"


def resolve_rate(model_key: str, custom_rates: dict[str, dict] | None = None) -> tuple[dict | None, str]:
    """Return ``(rate_dict, source)`` where ``source`` is ``'custom'``, ``'builtin'``, or ``'unpriced'``."""
    key = str(model_key or "").strip().lower()
    if custom_rates and key in custom_rates:
        return custom_rates[key], "custom"
    builtin = builtin_rate(key)
    if builtin is not None:
        return builtin, "builtin"
    return None, "unpriced"


def compute_tokens_cost(counts: dict, rate: dict) -> float:
    """Compute USD cost from token ``counts`` (where ``input_tokens`` already includes cache read & write)."""
    total_in = max(0, int(counts.get("input_tokens") or 0))
    c_read = min(max(0, int(counts.get("cache_read_tokens") or 0)), total_in)
    c_write = min(max(0, int(counts.get("cache_write_tokens") or 0)), max(0, total_in - c_read))
    uncached_in = max(0, total_in - c_read - c_write)
    out = max(0, int(counts.get("output_tokens") or 0))
    return (
        uncached_in * float(rate["input"])
        + c_read * float(rate["cache_read"])
        + c_write * float(rate["cache_write"])
        + out * float(rate["output"])
    ) / 1_000_000.0


def job_cost_usd(record: dict, counts: dict | None, model_key: str, custom_rates: dict[str, dict] | None = None) -> tuple[float | None, str]:
    """Return ``(cost_usd, source)`` for one job: custom override -> positive recorded ``cost_usd`` -> builtin rate -> None."""
    if counts is None:
        return None, "untracked"
    key = str(model_key or "").strip().lower()
    if custom_rates and key in custom_rates:
        return compute_tokens_cost(counts, custom_rates[key]), "custom"
    recorded = record.get("cost_usd")
    total_tok = max(0, int(counts.get("input_tokens") or 0)) + max(0, int(counts.get("output_tokens") or 0))
    if type(recorded) in (int, float) and math.isfinite(recorded) and (recorded > 0 or (recorded == 0 and total_tok == 0)):
        return float(recorded), "recorded"
    rate, source = resolve_rate(key, custom_rates)
    if rate is not None:
        return compute_tokens_cost(counts, rate), source
    return None, "unpriced"


def job_model_slices(
    record: dict,
    full_counts: dict | None,
    harness: str,
    harness_title: str = "",
    custom_rates: dict[str, dict] | None = None,
) -> tuple[list[tuple[dict, dict | None, float | None, bool]], float | None]:
    """Split a job's token counts and USD cost by actual model when subtasks ran on distinct models.

    Returns ``(slices, total_cost_usd)`` where each slice is ``(model_info, slice_counts, slice_cost, is_primary)``.
    When ``full_counts`` is ``None`` or no subtask reported a distinct model, returns a single primary slice.
    """
    primary_info = model_identity(
        harness,
        str(record.get("model") or ""),
        str(record.get("resolved_model") or ""),
        harness_title,
    )
    if full_counts is None:
        return [(primary_info, None, None, True)], None

    sub_report = record.get("subtask_usage") if isinstance(record.get("subtask_usage"), dict) else {}
    sub_models = sub_report.get("models") if sub_report.get("count") and isinstance(sub_report.get("models"), dict) else {}

    extra_by_key: dict[str, tuple[dict, dict]] = {}
    for raw_m, raw_counts in sub_models.items():
        if not isinstance(raw_counts, dict):
            continue
        sub_info = model_identity(harness, "", str(raw_m or ""), harness_title)
        if sub_info["key"] == primary_info["key"] or sub_info["key"].endswith(":default"):
            continue
        c_dict = {f: max(0, v) if type(v := raw_counts.get(f)) is int else 0 for f in FULL_TOKEN_FIELDS}
        if c_dict["input_tokens"] + c_dict["output_tokens"] <= 0:
            continue
        prev = extra_by_key.get(sub_info["key"])
        if prev is None:
            extra_by_key[sub_info["key"]] = (sub_info, c_dict)
        else:
            for f in FULL_TOKEN_FIELDS:
                prev[1][f] += c_dict[f]

    if not extra_by_key:
        cost, _ = job_cost_usd(record, full_counts, primary_info["key"], custom_rates)
        return [(primary_info, full_counts, cost, True)], cost

    rem = dict(full_counts)
    valid_extras: list[tuple[dict, dict]] = []
    for sub_info, c_dict in extra_by_key.values():
        clamped = {f: min(rem[f], c_dict[f]) for f in FULL_TOKEN_FIELDS}
        if clamped["input_tokens"] + clamped["output_tokens"] <= 0:
            continue
        for f in FULL_TOKEN_FIELDS:
            rem[f] -= clamped[f]
        valid_extras.append((sub_info, clamped))

    if not valid_extras:
        cost, _ = job_cost_usd(record, full_counts, primary_info["key"], custom_rates)
        return [(primary_info, full_counts, cost, True)], cost

    p_cost, _ = job_cost_usd({}, rem, primary_info["key"], custom_rates)
    slices: list[tuple[dict, dict | None, float | None, bool]] = [(primary_info, rem, p_cost, True)]
    known_costs: list[float] = [p_cost] if p_cost is not None else []
    for sub_info, clamped in valid_extras:
        s_cost, _ = job_cost_usd({}, clamped, sub_info["key"], custom_rates)
        slices.append((sub_info, clamped, s_cost, False))
        if s_cost is not None:
            known_costs.append(s_cost)
    total_cost = sum(known_costs) if known_costs else None
    return slices, total_cost
