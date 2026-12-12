"""Streaming protocol bridges between Gemini v1beta / Anthropic Messages and OpenAI Responses, plus a passthrough relay.

Standard-library only (plus ``covey.backends.gateway.relay`` and ``covey.core.http_upstream``) so per-turn loopback
servers and standalone local tools run without extra dependencies. Shares ``BusyTransport`` for 429 retries, 200 SSE
opening capacity-error detection, 403 ``quota_hold`` short-circuiting, and optional standard Anthropic request
normalization. Real upstream credentials are loaded lazily via ``token_loader`` and never written to client configs or
logs.
"""
from __future__ import annotations

import base64
import binascii
import json
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any

from covey.backends.gateway.relay import (
    AUTH_HEADERS,
    DROPPED,
    HOP,
    BusyTransport,
    blocked_error,
    blocked_response,
    client_gone,
    clip_text,
    disable_anthropic_thinking,
    event_blocked,
    is_loopback,
    normalize_anthropic_messages,
    pass_stream,
    read_http_body,
    rewrite_model_in_body,
    spent_quota_response,
)
from covey.core.http_upstream import copy_headers, opener as build_opener, send

VALID_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
EFFORT_LABELS = {
    "none": "None",
    "minimal": "Minimal",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "XHigh",
    "max": "Max",
}
_INT_SCHEMA_KEYS = {"minItems", "maxItems", "minLength", "maxLength", "minProperties", "maxProperties"}
_STRIP_SCHEMA_KEYS = {"nullable", "propertyOrdering", "example", "behavior"}
_RESPONSE_DROP = frozenset({"connection", "keep-alive", "transfer-encoding", "content-length"})
_PASSTHROUGH_HOP = HOP | {"accept-encoding"}


def _first_present(mapping: dict[str, Any], *keys: str) -> Any:
    """Return the first non-None, non-empty value among ``keys`` in ``mapping``."""
    for key in keys:
        val = mapping.get(key)
        if val is not None and val != "":
            return val
    return None


def normalize_effort(raw: str | None, default: str = "high") -> str:
    val = str(raw or "").strip().lower()
    if val in ("ultra", "ultracode"):
        # Codex's ultra and Claude Code's ultracode are each Harness's own orchestration on xhigh, not a deeper
        # budget (core/defaults.py budget_of): the upstream model gets xhigh, never max.
        return "xhigh"
    return val if val in VALID_EFFORTS else (default if default in VALID_EFFORTS else "high")


def split_model_effort(model_id: str) -> tuple[str, str | None]:
    raw = str(model_id or "").strip()
    if not raw:
        return "", None
    if raw.endswith("-effort"):
        raw = raw[: -len("-effort")]
    base, sep, suffix = raw.rpartition("-")
    if sep and base and suffix.lower() in VALID_EFFORTS:
        return base, suffix.lower()
    return str(model_id or "").strip(), None


def encode_thought_signature(reasoning: dict[str, Any] | None = None, call_id: str | None = None) -> str:
    """Encode reasoning metadata as pure base64 (required by Gemini protobuf ``bytes`` field ``thoughtSignature``)."""
    env: dict[str, Any] = {"v": 1}
    if reasoning:
        env["reasoning"] = {
            "id": str(reasoning.get("id") or ""),
            "encrypted_content": str(reasoning.get("encrypted_content") or ""),
            "summary": reasoning.get("summary") or [],
        }
    if call_id:
        env["call_id"] = str(call_id)
    return base64.b64encode(json.dumps(env, separators=(",", ":")).encode("utf-8")).decode("ascii")


def decode_thought_signature(sig: Any) -> dict[str, Any] | None:
    if not isinstance(sig, str) or not sig:
        return None
    try:
        obj = json.loads(base64.b64decode(sig.encode("ascii"), validate=False).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return None
    return obj if isinstance(obj, dict) and obj.get("v") == 1 else None


def normalize_schema(schema: Any) -> Any:
    if isinstance(schema, list):
        return [normalize_schema(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in _STRIP_SCHEMA_KEYS:
            continue
        if k == "type":
            if isinstance(v, str):
                out[k] = v.lower()
            elif isinstance(v, list):
                out[k] = [x.lower() if isinstance(x, str) else x for x in v]
            else:
                out[k] = v
        elif k in _INT_SCHEMA_KEYS and isinstance(v, str):
            try:
                out[k] = int(v)
            except ValueError:
                pass
        elif k == "properties" and isinstance(v, dict):
            out[k] = {pk: normalize_schema(pv) for pk, pv in v.items()}
        elif k in ("items", "additionalProperties") and isinstance(v, dict):
            out[k] = normalize_schema(v)
        elif k in ("anyOf", "oneOf", "allOf") and isinstance(v, list):
            out[k] = [normalize_schema(x) for x in v]
        elif k in ("$defs", "definitions") and isinstance(v, dict):
            out[k] = {dk: normalize_schema(dv) for dk, dv in v.items()}
        else:
            out[k] = v
    if out.get("type") == "object" and "properties" not in out:
        out["properties"] = {}
    if out.get("type") == "array" and "items" not in out:
        out["items"] = {"type": "string"}
    return out


def parse_fc_args(args_str: Any) -> dict[str, Any]:
    if isinstance(args_str, dict):
        return args_str
    if not isinstance(args_str, str) or not args_str.strip():
        return {}
    try:
        parsed = json.loads(args_str)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except ValueError:
        return {"_raw": args_str}


class PrefixedStream:
    """File-like wrapper that replays ``held`` bytes before streaming lines from an upstream ``HTTPResponse``."""

    def __init__(self, held: bytes, response):
        self._buf = bytearray(held or b"")
        self._response = response

    def readline(self) -> bytes:
        if self._buf:
            idx = self._buf.find(b"\n")
            if idx != -1:
                line = bytes(self._buf[: idx + 1])
                del self._buf[: idx + 1]
                return line
            tail = bytes(self._buf)
            self._buf.clear()
            return tail + self._response.readline()
        return self._response.readline()

    def close(self) -> None:
        self._response.close()


# The events that end a Responses stream; one that stops before any of them was cut off.
FINAL_EVENTS = frozenset({"response.completed", "response.incomplete", "response.failed", "error"})


def upstream_events(resp):
    """``iter_sse_events`` of a stream a bridge is already answering from: an upstream that breaks off (its connection
    drops, or it ends before a FINAL_EVENTS one) ends in an ``error`` event of its own, so the client hears an error,
    not an answer that stops short and looks whole. Only reading the upstream is caught: the client hanging up is not."""
    import http.client  # Loaded with urllib.request by the request this reads the answer of.
    final = False
    try:
        for event in iter_sse_events(resp):
            final = final or event.get("type") in FINAL_EVENTS
            yield event
    except (OSError, http.client.HTTPException) as exc:
        if not final:
            yield {"type": "error", "error": {"code": "stream_dropped", "message": f"{DROPPED} ({type(exc).__name__})"}}
        return
    if not final:
        yield {"type": "error", "error": {"code": "stream_dropped", "message": DROPPED}}


def iter_sse_events(resp):
    """Yield parsed JSON event dicts from an OpenAI Responses SSE stream."""
    data_lines: list[str] = []
    while True:
        raw_line = resp.readline()
        if not raw_line:
            if data_lines:
                joined = "\n".join(data_lines).strip()
                if joined and joined != "[DONE]":
                    try:
                        obj = json.loads(joined)
                        if isinstance(obj, dict):
                            yield obj
                    except json.JSONDecodeError:
                        pass
            break
        line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
        if line == "":
            if data_lines:
                joined = "\n".join(data_lines).strip()
                data_lines.clear()
                if joined and joined != "[DONE]":
                    try:
                        obj = json.loads(joined)
                        if isinstance(obj, dict):
                            yield obj
                    except json.JSONDecodeError:
                        pass
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))


@dataclass(frozen=True)
class ModelSpec:
    """A model a bridge serves. ``efforts`` () is a model without reasoning (catalog.model_specs)."""

    id: str
    display_name: str
    efforts: tuple[str, ...] = VALID_EFFORTS
    default_effort: str = "high"
    max_tokens: int = 1048576
    max_output_tokens: int = 65536
    upstream_id: str = ""

    @property
    def target_id(self) -> str:
        return self.upstream_id or self.id


def _takes_reasoning(models: list[ModelSpec], target_model: str) -> bool:
    """Whether a request bound for ``target_model`` may carry a reasoning setting: not when the bridge's spec of it
    lists no levels; a model it has no spec of keeps getting one, as before."""
    spec = next((m for m in models if m.target_id == target_model), None)
    return spec is None or bool(spec.efforts)


class ResponsesUpstream:
    """HTTP/HTTPS client to an OpenAI Responses endpoint with optional ``BusyTransport`` 429 retry and 403 quota hold."""

    def __init__(
        self,
        base_url: str,
        *,
        token_loader=None,
        headers: dict[str, str] | None = None,
        timeout: float = 600.0,
        log=None,
        transport: BusyTransport | None = None,
        responses_path: str = "/responses",
    ):
        self.base_url = str(base_url or "").rstrip("/")
        self.token_loader = token_loader or (lambda: "")
        self.headers = dict(headers or {})
        self.timeout = float(timeout)
        self.log = log or (lambda _msg: None)
        self.transport = transport
        self.responses_path = responses_path if responses_path.startswith("/") else "/" + responses_path
        self.opener = build_opener(direct=is_loopback(self.base_url))

    def _endpoint_url(self) -> str:
        if self.base_url.endswith("/v1") and self.responses_path.startswith("/v1/"):
            return self.base_url + self.responses_path[3:]
        return self.base_url + self.responses_path

    def _build_headers(self) -> dict[str, str]:
        req_headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Accept-Encoding": "identity",
        }
        if self.headers:
            override = {k.lower() for k in self.headers}
            req_headers = {k: v for k, v in req_headers.items() if k.lower() not in override}
            req_headers.update(self.headers)
        token = str(self.token_loader() or "").strip()
        if token and not any(k.lower() == "authorization" for k in req_headers):
            req_headers["Authorization"] = f"Bearer {token}"
        return req_headers

    def _send_once(self, body: bytes, client_check=None):
        url = self._endpoint_url()
        req_headers = self._build_headers()
        if self.transport is not None:
            outcome = self.transport.open_upstream(
                "POST", url, body, req_headers,
                timeout=self.timeout, check_stream=True, opener=self.opener, client_check=client_check,
            )
            if outcome.kind == "quota_held":
                return None, 403, None, outcome.message.encode("utf-8"), True
            if outcome.kind == "blocked":
                return None, 400, None, outcome.message.encode("utf-8"), False
            if outcome.kind == "busy_gave_up":
                return None, 429, None, outcome.held, False
            if outcome.kind == "aborted":
                return None, 499, None, b"Client disconnected", False
            if outcome.kind == "error":
                raise OSError(outcome.message or "upstream connection error")
            resp = outcome.response
            if outcome.status >= 400:
                err_bytes = outcome.held + resp.read()
                resp.close()
                return None, outcome.status, None, err_bytes, False
            stream = PrefixedStream(outcome.held, resp) if outcome.held else resp
            return resp, outcome.status, stream, None, False

        status, resp = send(self.opener, "POST", url, body, req_headers, self.timeout)
        if status >= 400:
            err_bytes = resp.read()
            resp.close()
            return None, status, None, err_bytes, False
        return resp, status, resp, None, False

    def open_stream(self, payload: dict[str, Any], client_check=None):
        """Open a streaming Responses call, retrying once without encrypted reasoning if rejected with 400."""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        conn, status, stream, err_bytes, quota_held = self._send_once(body, client_check=client_check)
        if status == 400 and err_bytes is not None and b"invalid_encrypted_content" in err_bytes:
            raw_input = payload.get("input") or []
            stripped = [it for it in raw_input if not isinstance(it, dict) or it.get("type") != "reasoning"]
            if len(stripped) < len(raw_input):
                self.log("responses_bridge: stripping rejected encrypted reasoning and retrying once")
                retry_body = json.dumps({**payload, "input": stripped}, ensure_ascii=False).encode("utf-8")
                conn, status, stream, err_bytes, quota_held = self._send_once(retry_body, client_check=client_check)
        if quota_held:
            return None, 402, None, err_bytes
        return conn, status, stream, err_bytes


# -------------------------------------------------------------------------------- Gemini v1beta -> OpenAI Responses


def _map_gemini_thinking_effort(gen_cfg: dict[str, Any], default_effort: str) -> str:
    tc = gen_cfg.get("thinkingConfig")
    if not isinstance(tc, dict):
        return default_effort
    lvl = tc.get("thinkingLevel")
    if isinstance(lvl, str) and lvl:
        u = lvl.upper().removeprefix("THINKING_LEVEL_")
        mapping = {
            "NONE": "none",
            "MINIMAL": "minimal",
            "LOW": "low",
            "MEDIUM": "medium",
            "HIGH": "high",
            "XHIGH": "xhigh",
            "EXTRA": "xhigh",
            "EXTRA_HIGH": "xhigh",
            "MAX": "max",
        }
        if u in mapping:
            return mapping[u]
    budget = tc.get("thinkingBudget")
    if isinstance(budget, int):
        if budget == 0:
            return "none"
        if budget <= 2048:
            return "low"
        if budget <= 8192:
            return "medium"
        if budget <= 20000:
            return "high"
        return "xhigh"
    return default_effort


def gemini_to_responses_payload(
    req_body: dict[str, Any],
    requested_model: str,
    target_model: str | None = None,
    default_effort: str = "high",
    *,
    force_effort: bool = False,
    reasoning: bool = True,
) -> tuple[dict[str, Any], str]:
    """The Responses request for a Gemini one, and the effort it carries. ``reasoning`` False: the model takes no
    reasoning setting, so the request has none (nor asks for the encrypted trace) and the effort is ''."""
    base_model, suffix_effort = split_model_effort(requested_model)
    model_name = target_model or base_model or requested_model

    payload: dict[str, Any] = {
        "model": model_name,
        "stream": True,
        "store": False,
        "include": ["reasoning.encrypted_content"],
    }

    si = req_body.get("systemInstruction")
    if isinstance(si, dict):
        si_texts = [
            p["text"]
            for p in (si.get("parts") or [])
            if isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"]
        ]
        if si_texts:
            payload["instructions"] = "\n\n".join(si_texts)

    input_items: list[dict[str, Any]] = []
    pending_calls: list[tuple[str, str]] = []
    seen_reasoning_ids: set[str] = set()
    orphan_counter = 0

    for turn_idx, msg in enumerate(req_body.get("contents") or []):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role") or "user"
        parts = msg.get("parts") or []

        if role == "model":
            text_buf: list[dict[str, Any]] = []

            def flush_assistant() -> None:
                if text_buf:
                    input_items.append({"type": "message", "role": "assistant", "content": list(text_buf)})
                    text_buf.clear()

            for part_idx, part in enumerate(parts):
                if not isinstance(part, dict):
                    continue
                sig_data = decode_thought_signature(part.get("thoughtSignature"))
                if sig_data and isinstance(sig_data.get("reasoning"), dict):
                    rs = sig_data["reasoning"]
                    rs_id = rs.get("id") or f"rs_bridge_{turn_idx}_{part_idx}"
                    enc = rs.get("encrypted_content")
                    if enc and rs_id not in seen_reasoning_ids:
                        flush_assistant()
                        seen_reasoning_ids.add(rs_id)
                        input_items.append({
                            "type": "reasoning",
                            "id": rs_id,
                            "summary": rs.get("summary") or [],
                            "encrypted_content": enc,
                        })
                if part.get("thought"):
                    continue
                if isinstance(part.get("functionCall"), dict):
                    flush_assistant()
                    fc = part["functionCall"]
                    fc_name = str(fc.get("name") or "")
                    fc_args = fc.get("args") if fc.get("args") is not None else {}
                    call_id = fc.get("id")
                    if not call_id and sig_data:
                        call_id = sig_data.get("call_id")
                    if not call_id:
                        call_id = f"call_bridge_{turn_idx}_{part_idx}"
                    pending_calls.append((str(call_id), fc_name))
                    input_items.append({
                        "type": "function_call",
                        "call_id": str(call_id),
                        "name": fc_name,
                        "arguments": json.dumps(fc_args, ensure_ascii=False),
                    })
                elif isinstance(part.get("text"), str) and part["text"] != "":
                    text_buf.append({"type": "output_text", "text": part["text"]})
            flush_assistant()
        else:
            user_buf: list[dict[str, Any]] = []
            trailing_media: list[dict[str, Any]] = []

            def flush_user() -> None:
                if user_buf:
                    input_items.append({"type": "message", "role": "user", "content": list(user_buf)})
                    user_buf.clear()

            for part in parts:
                if not isinstance(part, dict):
                    continue
                if isinstance(part.get("functionResponse"), dict):
                    flush_user()
                    fr = part["functionResponse"]
                    fr_name = str(fr.get("name") or "")
                    fr_id = fr.get("id")
                    matched_id = None
                    if fr_id:
                        for i, (cid, _) in enumerate(pending_calls):
                            if cid == fr_id:
                                matched_id = pending_calls.pop(i)[0]
                                break
                        if matched_id is None:
                            matched_id = str(fr_id)
                    if matched_id is None and fr_name:
                        for i, (cid, cname) in enumerate(pending_calls):
                            if cname == fr_name:
                                matched_id = pending_calls.pop(i)[0]
                                break
                    if matched_id is None and pending_calls:
                        matched_id = pending_calls.pop(0)[0]
                    if matched_id is None:
                        orphan_counter += 1
                        matched_id = f"call_orphan_{turn_idx}_{orphan_counter}"

                    resp_obj = fr.get("response")
                    output_str = resp_obj if isinstance(resp_obj, str) else json.dumps(
                        resp_obj if resp_obj is not None else {}, ensure_ascii=False
                    )
                    input_items.append({
                        "type": "function_call_output",
                        "call_id": matched_id,
                        "output": output_str,
                    })
                    for sub in fr.get("parts") or []:
                        if isinstance(sub, dict) and isinstance(sub.get("inlineData"), dict):
                            inl = sub["inlineData"]
                            mime = inl.get("mimeType") or "application/octet-stream"
                            b64 = inl.get("data") or ""
                            if mime.startswith("image/") and b64:
                                trailing_media.append({"type": "input_image", "image_url": f"data:{mime};base64,{b64}"})
                            elif b64:
                                trailing_media.append({
                                    "type": "input_file",
                                    "filename": "tool_attachment",
                                    "file_data": f"data:{mime};base64,{b64}",
                                })
                elif isinstance(part.get("text"), str):
                    user_buf.append({"type": "input_text", "text": part["text"]})
                elif isinstance(part.get("inlineData"), dict):
                    inl = part["inlineData"]
                    mime = inl.get("mimeType") or "application/octet-stream"
                    b64 = inl.get("data") or ""
                    if mime.startswith("image/") and b64:
                        user_buf.append({"type": "input_image", "image_url": f"data:{mime};base64,{b64}"})
                    elif b64:
                        user_buf.append({
                            "type": "input_file",
                            "filename": "attachment",
                            "file_data": f"data:{mime};base64,{b64}",
                        })
                elif isinstance(part.get("fileData"), dict):
                    fd = part["fileData"]
                    uri = fd.get("fileUri") or ""
                    mime = fd.get("mimeType") or ""
                    if mime.startswith("image/") and uri:
                        user_buf.append({"type": "input_image", "image_url": uri})
                    elif uri:
                        user_buf.append({"type": "input_text", "text": f"[File: {uri} ({mime})]"})
            flush_user()
            if trailing_media:
                input_items.append({"type": "message", "role": "user", "content": trailing_media})

    if not input_items:
        input_items.append({"type": "message", "role": "user", "content": [{"type": "input_text", "text": ""}]})
    payload["input"] = input_items

    resp_tools: list[dict[str, Any]] = []
    for tool_entry in req_body.get("tools") or []:
        if not isinstance(tool_entry, dict):
            continue
        for decl in tool_entry.get("functionDeclarations") or []:
            if not isinstance(decl, dict) or not decl.get("name"):
                continue
            raw_params = _first_present(decl, "parameters", "parametersJsonSchema")
            params = normalize_schema(raw_params) if isinstance(raw_params, dict) else {"type": "object", "properties": {}}
            if not isinstance(params, dict) or "type" not in params:
                params = {"type": "object", "properties": {}}
            resp_tools.append({
                "type": "function",
                "name": decl["name"],
                "description": decl.get("description") or "",
                "parameters": params,
                "strict": False,
            })
    if resp_tools:
        payload["tools"] = resp_tools

    tc = req_body.get("toolConfig")
    if isinstance(tc, dict) and isinstance(tc.get("functionCallingConfig"), dict):
        fcc = tc["functionCallingConfig"]
        mode = str(fcc.get("mode") or "").upper()
        allowed = fcc.get("allowedFunctionNames") or []
        if mode == "NONE":
            payload["tool_choice"] = "none"
        elif mode == "ANY":
            payload["tool_choice"] = {"type": "function", "name": allowed[0]} if len(allowed) == 1 else "required"
        elif mode in ("AUTO", "VALIDATED"):
            payload["tool_choice"] = "auto"

    gen_cfg = req_body.get("generationConfig")
    if not isinstance(gen_cfg, dict):
        gen_cfg = {}
    if isinstance(gen_cfg.get("maxOutputTokens"), int) and gen_cfg["maxOutputTokens"] > 0:
        payload["max_output_tokens"] = gen_cfg["maxOutputTokens"]
    if isinstance(gen_cfg.get("temperature"), (int, float)):
        payload["temperature"] = gen_cfg["temperature"]
    if isinstance(gen_cfg.get("topP"), (int, float)):
        payload["top_p"] = gen_cfg["topP"]
    if gen_cfg.get("responseMimeType") == "application/json":
        r_schema = _first_present(gen_cfg, "responseSchema", "responseJsonSchema")
        if isinstance(r_schema, dict):
            payload["text"] = {
                "format": {"type": "json_schema", "name": "response", "schema": normalize_schema(r_schema), "strict": False}
            }
        else:
            payload["text"] = {"format": {"type": "json_object"}}

    if not reasoning:
        del payload["include"]
        return payload, ""
    tcfg = gen_cfg.get("thinkingConfig")
    if force_effort:
        effort = normalize_effort(default_effort)
    elif isinstance(tcfg, dict) and isinstance(tcfg.get("thinkingBudget"), int) and tcfg["thinkingBudget"] == 0:
        effort = "none"
    elif suffix_effort:
        effort = suffix_effort
    else:
        effort = _map_gemini_thinking_effort(gen_cfg, normalize_effort(default_effort))
    payload["reasoning"] = {"effort": effort} if effort == "none" else {"effort": effort, "summary": "auto"}
    return payload, effort


def _gemini_usage(usage: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(usage, dict):
        return {}
    in_tok = int(usage.get("input_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or 0)
    total_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
    cached_tok = int((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
    thought_tok = int((usage.get("output_tokens_details") or {}).get("reasoning_tokens") or 0)
    meta: dict[str, Any] = {
        "promptTokenCount": in_tok,
        "candidatesTokenCount": max(0, out_tok - thought_tok),
        "totalTokenCount": total_tok,
    }
    if cached_tok > 0:
        meta["cachedContentTokenCount"] = cached_tok
    if thought_tok > 0:
        meta["thoughtsTokenCount"] = thought_tok
    return meta


def _gemini_finish_reason(resp_obj: dict[str, Any] | None) -> str:
    if not isinstance(resp_obj, dict):
        return "STOP"
    if resp_obj.get("status") == "incomplete":
        reason = str((resp_obj.get("incomplete_details") or {}).get("reason") or "")
        if "token" in reason:
            return "MAX_TOKENS"
        if "content_filter" in reason or "safety" in reason:
            return "SAFETY"
    return "STOP"


def _send_json(handler, status: int, obj: Any) -> None:
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(raw)))
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.wfile.write(raw)
    handler.close_connection = True


def _send_gemini_error(handler, status: int, message: str) -> None:
    status_map = {
        400: "INVALID_ARGUMENT",
        401: "UNAUTHENTICATED",
        402: "PERMISSION_DENIED",
        403: "PERMISSION_DENIED",
        404: "NOT_FOUND",
        429: "RESOURCE_EXHAUSTED",
        500: "INTERNAL",
        502: "UNAVAILABLE",
        503: "UNAVAILABLE",
        504: "DEADLINE_EXCEEDED",
    }
    code = 403 if status == 402 else status
    _send_json(handler, code, {"error": {"code": code, "message": message, "status": status_map.get(status, "INTERNAL")}})


def _event_error_text(ev: dict[str, Any]) -> str:
    err = ev.get("error")
    if err is None:
        resp_val = ev.get("response")
        err = resp_val.get("error") if isinstance(resp_val, dict) else None
    if err is None:
        err = ev
    return clip_text(json.dumps(err, ensure_ascii=False), 400)


class GeminiResponsesBridge:
    """LoopbackServer handler translating Gemini ``v1beta`` requests into OpenAI Responses calls."""

    def __init__(
        self,
        upstream: ResponsesUpstream,
        models: list[ModelSpec],
        *,
        default_model: str = "",
        default_effort: str = "high",
        force_effort: bool = False,
        log=None,
    ):
        self.upstream = upstream
        self.models = list(models)
        self.by_id = {m.id: m for m in self.models}
        self.default_model = default_model or (self.models[0].id if self.models else "")
        self.default_effort = normalize_effort(default_effort)
        self.force_effort = bool(force_effort)
        self.log = log or (lambda _msg: None)

    def _resolve_target(self, req_model: str) -> str:
        base, _eff = split_model_effort(req_model)
        spec = self.by_id.get(base)
        if spec is not None:
            return spec.target_id
        for item in self.models:
            if item.target_id == base:
                return item.target_id
        default_spec = self.by_id.get(self.default_model)
        if default_spec is not None:
            return default_spec.target_id
        return self.default_model or base or req_model

    def handle(self, handler, body: bytes | None) -> None:
        path = urllib.parse.urlparse(handler.path).path
        if handler.command == "GET":
            self._handle_get(handler, path)
            return
        if handler.command != "POST":
            _send_gemini_error(handler, 405, f"Unsupported method: {handler.command}")
            return
        self._handle_post(handler, path, body or b"{}")

    def _handle_get(self, handler, path: str) -> None:
        if path in ("/healthz", "/"):
            _send_json(handler, 200, {"status": "ok", "protocol": "gemini-v1beta", "models": [m.id for m in self.models]})
            return
        if path.rstrip("/") in ("/v1beta/models", "/v1/models", "/models"):
            if path.startswith("/v1beta/"):
                out = []
                for spec in self.models:
                    for eff in spec.efforts or ("",):  # A model without reasoning once, under its own id.
                        out.append({
                            "name": f"models/{spec.id}-{eff}" if eff else f"models/{spec.id}",
                            "displayName": f"{spec.display_name} ({EFFORT_LABELS[eff]})" if eff else spec.display_name,
                            "description": f"Routed via OpenAI Responses bridge ({spec.id})",
                            "supportedGenerationMethods": ["generateContent", "streamGenerateContent", "countTokens"],
                            "inputTokenLimit": spec.max_tokens,
                            "outputTokenLimit": spec.max_output_tokens,
                            "thinking": eff not in ("", "none"),
                        })
                _send_json(handler, 200, {"models": out})
            else:
                out = [{
                    "id": f"{m.id}-{eff}" if eff else m.id,
                    "object": "model",
                    "owned_by": "covey-gateway-bridge",
                    "context_window": m.max_tokens,
                    "max_tokens": m.max_tokens,
                    "max_output_tokens": m.max_output_tokens,
                } for m in self.models for eff in m.efforts or ("",)]
                _send_json(handler, 200, {"object": "list", "data": out})
            return
        _send_gemini_error(handler, 404, f"Unsupported path: {path}")

    def _handle_post(self, handler, path: str, raw_body: bytes) -> None:
        prefix = "/v1beta/models/"
        if not path.startswith(prefix):
            _send_gemini_error(handler, 404, f"Unsupported endpoint: {path}")
            return
        rest = path[len(prefix):]
        colon = rest.rfind(":")
        if colon == -1:
            _send_gemini_error(handler, 404, f"Missing action in path: {path}")
            return
        requested_model = urllib.parse.unquote(rest[:colon])
        action = rest[colon + 1:]

        if action == "countTokens":
            _send_json(handler, 200, {"totalTokens": max(1, len(raw_body) // 4)})
            return
        if action not in ("streamGenerateContent", "generateContent"):
            _send_gemini_error(handler, 404, f"Unsupported action: {action}")
            return

        try:
            req_body = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            _send_gemini_error(handler, 400, f"Invalid JSON request body: {exc}")
            return

        target_model = self._resolve_target(requested_model)
        payload, effort = gemini_to_responses_payload(
            req_body,
            requested_model,
            target_model=target_model,
            default_effort=self.default_effort,
            force_effort=self.force_effort,
            reasoning=_takes_reasoning(self.models, target_model),
        )

        started = time.monotonic()
        try:
            conn, status, up_resp, err_bytes = self.upstream.open_stream(
                payload, client_check=lambda: client_gone(handler)
            )
        except OSError as exc:
            self.log(f"gemini_bridge upstream_error={type(exc).__name__} model={target_model}")
            _send_gemini_error(handler, 502, f"Upstream connection error: {exc}")
            return

        if err_bytes is not None or up_resp is None or conn is None:
            msg = clip_text((err_bytes or b"").decode("utf-8", "replace"), 500)
            self.log(f"gemini_bridge action={action} model={target_model} effort={effort} status={status}")
            _send_gemini_error(handler, status, f"Upstream error ({status}): {msg}")
            return

        try:
            if action == "streamGenerateContent":
                self._stream(handler, up_resp, target_model, effort, started)
            else:
                self._non_stream(handler, up_resp, target_model, effort, started)
        except (BrokenPipeError, ConnectionResetError):
            handler.close_connection = True
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _write_sse(self, handler, chunk: dict[str, Any]) -> None:
        handler.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode("utf-8"))
        handler.wfile.flush()

    def _stream(self, handler, up_resp, model_name: str, effort: str, started: float) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True

        pending_reasoning: dict[str, Any] | None = None
        emitted_fc_ids: set[str] = set()
        emitted_text_any = False
        final_resp: dict[str, Any] | None = None
        stream_error: str | None = None
        blocked = ""  # The upstream's words when its error was a content-safety block.

        for ev in upstream_events(up_resp):
            etype = ev.get("type")
            if etype in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                delta = ev.get("delta")
                if isinstance(delta, str) and delta:
                    self._write_sse(handler, {
                        "candidates": [{"content": {"role": "model", "parts": [{"text": delta, "thought": True}]}, "index": 0}],
                        "modelVersion": model_name,
                    })
            elif etype == "response.output_text.delta":
                delta = ev.get("delta")
                if isinstance(delta, str) and delta:
                    part: dict[str, Any] = {"text": delta}
                    if pending_reasoning is not None:
                        part["thoughtSignature"] = encode_thought_signature(reasoning=pending_reasoning)
                        pending_reasoning = None
                    emitted_text_any = True
                    self._write_sse(handler, {
                        "candidates": [{"content": {"role": "model", "parts": [part]}, "index": 0}],
                        "modelVersion": model_name,
                    })
            elif etype == "response.output_item.done":
                item = ev.get("item")
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                if itype == "reasoning" and item.get("encrypted_content"):
                    pending_reasoning = item
                elif itype == "function_call":
                    call_id = str(_first_present(item, "call_id", "id") or "")
                    if call_id and call_id in emitted_fc_ids:
                        continue
                    if call_id:
                        emitted_fc_ids.add(call_id)
                    sig = encode_thought_signature(reasoning=pending_reasoning, call_id=call_id or None)
                    pending_reasoning = None
                    self._write_sse(handler, {
                        "candidates": [{
                            "content": {"role": "model", "parts": [{
                                "functionCall": {"id": call_id, "name": item.get("name") or "", "args": parse_fc_args(item.get("arguments"))},
                                "thoughtSignature": sig,
                            }]},
                            "index": 0,
                        }],
                        "modelVersion": model_name,
                    })
            elif etype in ("response.completed", "response.incomplete"):
                if isinstance(ev.get("response"), dict):
                    final_resp = ev["response"]
            elif etype in ("response.failed", "error"):
                stream_error, blocked = _event_error_text(ev), event_blocked(ev)

        if stream_error and final_resp is None:
            self._write_sse(handler, {"error": blocked_error("gemini", blocked) if blocked else {
                "code": 500, "message": f"Upstream stream failed: {stream_error}", "status": "INTERNAL"}})
            return

        trailing_parts: list[dict[str, Any]] = []
        if final_resp:
            for item in final_resp.get("output") or []:
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                if itype == "function_call":
                    cid = str(_first_present(item, "call_id", "id") or "")
                    if cid not in emitted_fc_ids:
                        emitted_fc_ids.add(cid)
                        sig = encode_thought_signature(reasoning=pending_reasoning, call_id=cid or None)
                        pending_reasoning = None
                        trailing_parts.append({
                            "functionCall": {"id": cid, "name": item.get("name") or "", "args": parse_fc_args(item.get("arguments"))},
                            "thoughtSignature": sig,
                        })
                elif itype == "message" and not emitted_text_any:
                    for blk in item.get("content") or []:
                        if isinstance(blk, dict) and blk.get("type") == "output_text" and blk.get("text"):
                            part = {"text": blk["text"]}
                            if pending_reasoning is not None:
                                part["thoughtSignature"] = encode_thought_signature(reasoning=pending_reasoning)
                                pending_reasoning = None
                            trailing_parts.append(part)
                            emitted_text_any = True

        usage_meta = _gemini_usage(final_resp.get("usage") if final_resp else None)
        finish_reason = _gemini_finish_reason(final_resp)
        final_chunk: dict[str, Any] = {
            "candidates": [{"content": {"role": "model", "parts": trailing_parts}, "finishReason": finish_reason, "index": 0}],
            "modelVersion": model_name,
        }
        if usage_meta:
            final_chunk["usageMetadata"] = usage_meta
        self._write_sse(handler, final_chunk)
        self.log(f"gemini_bridge stream model={model_name} effort={effort} finish={finish_reason} ms={round((time.monotonic() - started) * 1000)}")

    def _non_stream(self, handler, up_resp, model_name: str, effort: str, started: float) -> None:
        final_resp: dict[str, Any] | None = None
        stream_error: str | None = None
        blocked = ""  # The upstream's words when its error was a content-safety block.
        thought_chunks: list[str] = []
        text_chunks: list[str] = []

        for ev in upstream_events(up_resp):
            etype = ev.get("type")
            if etype in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta") and isinstance(ev.get("delta"), str):
                thought_chunks.append(ev["delta"])
            elif etype == "response.output_text.delta" and isinstance(ev.get("delta"), str):
                text_chunks.append(ev["delta"])
            elif etype in ("response.completed", "response.incomplete") and isinstance(ev.get("response"), dict):
                final_resp = ev["response"]
            elif etype in ("response.failed", "error"):
                stream_error, blocked = _event_error_text(ev), event_blocked(ev)

        if stream_error and final_resp is None:
            if blocked:
                _send_gemini_error(handler, 400, blocked)
            else:
                _send_gemini_error(handler, 500, f"Upstream failed: {stream_error}")
            return

        parts: list[dict[str, Any]] = []
        pending_reasoning: dict[str, Any] | None = None
        if final_resp:
            for item in final_resp.get("output") or []:
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                if itype == "reasoning":
                    if item.get("encrypted_content"):
                        pending_reasoning = item
                    for sm in item.get("summary") or []:
                        if isinstance(sm, dict) and sm.get("text"):
                            parts.append({"text": sm["text"], "thought": True})
                elif itype == "function_call":
                    cid = str(_first_present(item, "call_id", "id") or "")
                    sig = encode_thought_signature(reasoning=pending_reasoning, call_id=cid or None)
                    pending_reasoning = None
                    parts.append({
                        "functionCall": {"id": cid, "name": item.get("name") or "", "args": parse_fc_args(item.get("arguments"))},
                        "thoughtSignature": sig,
                    })
                elif itype == "message":
                    for blk in item.get("content") or []:
                        if isinstance(blk, dict) and blk.get("type") == "output_text" and blk.get("text"):
                            part = {"text": blk["text"]}
                            if pending_reasoning is not None:
                                part["thoughtSignature"] = encode_thought_signature(reasoning=pending_reasoning)
                                pending_reasoning = None
                            parts.append(part)
        else:
            if thought_chunks:
                parts.append({"text": "".join(thought_chunks), "thought": True})
            if text_chunks:
                parts.append({"text": "".join(text_chunks)})

        usage_meta = _gemini_usage(final_resp.get("usage") if final_resp else None)
        finish_reason = _gemini_finish_reason(final_resp)
        out: dict[str, Any] = {
            "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish_reason, "index": 0}],
            "modelVersion": model_name,
        }
        if usage_meta:
            out["usageMetadata"] = usage_meta
        _send_json(handler, 200, out)
        self.log(f"gemini_bridge generate model={model_name} effort={effort} finish={finish_reason} ms={round((time.monotonic() - started) * 1000)}")


# --------------------------------------------------------------------------- Anthropic Messages -> OpenAI Responses


def _map_anthropic_effort(req_body: dict[str, Any], default_effort: str) -> str:
    oc = req_body.get("output_config")
    if isinstance(oc, dict) and isinstance(oc.get("effort"), str) and oc["effort"].strip():
        return normalize_effort(oc["effort"], default_effort)
    thinking = req_body.get("thinking")
    if isinstance(thinking, dict):
        ttype = str(thinking.get("type") or "").lower()
        if ttype == "disabled":
            return "none"
        if ttype == "enabled":
            budget = thinking.get("budget_tokens")
            if isinstance(budget, int):
                if budget <= 2048:
                    return "low"
                if budget <= 8192:
                    return "medium"
                if budget <= 20000:
                    return "high"
                return "xhigh"
    return normalize_effort(default_effort)


def _anthropic_image_item(source: dict[str, Any]) -> dict[str, Any] | None:
    stype = source.get("type")
    if stype == "base64":
        mime = source.get("media_type") or "image/png"
        data = source.get("data") or ""
        if data:
            return {"type": "input_image", "image_url": f"data:{mime};base64,{data}"}
    elif stype == "url" and source.get("url"):
        return {"type": "input_image", "image_url": str(source["url"])}
    return None


def anthropic_to_responses_payload(
    req_body: dict[str, Any],
    target_model: str | None = None,
    default_effort: str = "high",
    *,
    force_effort: bool = False,
    reasoning: bool = True,
) -> tuple[dict[str, Any], str]:
    """The Responses request for an Anthropic Messages one, and the effort it carries; ``reasoning`` as for
    ``gemini_to_responses_payload``."""
    req_model = str(req_body.get("model") or "")
    base_model, suffix_effort = split_model_effort(req_model)
    model_name = target_model or base_model or req_model

    payload: dict[str, Any] = {
        "model": model_name,
        "stream": True,
        "store": False,
        "include": ["reasoning.encrypted_content"],
    }

    system = req_body.get("system")
    if isinstance(system, str) and system:
        payload["instructions"] = system
    elif isinstance(system, list):
        parts = [
            blk["text"]
            for blk in system
            if isinstance(blk, dict) and blk.get("type") == "text" and isinstance(blk.get("text"), str) and blk["text"]
        ]
        if parts:
            payload["instructions"] = "\n\n".join(parts)

    input_items: list[dict[str, Any]] = []
    seen_reasoning_ids: set[str] = set()

    for turn_idx, msg in enumerate(req_body.get("messages") or []):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role") or "user"
        content = msg.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content if isinstance(content, list) else [])

        if role == "assistant":
            text_buf: list[dict[str, Any]] = []

            def flush_assistant() -> None:
                if text_buf:
                    input_items.append({"type": "message", "role": "assistant", "content": list(text_buf)})
                    text_buf.clear()

            for blk_idx, blk in enumerate(blocks):
                if not isinstance(blk, dict):
                    continue
                btype = blk.get("type")
                if btype == "thinking":
                    sig_data = decode_thought_signature(blk.get("signature"))
                    if sig_data and isinstance(sig_data.get("reasoning"), dict):
                        rs = sig_data["reasoning"]
                        rs_id = rs.get("id") or f"rs_cc_{turn_idx}_{blk_idx}"
                        enc = rs.get("encrypted_content")
                        if enc and rs_id not in seen_reasoning_ids:
                            flush_assistant()
                            seen_reasoning_ids.add(rs_id)
                            input_items.append({
                                "type": "reasoning",
                                "id": rs_id,
                                "summary": rs.get("summary") or [],
                                "encrypted_content": enc,
                            })
                elif btype == "text":
                    text = blk.get("text")
                    if isinstance(text, str) and text != "":
                        text_buf.append({"type": "output_text", "text": text})
                elif btype == "tool_use":
                    flush_assistant()
                    call_id = str(blk.get("id") or f"call_cc_{turn_idx}_{blk_idx}")
                    args_obj = blk.get("input") if blk.get("input") is not None else {}
                    input_items.append({
                        "type": "function_call",
                        "call_id": call_id,
                        "name": str(blk.get("name") or ""),
                        "arguments": json.dumps(args_obj, ensure_ascii=False),
                    })
            flush_assistant()
        else:
            user_buf: list[dict[str, Any]] = []
            trailing_media: list[dict[str, Any]] = []

            def flush_user() -> None:
                if user_buf:
                    input_items.append({"type": "message", "role": "user", "content": list(user_buf)})
                    user_buf.clear()

            for blk_idx, blk in enumerate(blocks):
                if not isinstance(blk, dict):
                    continue
                btype = blk.get("type")
                if btype == "tool_result":
                    flush_user()
                    call_id = str(blk.get("tool_use_id") or f"call_cc_orphan_{turn_idx}_{blk_idx}")
                    raw_out = blk.get("content")
                    text_parts: list[str] = []
                    if isinstance(raw_out, str):
                        text_parts.append(raw_out)
                    elif isinstance(raw_out, list):
                        for sub in raw_out:
                            if isinstance(sub, str):
                                text_parts.append(sub)
                            elif isinstance(sub, dict):
                                stype = sub.get("type")
                                if stype == "text" and isinstance(sub.get("text"), str):
                                    text_parts.append(sub["text"])
                                elif stype == "image" and isinstance(sub.get("source"), dict):
                                    img = _anthropic_image_item(sub["source"])
                                    if img:
                                        trailing_media.append(img)
                    elif raw_out is not None:
                        text_parts.append(json.dumps(raw_out, ensure_ascii=False))
                    out_text = "\n".join(text_parts)
                    if blk.get("is_error") and out_text and not out_text.startswith("[error]"):
                        out_text = f"[error] {out_text}"
                    input_items.append({"type": "function_call_output", "call_id": call_id, "output": out_text})
                elif btype == "text":
                    if isinstance(blk.get("text"), str):
                        user_buf.append({"type": "input_text", "text": blk["text"]})
                elif btype == "image" and isinstance(blk.get("source"), dict):
                    img = _anthropic_image_item(blk["source"])
                    if img:
                        user_buf.append(img)
                elif btype == "document" and isinstance(blk.get("source"), dict):
                    src = blk["source"]
                    if src.get("type") == "base64" and src.get("data"):
                        mime = src.get("media_type") or "application/pdf"
                        user_buf.append({
                            "type": "input_file",
                            "filename": str(blk.get("title") or "document"),
                            "file_data": f"data:{mime};base64,{src['data']}",
                        })
            flush_user()
            if trailing_media:
                input_items.append({"type": "message", "role": "user", "content": trailing_media})

    if not input_items:
        input_items.append({"type": "message", "role": "user", "content": [{"type": "input_text", "text": ""}]})
    payload["input"] = input_items

    resp_tools: list[dict[str, Any]] = []
    for tool in req_body.get("tools") or []:
        if not isinstance(tool, dict) or not tool.get("name"):
            continue
        if "input_schema" not in tool:
            continue
        params = normalize_schema(tool["input_schema"]) if isinstance(tool["input_schema"], dict) else {"type": "object", "properties": {}}
        if not isinstance(params, dict) or "type" not in params:
            params = {"type": "object", "properties": {}}
        resp_tools.append({
            "type": "function",
            "name": str(tool["name"]),
            "description": str(tool.get("description") or ""),
            "parameters": params,
            "strict": False,
        })
    if resp_tools:
        payload["tools"] = resp_tools

    tc = req_body.get("tool_choice")
    if isinstance(tc, dict):
        tctype = str(tc.get("type") or "").lower()
        if tctype == "auto":
            payload["tool_choice"] = "auto"
        elif tctype == "any":
            payload["tool_choice"] = "required"
        elif tctype == "none":
            payload["tool_choice"] = "none"
        elif tctype == "tool" and tc.get("name"):
            payload["tool_choice"] = {"type": "function", "name": str(tc["name"])}

    if isinstance(req_body.get("max_tokens"), int) and req_body["max_tokens"] > 0:
        payload["max_output_tokens"] = req_body["max_tokens"]
    if isinstance(req_body.get("temperature"), (int, float)):
        payload["temperature"] = req_body["temperature"]
    if isinstance(req_body.get("top_p"), (int, float)):
        payload["top_p"] = req_body["top_p"]

    if not reasoning:
        del payload["include"]
        return payload, ""
    effort = normalize_effort(default_effort) if force_effort else (suffix_effort or _map_anthropic_effort(req_body, default_effort))
    payload["reasoning"] = {"effort": effort} if effort == "none" else {"effort": effort, "summary": "auto"}
    return payload, effort


def _anthropic_usage(usage: dict[str, Any] | None) -> dict[str, int]:
    if not isinstance(usage, dict):
        return {"input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0}
    in_tok = int(usage.get("input_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or 0)
    cached_tok = int((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
    return {
        "input_tokens": max(0, in_tok - cached_tok),
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": cached_tok,
        "output_tokens": out_tok,
    }


def _anthropic_stop_reason(final_resp: dict[str, Any] | None, saw_tool_use: bool) -> str:
    if saw_tool_use:
        return "tool_use"
    if isinstance(final_resp, dict) and final_resp.get("status") == "incomplete":
        reason = str((final_resp.get("incomplete_details") or {}).get("reason") or "")
        if "token" in reason:
            return "max_tokens"
    return "end_turn"


def _send_anthropic_error(handler, status: int, message: str) -> None:
    err_type = {
        400: "invalid_request_error",
        401: "authentication_error",
        402: "permission_error",
        403: "permission_error",
        404: "not_found_error",
        429: "rate_limit_error",
        503: "overloaded_error",
        529: "overloaded_error",
    }.get(status, "api_error")
    _send_json(handler, status, {"type": "error", "error": {"type": err_type, "message": message}})


class AnthropicResponsesBridge:
    """LoopbackServer handler translating Anthropic Messages (``/v1/messages``) into streaming OpenAI Responses."""

    def __init__(
        self,
        upstream: ResponsesUpstream,
        models: list[ModelSpec],
        *,
        default_model: str = "",
        default_effort: str = "high",
        force_effort: bool = False,
        log=None,
    ):
        self.upstream = upstream
        self.models = list(models)
        self.by_id = {m.id: m for m in self.models}
        self.default_model = default_model or (self.models[0].id if self.models else "")
        self.default_effort = normalize_effort(default_effort)
        self.force_effort = bool(force_effort)
        self.log = log or (lambda _msg: None)

    def _resolve_target(self, req_model: str) -> str:
        base, _eff = split_model_effort(req_model)
        spec = self.by_id.get(base)
        if spec is not None:
            return spec.target_id
        for item in self.models:
            if item.target_id == base:
                return item.target_id
        default_spec = self.by_id.get(self.default_model)
        if default_spec is not None:
            return default_spec.target_id
        return self.default_model or base or req_model

    def handle(self, handler, body: bytes | None) -> None:
        path = urllib.parse.urlparse(handler.path).path.rstrip("/") or "/"
        if handler.command == "GET":
            if path in ("/healthz", "/"):
                _send_json(handler, 200, {"status": "ok", "protocol": "anthropic-messages", "models": [m.id for m in self.models]})
            elif path in ("/v1/models", "/models"):
                _send_json(handler, 200, {"data": [{"id": m.id, "type": "model", "display_name": m.display_name} for m in self.models]})
            else:
                _send_anthropic_error(handler, 404, f"Unsupported path: {path}")
            return
        if handler.command != "POST":
            _send_anthropic_error(handler, 405, f"Unsupported method: {handler.command}")
            return

        raw_body = body or b"{}"
        if path == "/v1/messages/count_tokens":
            _send_json(handler, 200, {"input_tokens": max(1, len(raw_body) // 4)})
            return
        if path != "/v1/messages":
            _send_anthropic_error(handler, 404, f"Unsupported endpoint: {path}")
            return

        try:
            req_body = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            _send_anthropic_error(handler, 400, f"Invalid JSON request body: {exc}")
            return

        req_model = str(req_body.get("model") or "")
        target_model = self._resolve_target(req_model)
        payload, effort = anthropic_to_responses_payload(
            req_body,
            target_model=target_model,
            default_effort=self.default_effort,
            force_effort=self.force_effort,
            reasoning=_takes_reasoning(self.models, target_model),
        )
        is_stream = bool(req_body.get("stream", False))

        started = time.monotonic()
        try:
            conn, status, up_resp, err_bytes = self.upstream.open_stream(
                payload, client_check=lambda: client_gone(handler)
            )
        except OSError as exc:
            self.log(f"anthropic_bridge upstream_error={type(exc).__name__} model={target_model}")
            _send_anthropic_error(handler, 502, f"Upstream connection error: {exc}")
            return

        if err_bytes is not None or up_resp is None or conn is None:
            msg = clip_text((err_bytes or b"").decode("utf-8", "replace"), 500)
            self.log(f"anthropic_bridge model={target_model} effort={effort} status={status}")
            _send_anthropic_error(handler, status, f"Upstream error ({status}): {msg}")
            return

        try:
            if is_stream:
                self._stream(handler, up_resp, req_model or target_model, effort, started)
            else:
                self._non_stream(handler, up_resp, req_model or target_model, effort, started)
        except (BrokenPipeError, ConnectionResetError):
            handler.close_connection = True
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _emit(self, handler, event: str, data: dict[str, Any]) -> None:
        chunk = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
        handler.wfile.write(chunk)
        handler.wfile.flush()

    def _stream(self, handler, up_resp, response_model: str, effort: str, started: float) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True

        msg_id = f"msg_covey_{int(time.time() * 1000)}"
        self._emit(handler, "message_start", {
            "type": "message_start",
            "message": {
                "id": msg_id,
                "type": "message",
                "role": "assistant",
                "model": response_model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0},
            },
        })

        next_index = 0
        open_kind: str | None = None
        open_index: int | None = None
        open_call_item_id: str | None = None
        open_call_has_delta = False
        emitted_fc_ids: set[str] = set()
        emitted_text_any = False
        saw_tool_use = False
        final_resp: dict[str, Any] | None = None
        stream_error: str | None = None
        blocked = ""  # The upstream's words when its error was a content-safety block.

        def close_block() -> None:
            nonlocal open_kind, open_index, open_call_item_id, open_call_has_delta
            if open_index is not None:
                self._emit(handler, "content_block_stop", {"type": "content_block_stop", "index": open_index})
            open_kind = None
            open_index = None
            open_call_item_id = None
            open_call_has_delta = False

        def open_block(kind: str, content_block: dict[str, Any]) -> int:
            nonlocal next_index, open_kind, open_index
            close_block()
            idx = next_index
            next_index += 1
            open_kind = kind
            open_index = idx
            self._emit(handler, "content_block_start", {"type": "content_block_start", "index": idx, "content_block": content_block})
            return idx

        for ev in upstream_events(up_resp):
            etype = ev.get("type")

            if etype in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                delta = ev.get("delta")
                if isinstance(delta, str) and delta:
                    if open_kind != "thinking":
                        open_block("thinking", {"type": "thinking", "thinking": ""})
                    self._emit(handler, "content_block_delta", {
                        "type": "content_block_delta",
                        "index": open_index,
                        "delta": {"type": "thinking_delta", "thinking": delta},
                    })

            elif etype == "response.output_text.delta":
                delta = ev.get("delta")
                if isinstance(delta, str) and delta:
                    if open_kind != "text":
                        open_block("text", {"type": "text", "text": ""})
                    emitted_text_any = True
                    self._emit(handler, "content_block_delta", {
                        "type": "content_block_delta",
                        "index": open_index,
                        "delta": {"type": "text_delta", "text": delta},
                    })

            elif etype == "response.output_item.added":
                item = ev.get("item")
                if isinstance(item, dict) and item.get("type") == "function_call":
                    call_id = str(_first_present(item, "call_id", "id") or f"toolu_{next_index}")
                    item_id = str(item.get("id") or call_id)
                    emitted_fc_ids.add(call_id)
                    saw_tool_use = True
                    open_block("tool_use", {"type": "tool_use", "id": call_id, "name": str(item.get("name") or ""), "input": {}})
                    open_call_item_id = item_id
                    open_call_has_delta = False

            elif etype == "response.function_call_arguments.delta":
                delta = ev.get("delta")
                if open_kind == "tool_use" and isinstance(delta, str) and delta:
                    open_call_has_delta = True
                    self._emit(handler, "content_block_delta", {
                        "type": "content_block_delta",
                        "index": open_index,
                        "delta": {"type": "input_json_delta", "partial_json": delta},
                    })

            elif etype == "response.output_item.done":
                item = ev.get("item")
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                if itype == "reasoning":
                    if item.get("encrypted_content"):
                        sig = encode_thought_signature(reasoning=item)
                        if open_kind != "thinking":
                            open_block("thinking", {"type": "thinking", "thinking": ""})
                        self._emit(handler, "content_block_delta", {
                            "type": "content_block_delta",
                            "index": open_index,
                            "delta": {"type": "signature_delta", "signature": sig},
                        })
                    if open_kind == "thinking":
                        close_block()
                elif itype == "function_call":
                    call_id = str(_first_present(item, "call_id", "id") or f"toolu_{next_index}")
                    item_id = str(item.get("id") or call_id)
                    raw_args = item.get("arguments")
                    args_json = raw_args if isinstance(raw_args, str) else json.dumps(raw_args or {}, ensure_ascii=False)
                    if open_kind == "tool_use" and open_call_item_id == item_id:
                        if not open_call_has_delta and args_json:
                            self._emit(handler, "content_block_delta", {
                                "type": "content_block_delta",
                                "index": open_index,
                                "delta": {"type": "input_json_delta", "partial_json": args_json},
                            })
                        close_block()
                    elif call_id not in emitted_fc_ids:
                        emitted_fc_ids.add(call_id)
                        saw_tool_use = True
                        idx = open_block("tool_use", {"type": "tool_use", "id": call_id, "name": str(item.get("name") or ""), "input": {}})
                        if args_json:
                            self._emit(handler, "content_block_delta", {
                                "type": "content_block_delta",
                                "index": idx,
                                "delta": {"type": "input_json_delta", "partial_json": args_json},
                            })
                        close_block()
                elif itype == "message" and open_kind == "text":
                    close_block()

            elif etype in ("response.completed", "response.incomplete"):
                if isinstance(ev.get("response"), dict):
                    final_resp = ev["response"]

            elif etype in ("response.failed", "error"):
                stream_error, blocked = _event_error_text(ev), event_blocked(ev)

        if stream_error and final_resp is None:
            close_block()
            self._emit(handler, "error", {"type": "error", "error": blocked_error("anthropic", blocked) if blocked else {
                "type": "api_error", "message": f"Upstream stream failed: {stream_error}"}})
            return

        if final_resp:
            for item in final_resp.get("output") or []:
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                if itype == "function_call":
                    cid = str(_first_present(item, "call_id", "id") or f"toolu_{next_index}")
                    if cid not in emitted_fc_ids:
                        emitted_fc_ids.add(cid)
                        saw_tool_use = True
                        raw_args = item.get("arguments")
                        args_json = raw_args if isinstance(raw_args, str) else json.dumps(raw_args or {}, ensure_ascii=False)
                        idx = open_block("tool_use", {"type": "tool_use", "id": cid, "name": str(item.get("name") or ""), "input": {}})
                        if args_json:
                            self._emit(handler, "content_block_delta", {
                                "type": "content_block_delta",
                                "index": idx,
                                "delta": {"type": "input_json_delta", "partial_json": args_json},
                            })
                        close_block()
                elif itype == "message" and not emitted_text_any:
                    for blk in item.get("content") or []:
                        if isinstance(blk, dict) and blk.get("type") == "output_text" and blk.get("text"):
                            idx = open_block("text", {"type": "text", "text": ""})
                            self._emit(handler, "content_block_delta", {
                                "type": "content_block_delta",
                                "index": idx,
                                "delta": {"type": "text_delta", "text": blk["text"]},
                            })
                            emitted_text_any = True
                            close_block()

        close_block()
        usage = _anthropic_usage(final_resp.get("usage") if final_resp else None)
        stop_reason = _anthropic_stop_reason(final_resp, saw_tool_use)
        self._emit(handler, "message_delta", {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": usage,
        })
        self._emit(handler, "message_stop", {"type": "message_stop"})
        self.log(f"anthropic_bridge stream model={response_model} effort={effort} stop={stop_reason} ms={round((time.monotonic() - started) * 1000)}")

    def _non_stream(self, handler, up_resp, response_model: str, effort: str, started: float) -> None:
        final_resp: dict[str, Any] | None = None
        stream_error: str | None = None
        blocked = ""  # The upstream's words when its error was a content-safety block.
        text_chunks: list[str] = []
        thought_chunks: list[str] = []

        for ev in upstream_events(up_resp):
            etype = ev.get("type")
            if etype in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta") and isinstance(ev.get("delta"), str):
                thought_chunks.append(ev["delta"])
            elif etype == "response.output_text.delta" and isinstance(ev.get("delta"), str):
                text_chunks.append(ev["delta"])
            elif etype in ("response.completed", "response.incomplete") and isinstance(ev.get("response"), dict):
                final_resp = ev["response"]
            elif etype in ("response.failed", "error"):
                stream_error, blocked = _event_error_text(ev), event_blocked(ev)

        if stream_error and final_resp is None:
            if blocked:
                _send_anthropic_error(handler, 400, blocked)
            else:
                _send_anthropic_error(handler, 500, f"Upstream failed: {stream_error}")
            return

        content: list[dict[str, Any]] = []
        saw_tool_use = False
        if final_resp:
            for item in final_resp.get("output") or []:
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                if itype == "reasoning":
                    summary = "".join(sm.get("text") or "" for sm in (item.get("summary") or []) if isinstance(sm, dict))
                    sig = encode_thought_signature(reasoning=item) if item.get("encrypted_content") else ""
                    if summary or sig:
                        blk: dict[str, Any] = {"type": "thinking", "thinking": summary}
                        if sig:
                            blk["signature"] = sig
                        content.append(blk)
                elif itype == "function_call":
                    saw_tool_use = True
                    content.append({
                        "type": "tool_use",
                        "id": str(_first_present(item, "call_id", "id") or f"toolu_{len(content)}"),
                        "name": str(item.get("name") or ""),
                        "input": parse_fc_args(item.get("arguments")),
                    })
                elif itype == "message":
                    for sub in item.get("content") or []:
                        if isinstance(sub, dict) and sub.get("type") == "output_text" and sub.get("text"):
                            content.append({"type": "text", "text": sub["text"]})
        else:
            if thought_chunks:
                content.append({"type": "thinking", "thinking": "".join(thought_chunks)})
            if text_chunks:
                content.append({"type": "text", "text": "".join(text_chunks)})

        usage = _anthropic_usage(final_resp.get("usage") if final_resp else None)
        stop_reason = _anthropic_stop_reason(final_resp, saw_tool_use)
        _send_json(handler, 200, {
            "id": f"msg_covey_{int(time.time() * 1000)}",
            "type": "message",
            "role": "assistant",
            "model": response_model,
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": usage,
        })
        self.log(f"anthropic_bridge non_stream model={response_model} effort={effort} stop={stop_reason} ms={round((time.monotonic() - started) * 1000)}")


# ----------------------------------------------------------------------------------- Native Passthrough Relay


class PassthroughRelay:
    """Loopback relay for native Anthropic, Gemini, or OpenAI Responses upstreams.

    Injects lazy credentials and custom headers without exposing secrets to child env, optionally applies
    ``BusyTransport`` (429 retry + 403 ``quota_hold``), standard Anthropic ``sdk-cli -> cli`` normalization,
    and JSON ``model`` rewriting.
    """

    def __init__(
        self,
        upstream_base: str,
        *,
        token_loader=None,
        headers: dict[str, str] | None = None,
        auth_header: str = "Authorization",
        auth_prefix: str = "Bearer ",
        timeout: float = 600.0,
        log=None,
        transport: BusyTransport | None = None,
        normalize_anthropic: bool = False,
        model_rewrite: dict[str, str] | None = None,
        spent_format: str = "anthropic",
        force_thinking_disabled: bool = False,
    ):
        self.upstream = upstream_base.rstrip("/")
        self.token_loader = token_loader or (lambda: "")
        self.headers = dict(headers or {})
        self.auth_header = auth_header
        self.auth_prefix = auth_prefix
        self.timeout = float(timeout)
        self.log = log or (lambda _msg: None)
        self.transport = transport
        self.normalize_anthropic = bool(normalize_anthropic)
        self.model_rewrite = dict(model_rewrite or {})
        self.spent_format = spent_format
        self.force_thinking_disabled = bool(force_thinking_disabled)
        self.opener = build_opener(direct=is_loopback(self.upstream))

    def _target_url(self, req_path: str) -> str:
        if self.upstream.endswith("/v1") and req_path.startswith("/v1/"):
            return self.upstream + req_path[3:]
        return self.upstream + req_path

    def handle(self, handler, body: bytes | None) -> None:
        started = time.monotonic()
        fwd_headers = {
            k: v for k, v in handler.headers.items()
            if k.lower() not in _PASSTHROUGH_HOP and k.lower() not in AUTH_HEADERS
        }
        if self.headers:
            override = {k.lower() for k in self.headers}
            fwd_headers = {k: v for k, v in fwd_headers.items() if k.lower() not in override}
            fwd_headers.update(self.headers)
        token = str(self.token_loader() or "").strip()
        if token:
            fwd_headers[self.auth_header] = f"{self.auth_prefix}{token}"

        send_body = body
        path = handler.path.split("?", 1)[0]
        encoding = handler.headers.get("Content-Encoding", "identity")
        normalized = False
        plain_body = False
        if self.normalize_anthropic and handler.command == "POST" and path == "/v1/messages" and send_body:
            fwd_headers, send_body, normalized, plain_body = normalize_anthropic_messages(fwd_headers, send_body, encoding)
            if plain_body:
                fwd_headers = {k: v for k, v in fwd_headers.items() if k.lower() != "content-encoding"}
                encoding = "identity"
        if self.force_thinking_disabled and handler.command == "POST" and path == "/v1/messages" and send_body:
            send_body, _disabled, body_plain = disable_anthropic_thinking(send_body, encoding)
            if body_plain and not plain_body:
                fwd_headers = {k: v for k, v in fwd_headers.items() if k.lower() != "content-encoding"}
                encoding = "identity"
                plain_body = True
        if self.model_rewrite and handler.command == "POST" and send_body:
            send_body, _rewrote, body_plain = rewrite_model_in_body(send_body, self.model_rewrite, encoding)
            if body_plain and not plain_body:
                fwd_headers = {k: v for k, v in fwd_headers.items() if k.lower() != "content-encoding"}
        fwd_headers["Accept-Encoding"] = "identity"

        target_url = self._target_url(handler.path)
        held = b""
        if self.transport is not None:
            outcome = self.transport.open_upstream(
                handler.command, target_url, send_body if send_body else None, fwd_headers,
                timeout=self.timeout, check_stream=True, opener=self.opener,
                client_check=lambda: client_gone(handler),
            )
            if outcome.kind == "quota_held":
                status, err_obj = spent_quota_response(self.spent_format, self.transport.display, outcome.message)
                _send_json(handler, status, err_obj)
                return
            if outcome.kind == "blocked":
                _send_json(handler, *blocked_response(self.spent_format, outcome.message))
                return
            if outcome.kind == "aborted":
                handler.close_connection = True
                return
            if outcome.kind == "error":
                self.log(f"passthrough {handler.command} {path} error={outcome.message} normalized={int(normalized)}")
                _send_json(handler, 502, {"type": "error", "error": {"type": "api_error", "message": "无法连接上游模型服务"}})
                return
            if outcome.kind == "busy_gave_up":
                handler.send_response(429)
                for k, v in outcome.headers.items():
                    if k.lower() not in _RESPONSE_DROP and k.lower() != "retry-after":
                        handler.send_header(k, v)
                handler.send_header("Content-Length", str(len(outcome.held)))
                handler.send_header("Connection", "close")
                handler.end_headers()
                handler.wfile.write(outcome.held)
                handler.close_connection = True
                return
            status, response, held = outcome.status, outcome.response, outcome.held
        else:
            try:
                status, response = send(
                    self.opener, handler.command, target_url,
                    send_body if send_body else None, fwd_headers, self.timeout,
                )
            except OSError as exc:
                self.log(f"passthrough {handler.command} {path} error={type(exc).__name__} normalized={int(normalized)}")
                _send_json(handler, 502, {"type": "error", "error": {"type": "api_error", "message": "无法连接上游模型服务"}})
                return

        with response:
            try:
                handler.send_response(status)
                copy_headers(handler, response, _RESPONSE_DROP)
                handler.send_header("Connection", "close")
                handler.end_headers()
                handler.close_connection = True
            except (BrokenPipeError, ConnectionResetError):
                handler.close_connection = True
            else:
                if handler.command != "HEAD":
                    pass_stream(handler, status, response, held, self.spent_format,
                                lambda line: self.log(f"passthrough {handler.command} {path} {line}"))
        self.log(f"passthrough {handler.command} {path} status={status} normalized={int(normalized)} ms={round((time.monotonic() - started) * 1000)}")


# Backwards-compatible alias for callers expecting the original internal helper name.
_PassthroughRelay = PassthroughRelay

__all__ = [
    "AnthropicResponsesBridge",
    "EFFORT_LABELS",
    "GeminiResponsesBridge",
    "ModelSpec",
    "PassthroughRelay",
    "PrefixedStream",
    "ResponsesUpstream",
    "VALID_EFFORTS",
    "_PassthroughRelay",
    "anthropic_to_responses_payload",
    "decode_thought_signature",
    "encode_thought_signature",
    "gemini_to_responses_payload",
    "iter_sse_events",
    "normalize_anthropic_messages",
    "normalize_effort",
    "normalize_schema",
    "parse_fc_args",
    "read_http_body",
    "split_model_effort",
]
