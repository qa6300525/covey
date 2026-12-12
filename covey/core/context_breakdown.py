"""Estimate how a session's active context window breaks down across tool output, chat, system/tools, rules and thinking.

Reads native session transcripts after the latest compaction boundary (capped at ``MAX_READ_BYTES`` from the tail) and
normalizes character/UTF-8 token estimates onto the API's measured ``context_tokens``. Pure stdlib so core and worker
layers share one bounded implementation.
"""
from __future__ import annotations

import json
from pathlib import Path

MAX_READ_BYTES = 12 << 20  # Read at most 12 MiB from the tail of a transcript file.
IMAGE_TOKENS = 1000  # Rough token placeholder for an attached image block without blowing up base64 payloads.
KEYS = ("tools", "chat", "system", "rules", "thinking")
RESIDUAL_TRIGGER = 0.9  # When system/tools are not in the transcript and known buckets cover under 90%, attribute the gap.


def estimate_tokens(text: str) -> int:
    """Fast O(1) token estimate for mixed ASCII/CJK text without external tokenizers."""
    if not text:
        return 0
    chars = len(text)
    utf8 = len(text.encode("utf-8", errors="ignore"))
    # UTF-8 CJK characters use 3 bytes (delta +2 per char); ASCII uses 1 byte (delta 0).
    non_ascii = min(chars, max(0, (utf8 - chars) // 2))
    ascii_chars = chars - non_ascii
    return max(1, int(ascii_chars / 4.0 + non_ascii * 0.65))


def estimate_value(value) -> int:
    """Estimate tokens of a JSON-like content structure, treating embedded base64 images as fixed placeholders."""
    if not value:
        return 0
    if isinstance(value, str):
        if value.startswith("data:image/") and len(value) > 256:
            return IMAGE_TOKENS
        return estimate_tokens(value)
    if isinstance(value, list):
        return sum(estimate_value(item) for item in value)
    if isinstance(value, dict):
        kind = value.get("type")
        if kind in ("image", "input_image", "image_url"):
            return IMAGE_TOKENS
        if kind == "text" and isinstance(value.get("text"), str):
            return estimate_tokens(value["text"])
        if kind == "thinking" and isinstance(value.get("thinking"), str):
            return estimate_tokens(value["thinking"])
        if kind == "tool_result":
            return estimate_value(value.get("content")) + 16
        if kind in ("tool_use", "server_tool_use", "mcp_tool_use"):
            return estimate_tokens(str(value.get("name") or "")) + estimate_value(value.get("input")) + 16
        # Avoid double-counting raw base64 blobs nested inside arbitrary dicts.
        compact = {k: ("<image>" if k == "data" and isinstance(v, str) and len(v) > 2048 else v) for k, v in value.items()}
        return estimate_tokens(json.dumps(compact, ensure_ascii=False, separators=(",", ":")))
    return estimate_tokens(str(value))


def estimate_rules_tokens(rules_text: str = "", workdir: str | Path | None = None) -> int:
    """Estimate tokens contributed by Covey rules/memory text plus the local home/repo AGENTS.md when readable."""
    total = estimate_tokens(rules_text) if rules_text else 0
    if workdir:
        agents_path = Path(workdir) / "AGENTS.md"
        try:
            if agents_path.is_file() and agents_path.stat().st_size <= 256 * 1024:
                total += estimate_tokens(agents_path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            pass
    return total


def _iter_tail_lines(path: Path, max_bytes: int = MAX_READ_BYTES) -> list[str]:
    """Read UTF-8 lines from the tail of ``path`` up to ``max_bytes``, skipping a partial leading line when truncated."""
    with open(path, "rb") as handle:
        size = handle.seek(0, 2)
        start = max(0, size - max_bytes)
        handle.seek(start)
        raw = handle.read(max_bytes)
    if start > 0:
        newline = raw.find(b"\n")
        if newline < 0:
            return []
        raw = raw[newline + 1:]
    return raw.decode("utf-8", errors="ignore").splitlines()


def _parse_json_lines(lines) -> list[dict]:
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def parse_claude(lines) -> tuple[dict[str, int], bool]:
    """Parse Claude Code transcript lines after the latest compact_boundary; returns (buckets, has_system)."""
    buckets = {"tools": 0, "chat": 0, "system": 0, "thinking": 0}
    has_system = False
    for row in _parse_json_lines(lines):
        if row.get("isSidechain"):
            continue
        kind = row.get("type")
        if kind == "system" and row.get("subtype") == "compact_boundary":
            buckets["tools"] = buckets["chat"] = buckets["thinking"] = 0
            continue
        if kind == "api-request-shape":
            shape = row.get("shape")
            if isinstance(shape, dict):
                sys_est = estimate_value(shape.get("system")) + estimate_value(shape.get("tools"))
                if sys_est > 0:
                    buckets["system"] = sys_est
                    has_system = True
            continue
        if kind == "user":
            content = (row.get("message") or {}).get("content") if isinstance(row.get("message"), dict) else None
            if isinstance(content, str):
                buckets["chat"] += estimate_tokens(content)
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        buckets["tools"] += estimate_value(block)
                    else:
                        buckets["chat"] += estimate_value(block)
        elif kind == "assistant":
            content = (row.get("message") or {}).get("content") if isinstance(row.get("message"), dict) else None
            if isinstance(content, str):
                buckets["chat"] += estimate_tokens(content)
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        buckets["chat"] += estimate_value(block)
                        continue
                    btype = block.get("type")
                    if btype in ("tool_use", "server_tool_use", "mcp_tool_use", "web_search_tool_result"):
                        buckets["tools"] += estimate_value(block)
                    elif btype in ("thinking", "redacted_thinking"):
                        buckets["thinking"] += estimate_value(block)
                    else:
                        buckets["chat"] += estimate_value(block)
    return buckets, has_system


def parse_codex(lines) -> tuple[dict[str, int], bool]:
    """Parse Codex rollout JSONL lines after any compaction marker; returns (buckets, has_system)."""
    buckets = {"tools": 0, "chat": 0, "system": 0, "thinking": 0}
    has_system = False
    tool_fields = {
        "custom_tool_call": "input",
        "function_call": "arguments",
        "custom_tool_call_output": "output",
        "function_call_output": "output",
        "local_shell_call_output": "output",
        "local_shell_call": "action",
        "web_search_call": "action",
    }
    for row in _parse_json_lines(lines):
        kind = row.get("type")
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        ptype = payload.get("type")
        if kind == "compacted" or (kind == "event_msg" and ptype == "context_compacted") or (
                kind == "response_item" and ptype == "compaction"):
            buckets["tools"] = buckets["chat"] = buckets["thinking"] = 0
            continue
        if kind == "session_meta":
            base = payload.get("base_instructions")
            if base:
                buckets["system"] += estimate_value(base)
                has_system = True
            continue
        if kind != "response_item":
            continue
        if ptype == "additional_tools":
            buckets["system"] += estimate_value(payload.get("tools"))
            has_system = True
        elif ptype == "message":
            role = payload.get("role")
            est = estimate_value(payload.get("content"))
            if role in ("developer", "system"):
                buckets["system"] += est
                has_system = True
            else:
                buckets["chat"] += est
        elif ptype in tool_fields:
            field = tool_fields[ptype]
            buckets["tools"] += estimate_value(payload[field] if field in payload else payload)
        elif ptype == "reasoning":
            summary = payload.get("summary")
            if summary:
                buckets["thinking"] += estimate_value(summary)
            elif isinstance(payload.get("encrypted_content"), str):
                # Encrypted reasoning payloads are base64 blobs; scale conservatively.
                buckets["thinking"] += max(1, len(payload["encrypted_content"]) * 3 // 16)
    return buckets, has_system


def parse_agy(lines) -> tuple[dict[str, int], bool]:
    """Parse Antigravity transcript JSONL lines after the latest CHECKPOINT; system/tools stay residual."""
    buckets = {"tools": 0, "chat": 0, "system": 0, "thinking": 0}
    for row in _parse_json_lines(lines):
        kind = row.get("type")
        if kind == "CHECKPOINT":
            buckets["tools"] = buckets["chat"] = buckets["thinking"] = 0
            if row.get("content"):
                buckets["chat"] += estimate_value(row["content"])
            continue
        if kind == "USER_INPUT":
            buckets["chat"] += estimate_value(row.get("content"))
        elif kind == "PLANNER_RESPONSE":
            if row.get("content"):
                buckets["chat"] += estimate_value(row["content"])
            if row.get("tool_calls"):
                buckets["tools"] += estimate_value(row["tool_calls"])
            if row.get("thinking"):
                buckets["thinking"] += estimate_value(row["thinking"])
        elif kind == "GENERIC":
            if row.get("content"):
                buckets["tools"] += estimate_value(row["content"])
            media = row.get("media")
            if isinstance(media, list) and media:
                buckets["tools"] += len(media) * IMAGE_TOKENS
        elif kind == "SYSTEM_MESSAGE":
            buckets["system"] += estimate_value(row.get("content"))
    # Full Antigravity system prompt and MCP tool schemas live in the opaque conversation DB, not the JSONL log.
    return buckets, False


def _nonneg_int(value) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    return 0


def _allocate(weights: dict[str, int], target: int) -> dict[str, int]:
    """Distribute ``target`` integer units across positive ``weights`` so every kept key gets >= 1 and sum == target."""
    ordered = sorted(((k, v) for k, v in weights.items() if v > 0), key=lambda pair: (-pair[1], KEYS.index(pair[0])))
    if not ordered or target <= 0:
        return {}
    if target < len(ordered):
        ordered = ordered[:target]
    if target == len(ordered):
        return {k: 1 for k, _ in ordered}
    if sum(v for _, v in ordered) == target:
        return dict(ordered)
    # Lock buckets whose exact share is below 1 to 1, then distribute the rest via Hamilton largest-remainder rounding.
    alloc: dict[str, int] = {}
    rest = list(ordered)
    rem_target = target
    while rest:
        w_sum = sum(v for _, v in rest)
        tiny = [(k, v) for k, v in rest if rem_target * v < w_sum]
        if not tiny:
            break
        for k, _ in tiny:
            alloc[k] = 1
            rem_target -= 1
        rest = [(k, v) for k, v in rest if k not in alloc]
    if rest:
        w_sum = sum(v for _, v in rest)
        remainders = []
        used = 0
        for idx, (key, weight) in enumerate(rest):
            exact = rem_target * (weight / w_sum)
            floor = int(exact)
            alloc[key] = floor
            used += floor
            remainders.append((exact - floor, -idx, key))
        remainders.sort(reverse=True)
        for _, _, key in remainders[: rem_target - used]:
            alloc[key] += 1
    return alloc


def summarize(raw: dict[str, int], *, total_tokens: int, rules_tokens: int = 0, has_system: bool = False,
              rules_in_chat: bool = False) -> dict | None:
    """Normalize estimated buckets onto measured ``total_tokens`` and return a compact breakdown dict."""
    if type(total_tokens) is not int or total_tokens <= 0 or not isinstance(raw, dict):
        return None
    buckets = {key: _nonneg_int(raw.get(key)) for key in ("tools", "chat", "system", "thinking")}
    if sum(buckets.values()) <= 0:
        # Empty, corrupted or fully truncated transcript: refuse to fabricate a synthetic breakdown.
        return None
    rules = min(_nonneg_int(rules_tokens), total_tokens)
    if rules > 0:
        buckets["rules"] = rules
        if rules_in_chat:
            # Rules were appended into the user prompt channel rather than system prompt: deduct from chat.
            buckets["chat"] = max(0, buckets["chat"] - rules)
        elif has_system:
            # Deduct Covey rules already embedded inside the Harness's system prompt channel to avoid double counting.
            buckets["system"] = max(0, buckets["system"] - rules)
    else:
        buckets["rules"] = 0

    residual_system = False
    known = sum(buckets.values())
    if not has_system and known < total_tokens * RESIDUAL_TRIGGER:
        buckets["system"] += int(total_tokens - known)
        residual_system = True

    active = {k: v for k, v in buckets.items() if v > 0}
    if not active:
        return None

    # Drop tiny (<1%) thinking slices so the panel stays crisp without a negligible row.
    weight_sum = sum(active.values())
    if "thinking" in active and len(active) > 1 and (active["thinking"] / weight_sum) < 0.01:
        active.pop("thinking")
        weight_sum = sum(active.values())

    # Keep measured Covey rules anchored when other transcript buckets under-estimate total_tokens,
    # while scaling down proportionally if raw weights exceed total_tokens.
    fixed_rules = 0
    if active.get("rules", 0) > 0 and len(active) > 1 and weight_sum < total_tokens and total_tokens >= 2:
        fixed_rules = min(active.pop("rules"), max(1, total_tokens // 2))

    raw_alloc = _allocate(active, total_tokens - fixed_rules)
    if fixed_rules > 0:
        raw_alloc["rules"] = fixed_rules
    if not raw_alloc:
        return None

    pct_alloc = _allocate(raw_alloc, 100)
    final_order = sorted(raw_alloc.items(), key=lambda pair: (-pair[1], KEYS.index(pair[0])))
    items = []
    for key, tok in final_order:
        entry = {"key": key, "tokens": tok, "pct": pct_alloc[key]}
        if key == "system" and residual_system:
            entry["residual"] = True
        items.append(entry)

    return {"estimated": True, "total": total_tokens, "items": items}


PARSERS = {
    "claude": parse_claude,
    "codex": parse_codex,
    "agy": parse_agy,
}


def from_transcript(harness_id: str, path: Path, *, total_tokens: int, rules_tokens: int = 0,
                    rules_in_chat: bool = False) -> dict | None:
    """Read ``path`` for ``harness_id`` and return its normalized context breakdown, or None when missing/empty."""
    parser = PARSERS.get(harness_id)
    if parser is None or not path:
        return None
    try:
        lines = _iter_tail_lines(path)
    except FileNotFoundError:
        return None
    buckets, has_system = parser(lines)
    return summarize(buckets, total_tokens=total_tokens, rules_tokens=rules_tokens, has_system=has_system,
                     rules_in_chat=rules_in_chat)
