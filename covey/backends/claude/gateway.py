"""A model gateway's Anthropic Messages models inside the Claude Code Harness (core/gateways.py).

Models join Claude Code's launch list under their gateway prefix (e.g. ``ark/<model>``), keeping
``~/.claude/settings.json`` and existing default/picker models untouched. Each turn on a gateway
model starts a per-turn loopback BusyRelay that strips host auth headers, injects the gateway's
own credential in memory, and exposes only a placeholder token + loopback URL through ``--settings``
(never placing real secrets in argv, logs or host settings, and never touching ``options["mcp_config"]``).
"""
from __future__ import annotations

import contextlib
import dataclasses

from covey.backends.claude import redaction, subagents
from covey.backends.gateway import connection
from covey.backends.gateway.catalog import retry_notice
from covey.backends.gateway.relay import BusyRelay
from covey.core import gateways

PLACEHOLDER_KEY = "covey-gateway-relay"
AUTH_DROP_HEADERS = frozenset({"authorization", "x-api-key"})


def _launch_rows(gateway, models: dict) -> dict:
    found = {}
    for model, row in models.items():
        slug = gateway.prefix + model
        found[slug] = {
            "slug": slug,
            "display_name": (row.get("display_name") or model) + f" ({gateway.display})",
            "description": str(row.get("description") or ""),
            "visibility": "list",
            "supported_reasoning_levels": [dict(x) for x in (row.get("supported_reasoning_levels") or [])],
            "default_reasoning_level": str(row.get("default_reasoning_level") or ""),
        }
    return found


def cached(ctx) -> dict:
    """Every Claude gateway's cached/static models; unconfigured or unreachable gateways return empty."""
    found = {}
    for gateway in gateways.for_harness("claude"):
        try:
            found.update(_launch_rows(gateway, connection.cached_catalog(gateway, ctx.state_dir, connection.MESSAGES)))
        except ValueError:
            pass
    return found


def refresh(ctx) -> dict:
    """Refresh every Claude gateway's catalog without hiding Claude Code's native models on error."""
    found = {}
    for gateway in gateways.for_harness("claude"):
        try:
            found.update(_launch_rows(gateway, connection.refresh_catalog(gateway, ctx.state_dir, connection.MESSAGES)))
        except ValueError:
            pass
    return found


def check(ctx, gateway) -> dict:
    """Validate the prefixed model and reasoning effort against the gateway's Messages catalog."""
    model = ctx.model[len(gateway.prefix):]
    return connection.check_model(gateway, ctx.state_dir, connection.MESSAGES, model, ctx.effort)


def auth_headers(gateway, key: str) -> dict:
    """Upstream headers injected by the per-turn loopback relay (kept strictly in memory)."""
    auth_env = getattr(gateway, "claude_auth_env", "") or "ANTHROPIC_AUTH_TOKEN"
    if auth_env == "ANTHROPIC_API_KEY":
        auth = {"x-api-key": key}
    else:
        auth = {"Authorization": "Bearer " + key}
    return {**gateway.header_dict(), **auth}


def settings_env(gateway, base_url: str, env: dict) -> dict:
    """Per-turn ``--settings.env`` overlay: loopback relay URL, placeholder auth, and loopback NO_PROXY."""
    hosts = [h.strip() for h in (env.get("NO_PROXY") or env.get("no_proxy") or "").split(",") if h.strip()]
    no_proxy = ",".join(dict.fromkeys([*hosts, "127.0.0.1", "localhost", "::1"]))
    auth_env = getattr(gateway, "claude_auth_env", "") or "ANTHROPIC_AUTH_TOKEN"
    if auth_env == "ANTHROPIC_API_KEY":
        auth_pair = {"ANTHROPIC_API_KEY": PLACEHOLDER_KEY, "ANTHROPIC_AUTH_TOKEN": ""}
    else:
        auth_pair = {"ANTHROPIC_AUTH_TOKEN": PLACEHOLDER_KEY, "ANTHROPIC_API_KEY": ""}
    return {
        "ANTHROPIC_BASE_URL": base_url,
        **auth_pair,
        "NO_PROXY": no_proxy,
        "no_proxy": no_proxy,
        redaction.GATEWAY_MODELS_ENV: "0",
    }


@contextlib.contextmanager
def turn(ctx, env, *, request=None):
    """Bind a Claude Code turn on a gateway model to a per-turn loopback relay; passthrough for native models."""
    gateway = gateways.for_model("claude", ctx.model)
    if gateway is None:
        yield ctx, env
        return
    models = check(ctx, gateway)
    key = connection.api_key(gateway)
    if not key:
        raise ValueError(gateway.missing_key)
    bare = ctx.model[len(gateway.prefix):]
    effort = "" if (bare in models and not models[bare].get("supported_reasoning_levels")) else ctx.effort
    notify = retry_notice(request, gateway) if request is not None else None
    relay = BusyRelay(
        gateway.url(),
        notify=notify,
        log=connection.relay_log(gateway, ctx.state_dir),
        name=gateway.name,
        display=gateway.display,
        inject_headers=auth_headers(gateway, key),
        drop_headers=AUTH_DROP_HEADERS,
    )
    with relay:
        existing_settings = dict(ctx.options.get(redaction.SETTINGS_ENV) or {})
        merged_settings = {**existing_settings, **settings_env(gateway, relay.base_url, env)}
        options = {
            **ctx.options,
            redaction.SETTINGS_ENV: merged_settings,
            "model_provider": gateway.name,
            "harness_label": f"Claude Code ({gateway.display})",
        }
        if subagents.OPTION not in options:
            # Non-Anthropic gateways cannot resolve Claude tier aliases ("sonnet"/"haiku") for subagents.
            options[subagents.OPTION] = ""
        yield dataclasses.replace(ctx, model=bare, effort=effort, options=options), env
