"""A gateway's models on the launch card, and unified per-turn local relays / protocol bridges for all four Harnesses.

Provides:
- Launch-catalog rows (``<prefix><model>``, named "(<display name>)", with Codex's ``ultra`` where it applies).
- ``retry_notice`` that puts a relay's 429 runs on the task card.
- ``turn_relay`` (legacy Codex BusyRelay entry) and ``gateway_relay`` (unified per-turn context manager for
  ``codex``, ``claude``, ``agy`` and ``dsh`` combining ``BusyTransport``, ``quota_hold``, lazy credentials,
  optional standard Anthropic request normalization, and stdlib Responses protocol bridges).
"""
from __future__ import annotations

import contextlib
import dataclasses
import time

from covey.backends.gateway import connection
from covey.backends.gateway.relay import RECOVERED, RETRYING, BusyRelay, BusyTransport, read_http_body
from covey.core import quota_hold
from covey.core.metrics import clock_text

# Codex runs ultra itself: the request carries xhigh plus a developer message turning on
# proactive sub-agent delegation (codex-cli 0.164.0, checked against a local stand-in
# provider). Acme never sees "ultra", so its directory does not list it; an
# Acme model has it when the account's model of the same name does and Acme serves xhigh.
ULTRA, ULTRA_WIRE = "ultra", "xhigh"

# Placeholder credential injected into child processes when a loopback relay supplies real upstream credentials.
PLACEHOLDER_KEY = "covey-gateway-relay"
# Antigravity defaults non-built-in gateway models to a 256K auto-compact threshold; 1M-window models match 512K.
AGY_AUTO_COMPACT_1M = "512K"


def efforts(row):
    return [level["effort"] for level in (row or {}).get("supported_reasoning_levels", [])]


def has_ultra(model, row, account):
    return ULTRA in efforts(account.get(model)) and ULTRA_WIRE in efforts(row)


def launch_catalog(gateway, models, account):
    return {gateway.prefix + model: {**row, "display_name": row["display_name"] + f" ({gateway.display})",
                             "supported_reasoning_levels": row["supported_reasoning_levels"]
                             + ([{"effort": ULTRA}] if has_ultra(model, row, account) else [])}
            for model, row in models.items()}


def with_loopback_no_proxy(env: dict[str, str]) -> dict[str, str]:
    """Return a copy of ``env`` with loopback hosts appended to both ``NO_PROXY`` and ``no_proxy``."""
    raw = env.get("NO_PROXY")
    if not raw:
        raw = env.get("no_proxy", "")
    hosts = [h.strip() for h in str(raw).split(",") if h.strip()]
    no_proxy = ",".join(dict.fromkeys(hosts + ["127.0.0.1", "localhost", "::1"]))
    return {**env, "NO_PROXY": no_proxy, "no_proxy": no_proxy}


def model_specs(gateway, rows: dict, default_model: str = "", default_effort: str = "high") -> list:
    """Convert ``connection.parse_catalog`` rows into ``ModelSpec`` instances for protocol bridges."""
    from covey.backends.gateway.bridges import VALID_EFFORTS, ModelSpec

    specs: list[ModelSpec] = []
    seen: set[str] = set()
    fallback_effort = default_effort if default_effort in VALID_EFFORTS else "high"
    for model_id, row in (rows or {}).items():
        if not isinstance(model_id, str) or not model_id or not isinstance(row, dict):
            continue
        # A model without reasoning (connection.parse_catalog ``no_reasoning``) has no levels: the bridge sends it none.
        levels = tuple(e for e in efforts(row) if e in VALID_EFFORTS) or (() if row.get("no_reasoning") else VALID_EFFORTS)
        row_default = str(row.get("default_reasoning_level") or "")
        picked_default = next((e for e in (row_default, fallback_effort) if e in levels), levels[0] if levels else "")
        default_ctx = 1048576 if "gemini" in model_id.lower() else 200000
        raw_max = row.get("max_tokens")
        max_tok = raw_max if isinstance(raw_max, int) and raw_max > 0 else default_ctx
        raw_out = row.get("max_output_tokens")
        max_out = raw_out if isinstance(raw_out, int) and raw_out > 0 else 65536
        uid = str(row.get("upstream_id") or "").strip()
        specs.append(ModelSpec(
            id=model_id,
            display_name=str(row.get("display_name") or model_id),
            efforts=levels,
            default_effort=picked_default,
            max_tokens=max_tok,
            max_output_tokens=max_out,
            upstream_id=uid if uid != model_id else "",
        ))
        seen.add(model_id)
    if default_model and default_model not in seen:
        uid = connection.resolve_upstream_model(gateway, default_model, catalog_rows=rows)
        default_ctx = 1048576 if "gemini" in default_model.lower() else 200000
        specs.insert(0, ModelSpec(
            id=default_model,
            display_name=default_model,
            efforts=VALID_EFFORTS,
            default_effort=fallback_effort,
            max_tokens=default_ctx,
            max_output_tokens=65536,
            upstream_id=uid if uid != default_model else "",
        ))
    return specs


def agy_auto_compact_override(specs: list, upstream_model: str) -> str:
    """Return ``'512K'`` for 1M-window Antigravity gateway models whose usable budget reaches 512K, else ``''``."""
    spec = next((m for m in specs if m.id == upstream_model or m.target_id == upstream_model), None)
    if spec is not None:
        usable = spec.max_tokens - max(40000, spec.max_output_tokens)
        return AGY_AUTO_COMPACT_1M if spec.max_tokens >= 1000000 and usable >= 512000 else ""
    return AGY_AUTO_COMPACT_1M if "gemini" in str(upstream_model or "").lower() else ""


def busy_text(busy):
    waited = clock_text(busy.seconds)
    if busy.state == RETRYING:
        text = f"{busy.reason}，正在第 {busy.retries} 次重试，已持续 {waited}"
    elif busy.state == RECOVERED:
        text = f"{busy.reason}，重试 {busy.retries} 次后恢复，持续 {waited}"
    else:
        text = f"{busy.reason}，重试 {busy.retries} 次、持续 {waited} 仍未恢复，本轮结束"
    if busy.runs > 1:  # Short runs that never reached the card count here too.
        text += f"；本轮共繁忙 {busy.runs} 次，重试 {busy.total_retries} 次，累计 {clock_text(busy.total_seconds)}"
    return text


def retry_notice(request, gateway):
    """The relay's ``notify``: a run of the gateway's 429s on the card. Each run the card hears of is one
    执行过程 line, under its sub-task when a sub-agent waits, with its count and the thread's totals for
    the turn; its own key, so Codex's own retry notes (backend-retry) never write over it. Only the main
    task's waits take the status line (模型请求重试中: which try, how long so far, busy or rate-limited;
    no wait to show and no limit); the run's end gives it back and, being only a count, never asks for an
    urgent redraw."""
    if request is None:
        return None

    def notify(busy):
        busy = dataclasses.replace(busy, display=gateway.display)  # Whatever the relay called it, the card names this one.
        data = {"id": f"{gateway.name}-busy-{busy.runs}", "title": gateway.busy_note(), "text": busy_text(busy)}
        if busy.child:
            data["child_id"] = busy.child
        if busy.state != RETRYING:
            data["urgent"] = False
        elif not busy.child:
            data["retry"] = {"attempt": busy.retries, "reason": busy.reason,
                             "since": int((time.time() - busy.seconds) * 1000)}
        request.emit("progress_note", data)
    return notify


def turn_relay(request, gateway, state_dir):
    """The local relay one gateway turn talks to (gateway/relay.py), to use as a context manager that lives
    exactly as long as the turn; its waits show on the card (retry_notice), and a gateway that says when its spent
    quota resets has it held (core/quota_hold.py)."""
    return BusyRelay(gateway.url(), notify=retry_notice(request, gateway),
                     log=connection.relay_log(gateway, state_dir), name=gateway.name, display=gateway.display,
                     hold=quota_hold.Hold(state_dir, gateway) if gateway.quota_pattern else None)


@contextlib.contextmanager
def gateway_relay(request, gateway, state_dir, harness: str, *, model: str = "", effort: str = "",
                  env=None, window=None):
    """Unified per-turn loopback relay / protocol bridge for ``codex``, ``claude``, ``agy`` and ``dsh``.

    Integrates ``BusyTransport`` (429 retry + ``Retry-After`` wait), ``quota_hold.Hold`` (403 daily quota fuse),
    lazy credential loading (``relay_lazy``), optional standard Anthropic normalization, upstream model-id rewriting,
    and stdlib OpenAI Responses -> Anthropic / Gemini protocol bridges.
    """
    connection.ensure_ready(gateway, env)
    proto, needs_bridge = gateway.wire_for(harness)
    if not proto:
        raise ValueError(f"{gateway.display} 不支持 {harness} 的协议接入")

    notify = retry_notice(request, gateway)
    log = connection.relay_log(gateway, state_dir) if state_dir else None
    hold = quota_hold.Hold(state_dir, gateway) if (state_dir and gateway.quota_pattern) else None
    loader = connection.token_loader(gateway, env)
    headers = connection.gateway_headers(gateway, env)
    upstream_base = connection.upstream_url(gateway, proto, env)

    catalog_rows = connection.cached_catalog(gateway, state_dir, proto) if state_dir else {}
    specs = model_specs(gateway, catalog_rows, default_model=model, default_effort=effort or "high")
    model_map = {spec.id: spec.target_id for spec in specs if spec.upstream_id and spec.upstream_id != spec.id}
    if model and model not in model_map:
        mapped = connection.resolve_upstream_model(gateway, model, state_dir=state_dir, catalog_rows=catalog_rows)
        if mapped != model:
            model_map[model] = mapped

    if harness == "codex":
        lazy = gateway.auth_mode == "relay_lazy"
        with BusyRelay(
            upstream_base,
            window=window,
            notify=notify,
            log=log,
            name=gateway.name,
            display=gateway.display,
            hold=hold,
            token_loader=loader if lazy else None,
            extra_headers=headers if lazy else None,
            model_rewrite=model_map or None,
            spent_format="openai",
            direct=connection.is_loopback(upstream_base),
            retry_429=gateway.retry_429,
        ) as relay:
            yield relay, specs
        return

    transport = BusyTransport(
        window=window,
        notify=notify,
        log=log,
        name=gateway.name,
        display=gateway.display,
        hold=hold,
        retry_429=gateway.retry_429,
    )
    from covey.backends.gateway.bridges import (
        AnthropicResponsesBridge,
        GeminiResponsesBridge,
        PassthroughRelay,
        ResponsesUpstream,
    )
    from covey.core.serving import LoopbackServer

    try:
        if needs_bridge:
            responses_path = "/v1/responses" if gateway.models_path.startswith("/v1/") else "/responses"
            upstream = ResponsesUpstream(
                upstream_base,
                token_loader=loader,
                headers=headers,
                log=log,
                transport=transport,
                responses_path=responses_path,
            )
            if harness == "agy":
                handler_obj = GeminiResponsesBridge(
                    upstream,
                    specs,
                    default_model=model,
                    default_effort=effort or "high",
                    force_effort=(effort == "minimal"),
                    log=log,
                )
            else:
                handler_obj = AnthropicResponsesBridge(
                    upstream,
                    specs,
                    default_model=model,
                    default_effort=effort or "high",
                    force_effort=(harness == "claude" and effort in ("none", "minimal")),
                    log=log,
                )
            label = f"{gateway.name}-{harness}-bridge"
        else:
            is_genai = proto == connection.GENAI
            handler_obj = PassthroughRelay(
                upstream_base,
                token_loader=loader,
                headers=headers,
                auth_header="x-goog-api-key" if is_genai else "Authorization",
                auth_prefix="" if is_genai else "Bearer ",
                log=log,
                transport=transport,
                normalize_anthropic=bool(gateway.normalize_anthropic and proto == connection.MESSAGES),
                model_rewrite=model_map or None,
                spent_format="gemini" if is_genai else "anthropic",
                force_thinking_disabled=(harness == "claude" and proto == connection.MESSAGES and effort == "none"),
            )
            label = f"{gateway.name}-{harness}-relay"
        with LoopbackServer(handler_obj.handle, label, read_body=read_http_body, verbs=("GET", "HEAD", "POST")) as server:
            yield server, specs
    finally:
        transport.close()
