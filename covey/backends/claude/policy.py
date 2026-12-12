"""Explicit upstream safety signals only; never classify prose or model-name differences.

Read live Claude stream-json messages, including child agents. The first signal is
latched by the run, before another tool permission or completion can be processed.
"""
from __future__ import annotations

import datetime as _dt
import re
import json
import posixpath
from pathlib import Path

from covey.backends.claude.transcript import json_row
from covey.core.text import cut, redact
from covey.core.usage import non_negative_int

# How many of a subagent's last tool calls a refusal's words name (call_words), and how long each may be.
CALLS_SHOWN = 3
CALL_CHARS = 80
# Bounded tail-read limits for detecting implicit content-safety drops in the current turn's session JSONL.
TAIL_MAX_BYTES = 128 * 1024
TAIL_MAX_LINES = 64
IMPLICIT_SAFETY_RE = re.compile(
    r"\b(PROHIBITED_CONTENT|SAFETY|BLOCKLIST|RECITATION|SPII|CONTENT_FILTER|POLICY_REFUSAL|SAFETY_BLOCK)\b|"
    r"(blocked by (?:safety|content) (?:filter|policy))",
    re.I,
)


def http_refusal(row, payload):
    """Only an API error envelope, never normal assistant/tool text quoting an error."""
    error = payload.get('error') if payload.get('type') == 'error' else None
    if row.get('isApiErrorMessage') is True:
        blocks = payload.get('content')
        text = ''.join(b.get('text', '') for b in blocks if isinstance(b, dict) and b.get('type') == 'text') if isinstance(blocks, list) else ''
        match = re.fullmatch(r'API Error: 400\s+(\{.*\})', text.strip(), re.S)
        if match:
            try:
                obj = json.loads(match[1])
                error = obj.get('error') if obj.get('type') == 'error' else None
            except (ValueError, AttributeError):
                pass
    if not isinstance(error, dict):
        return None
    details = error.get('stop_details')
    if isinstance(details, dict) and details.get('type') == 'refusal':
        return details
    if error.get('code') in {'content_filter', 'policy_refusal', 'cyber_policy', 'frontier_llm_policy'}:
        return {'type': 'refusal', 'category': error.get('category') or error['code'].removesuffix('_policy')}
    return None


def identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", value) else ""


def model(value):
    return value if isinstance(value, str) and re.fullmatch(r"claude-[a-z0-9-]{1,80}", value) else ""


def policy_signal(row):
    """Allow-listed metadata from an official refusal/fallback envelope; no recursive text scan."""
    if row.get("isReplay") or row.get("is_replay"):
        return None
    kind = row.get("type")
    payload = row.get("event") if kind == "stream_event" else row.get("message") if kind == "assistant" else row
    if kind not in {"stream_event", "assistant", "result"} or not isinstance(payload, dict):
        return None
    delta = payload.get("delta") if kind == "stream_event" and payload.get("type") == "message_delta" else payload
    if not isinstance(delta, dict):
        return None
    details = delta.get("stop_details")
    details = details if isinstance(details, dict) else {}
    api_refusal = http_refusal(row, payload)
    if api_refusal:
        details = api_refusal
    refused = delta.get("stop_reason") == "refusal" or details.get("type") == "refusal"
    blocks = (payload.get("content") or []) if kind == "assistant" else []
    if kind == "stream_event" and payload.get("type") == "content_block_start":
        blocks = [payload.get("content_block")]
    fallback = next((b for b in blocks if isinstance(b, dict) and b.get("type") == "fallback"), None) if isinstance(blocks, list) else None
    usage = payload.get("usage")
    iterations = usage.get("iterations") if isinstance(usage, dict) else None
    inherited = (isinstance(iterations, list) and any(isinstance(i, dict) and i.get("type") == "fallback_message" for i in iterations))
    if fallback is None and not refused and not inherited:
        return None
    trigger = fallback.get("trigger") if fallback else details
    trigger = trigger if isinstance(trigger, dict) else {}
    category = trigger.get("category")
    category = category if isinstance(category, str) and category in {"cyber", "frontier_llm", "bio", "reasoning_extraction", "general_harms"} else "unspecified"
    source = fallback.get("from") if fallback else None
    target = fallback.get("to") if fallback else None
    return {
        "kind": "fallback" if fallback is not None or inherited else "refusal",
        "category": category,
        "source_model": model(source.get("model")) if isinstance(source, dict) else "",
        "target_model": model(target.get("model")) if isinstance(target, dict) else "",
        "scope": "subagent" if row.get("parent_tool_use_id") is not None else "main",
        "child_id": identifier(row.get("parent_tool_use_id")),
        "response_id": identifier(payload.get("id")),
        "evidence": "fallback_block" if fallback is not None else "fallback_iteration" if inherited else "http_refusal" if api_refusal else "refusal_stop",
    }


def call_words(name, inputs):
    """One tool call of Claude Code in words, for what a refused agent was doing (core/model_policy.py
    policy_where): 读 chunk01.txt 第 1201–1600 行, 跑 pytest -q. Secrets hidden, one line, bounded."""
    inputs = inputs if isinstance(inputs, dict) else {}
    path = str(inputs.get("file_path") or inputs.get("notebook_path") or inputs.get("path") or "")
    base = posixpath.basename(path.rstrip("/")) or path
    if name == "Read" and base:
        offset, limit = non_negative_int(inputs.get("offset")), non_negative_int(inputs.get("limit"))
        lines = (f" 第 {offset}–{offset + limit - 1} 行" if offset is not None and limit else
                 f" 第 {offset} 行起" if offset is not None else f" 前 {limit} 行" if limit else "")
        words = f"读 {base}{lines}"
    elif name in {"Edit", "MultiEdit", "Write", "NotebookEdit"} and base:
        words = ("写 " if name == "Write" else "改 ") + base
    elif name == "Bash" and inputs.get("command"):
        words = "跑 " + str(inputs.get("description") or inputs["command"])
    elif name == "Grep" and inputs.get("pattern"):
        words = f"搜“{inputs['pattern']}”" + (f"（{base}）" if base else "")
    elif name == "Glob" and inputs.get("pattern"):
        words = f"找文件 {inputs['pattern']}"
    elif name == "WebFetch" and inputs.get("url"):
        words = "读网页 " + str(inputs["url"]).split("?", 1)[0].split("#", 1)[0]
    elif name == "WebSearch" and inputs.get("query"):
        words = f"搜网页“{inputs['query']}”"
    elif name in {"Agent", "Task"}:
        words = f"派子代理「{inputs.get('description') or '子任务'}」"
    else:
        words = "调用 " + (str(name) or "工具")
    return cut(redact(words), CALL_CHARS)


def _row_timestamp(row: dict) -> float | None:
    raw = row.get("timestamp")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        return val / 1000 if val > 1e12 else val
    if isinstance(raw, str) and raw.strip():
        try:
            dt = _dt.datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt.timestamp() if dt.tzinfo else None
    return None


def _is_prompt_user_row(row: dict) -> bool:
    """Whether a JSONL row is a root user prompt (not a tool_result envelope) marking a turn boundary."""
    if row.get("type") != "user" or row.get("isMeta") is True or row.get("parent_tool_use_id") is not None:
        return False
    msg = row.get("message")
    if not isinstance(msg, dict):
        return True
    content = msg.get("content")
    if isinstance(content, list) and content and all(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return False
    return True


def _extract_error_fields(row: dict) -> list[str]:
    """Structured error/finish fields only (never ordinary assistant prose or tool results)."""
    texts = []
    kind = row.get("type")
    payload = row.get("event") if kind == "stream_event" else row.get("message") if kind == "assistant" else row
    if not isinstance(payload, dict):
        payload = {}
    delta = payload.get("delta") if kind == "stream_event" and payload.get("type") == "message_delta" else payload
    if not isinstance(delta, dict):
        delta = {}
    for container in (row, payload, delta):
        for field in ("finishReason", "finish_reason", "stop_reason", "blockReason", "block_reason", "terminal_reason"):
            val = container.get(field)
            if isinstance(val, str) and val:
                texts.append(val)
        fb = container.get("promptFeedback")
        if isinstance(fb, dict) and isinstance(fb.get("blockReason"), str):
            texts.append(fb["blockReason"])
        cands = container.get("candidates")
        if isinstance(cands, list):
            for c in cands[:4]:
                if isinstance(c, dict) and isinstance(c.get("finishReason"), str):
                    texts.append(c["finishReason"])
    is_err = (
        row.get("isApiErrorMessage") is True
        or kind == "error"
        or (kind == "result" and row.get("is_error") is True)
        or payload.get("type") == "error"
        or isinstance(row.get("error"), (str, dict))
        or isinstance(payload.get("error"), (str, dict))
    )
    if is_err:
        for container in (row, payload):
            err = container.get("error")
            if isinstance(err, str) and err:
                texts.append(err)
            elif isinstance(err, dict):
                texts.append(json.dumps(err, ensure_ascii=False))
        if isinstance(row.get("errors"), list):
            texts.extend(str(item) for item in row["errors"][:4] if item)
        if row.get("isApiErrorMessage") is True:
            blocks = payload.get("content")
            if isinstance(blocks, str) and blocks:
                texts.append(blocks)
            elif isinstance(blocks, list):
                texts.extend(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        if kind == "result" and row.get("is_error") is True and isinstance(row.get("result"), str):
            texts.append(row["result"])
    return texts


def implicit_safety_signal(row: dict) -> tuple[dict | None, str]:
    """Detect explicit or implicit upstream safety-filter metadata on an error/finish row (never normal prose)."""
    if not isinstance(row, dict) or row.get("isReplay"):
        return None, ""
    if row.get("is_replay"):
        return None, ""
    official = policy_signal(row)
    if official is not None:
        cat = str(official.get("category") or "")
        token = cat if cat else str(official.get("evidence") or "refusal")
        return official, token
    for field_text in _extract_error_fields(row):
        match = IMPLICIT_SAFETY_RE.search(field_text)
        if not match:
            continue
        token = (match.group(1) or match.group(2) or "SAFETY").strip().upper()
        kind = row.get("type")
        payload = row.get("event") if kind == "stream_event" else row.get("message") if kind == "assistant" else row
        resp_id = identifier(payload.get("id")) if isinstance(payload, dict) else ""
        signal = {
            "kind": "refusal",
            "category": "unspecified",
            "source_model": "",
            "target_model": "",
            "scope": "subagent" if row.get("parent_tool_use_id") is not None else "main",
            "child_id": identifier(row.get("parent_tool_use_id")),
            "response_id": resp_id,
            "evidence": "http_refusal",
        }
        return signal, token
    return None, ""


def tail_safety_signal(
    jsonl_path: Path | str | None,
    *,
    min_offset: int = 0,
    turn_inputs=(),
    started_at: float = 0.0,
    max_bytes: int = TAIL_MAX_BYTES,
    max_lines: int = TAIL_MAX_LINES,
) -> tuple[dict | None, str]:
    """Bounded tail read (<=128 KB and <=64 lines, strictly within the current turn) for implicit safety drops."""
    if not jsonl_path:
        return None, ""
    target = Path(jsonl_path)
    try:
        size = target.stat().st_size
    except OSError:
        return None, ""
    if size <= 0:
        return None, ""
    floor = max(0, int(min_offset or 0))
    if floor > size:
        floor = 0  # Session file compacted or rewritten during the turn; logical anchors below still bound the turn.
    start = max(floor, size - max(1, int(max_bytes)))
    if start >= size:
        return None, ""
    try:
        with target.open("rb") as handle:
            if start > 0:
                handle.seek(start - 1)
                buf = handle.read(size - start + 1)
                at_line_start = buf[:1] == b"\n"
                chunk = buf[1:]
            else:
                at_line_start = True
                chunk = handle.read(size)
    except OSError:
        return None, ""
    raw_lines = chunk.splitlines()
    if not at_line_start and raw_lines:
        raw_lines = raw_lines[1:]  # Drop possibly split leading line when seeking mid-line.
    raw_lines = [line for line in raw_lines if line.strip()][-max(1, int(max_lines)):]
    rows = [parsed for line in raw_lines if (parsed := json_row(line)) is not None]
    if not rows:
        return None, ""
    input_ids = {str(item) for item in (turn_inputs or ()) if item}
    # Bound strictly to the current turn: never cross into an earlier user turn.
    scoped = rows
    if input_ids:
        anchor = next((idx for idx, row in enumerate(rows) if str(row.get("uuid") or "") in input_ids), None)
        if anchor is not None:
            scoped = rows[anchor + 1:]
        else:
            kept = []
            for row in reversed(rows):
                if _is_prompt_user_row(row):
                    break
                ts = _row_timestamp(row)
                if started_at > 0 and ts is not None and ts < started_at - 1.0:
                    break
                kept.append(row)
            scoped = list(reversed(kept))
    else:
        kept = []
        for row in reversed(rows):
            if _is_prompt_user_row(row):
                break
            ts = _row_timestamp(row)
            if started_at > 0 and ts is not None and ts < started_at - 1.0:
                break
            kept.append(row)
        scoped = list(reversed(kept))
    for row in reversed(scoped):
        signal, token = implicit_safety_signal(row)
        if signal is not None:
            return signal, token
    return None, ""
