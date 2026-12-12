"""A plugin's turn relay (core/plugin_gateways.py ``turn_relays``) around a Claude Code turn on this machine.

Some model services take Claude Code's requests only once they look like the interactive CLI's, and forbid retries. A plugin
says so with a ``turn_relay`` entry instead of shipping code into the Bridge: when one of its ``activate_when`` signals holds
(a config file of its in the data root, the local ``claude`` wrapper's ``--gateway-status`` naming an endpoint, or the
topic's model carrying its prefix), the turn's Claude Code is pointed (through ``--settings``, backends/claude/upstream.py
SETTINGS_ENV) at a relay on 127.0.0.1 that sends every request on to where it would have gone, with Claude Code's own
credentials, the standard Anthropic request normalization when the plugin asks for it (backends/gateway/relay.py
``normalize_anthropic_messages``) and every answer passed back at once, 429s included. With none of the signals, or for a
model another provider serves, the turn is left exactly as it was. The relay fails open: one that cannot start leaves the
turn as it was and says why in ``<state>/<relay name>/relay.log``; headers and bodies are never logged.
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import time
from pathlib import Path

from covey.backends.claude import upstream
from covey.backends.gateway.catalog import with_loopback_no_proxy
from covey.backends.gateway.relay import is_loopback, normalize_anthropic_messages
from covey.core import plugin_gateways, quota_sources
from covey.core.http_upstream import copy_headers, opener, pipe, send
from covey.core.logs import line_log
from covey.core.process import device_of
from covey.core.providers import provider_of

LOG_LIMIT = 2 * 1024 * 1024
# Explicit per-turn relay contract exported to local Claude wrappers that pin their upstream endpoint.
RELAY_ENDPOINT_ENV = "COVEY_CLAUDE_RELAY_ENDPOINT"
RELAY_UPSTREAM_ENV = "COVEY_CLAUDE_RELAY_UPSTREAM"


def relay_log(state_dir, relay):
    return line_log(Path(state_dir) / relay.name / "relay.log", max_bytes=LOG_LIMIT, keep=2, live=True)


def configured(relay) -> dict | None:
    """``{"path", "url"}`` of the first of ``relay``'s config files that is there, the user's own (nobody else may write
    it) and not ``"enabled": false``; None without one. ``url`` is '' when the file names none."""
    for path in relay.config_files:
        if not Path(path).exists() or quota_sources.owned(path):
            continue
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("enabled") is False:
            continue
        return {"path": path, "url": upstream.checked_url(data.get("url"))}
    return None


class Relay:
    """Loopback HTTP relay: every request on to ``upstream`` with its own headers (normalized when asked), every answer
    streamed back as it came."""

    def __init__(self, target: str, *, normalize: bool, name: str, log=None, timeout=upstream.READ_TIMEOUT):
        self.upstream = target.rstrip("/")
        self.normalize = normalize
        self.timeout = timeout
        self.log = log or (lambda line: None)
        self.opener = opener(direct=is_loopback(self.upstream))
        from covey.core.serving import LoopbackServer  # Here: http.server stays out of a task runner's start.
        self.server = LoopbackServer(self.forward, name + "-turn-relay", read_body=upstream.read_body,
                                     verbs=("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"))

    @property
    def base_url(self) -> str:
        return self.server.base_url

    def __enter__(self):
        self.server.__enter__()
        return self

    def __exit__(self, *args):
        self.server.__exit__(*args)

    def forward(self, handler, body):
        started = time.monotonic()
        path = handler.path.split("?", 1)[0]
        headers = {k: v for k, v in handler.headers.items() if k.lower() not in upstream.HOP}
        changed, send_body = False, body
        if self.normalize and handler.command == "POST" and path == "/v1/messages":
            encoding = handler.headers.get("Content-Encoding", "identity")
            headers, send_body, changed, plain_body = normalize_anthropic_messages(headers, body or b"", encoding)
            if plain_body:
                headers = {k: v for k, v in headers.items() if k.lower() != "content-encoding"}
        headers["Accept-Encoding"] = "identity"
        try:
            status, response = send(self.opener, handler.command, self.upstream + handler.path,
                                    send_body if send_body else None, headers, self.timeout)
        except OSError as exc:
            self.log(f"{handler.command} {path} upstream_error={type(exc).__name__} normalized={int(changed)} "
                     f"ms={round((time.monotonic() - started) * 1000)}")
            data = json.dumps({"type": "error", "error": {"type": "api_error", "message": "本地中继连不上模型服务"}},
                              ensure_ascii=False).encode("utf-8")
            handler.send_response(502)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(data)))
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(data)
            handler.close_connection = True
            return
        with response:
            try:
                handler.send_response(status)
                copy_headers(handler, response, upstream.RESPONSE_DROP)
                handler.send_header("Connection", "close")
                handler.end_headers()
                handler.close_connection = True
                if handler.command != "HEAD":
                    pipe(handler, response)
            except (BrokenPipeError, ConnectionResetError):
                handler.close_connection = True
        self.log(f"{handler.command} {path} status={status} normalized={int(changed)} "
                 f"ms={round((time.monotonic() - started) * 1000)}")


def _activated(relay, ctx, env, log) -> str:
    """Where ``relay``'s requests go on to when it takes the turn, '' when it does not; never raises. The wrapper is asked
    only when the relay says to: first as a signal (no config file, no prefix), then for the address."""
    model = str(getattr(ctx, "model", "") or "")
    prefixed = bool(relay.prefix) and model.startswith(relay.prefix)
    config = configured(relay)
    endpoint = None  # None: the wrapper not asked yet.
    try:
        if config is None and not prefixed:
            if not relay.wrapper_gateway_status:
                return ""
            endpoint = upstream.gateway_status(ctx, env)
            if not endpoint:
                return ""
        if str(env.get("ANTHROPIC_BASE_URL") or "").strip():
            return upstream.checked_url(env["ANTHROPIC_BASE_URL"])
        if endpoint is None and relay.wrapper_gateway_status:
            endpoint = upstream.gateway_status(ctx, env)
        target = endpoint or upstream.settings_upstream(env) or (config or {}).get("url") or relay.base_url
    except (upstream.Unavailable, ValueError) as exc:
        log(f"skipped=upstream_unavailable detail={type(exc).__name__}")
        return ""
    if not target:
        log("skipped=no_upstream")
    return target or ""


@contextlib.contextmanager
def plugin_turn(ctx, env):
    """``(ctx, env)`` of a Claude Code turn inside the first enabled plugin relay that takes it (see the module
    docstring); the turn as it was when none does."""
    model = str(getattr(ctx, "model", "") or "")
    relays = plugin_gateways.turn_relays() if not device_of(ctx) and not ctx.options.get("claude_provider_handled") else ()
    provider = provider_of("claude", model) if relays else None
    for relay in relays:
        if provider is not None and provider.prefix and not (relay.prefix and model.startswith(relay.prefix)):
            continue  # A model another provider serves: its own route, never a relay's.
        log = relay_log(ctx.state_dir, relay)
        target = _activated(relay, ctx, env, log)
        if not target:
            continue
        try:
            server = Relay(target, normalize=relay.normalize_anthropic, name=relay.name, log=log)
        except OSError as exc:
            log(f"skipped=bind_error detail={type(exc).__name__}")
            break
        loopback = with_loopback_no_proxy(env)
        turn_env = dict(relay.turn_env)
        settings = {"ANTHROPIC_BASE_URL": server.base_url, "NO_PROXY": loopback["NO_PROXY"],
                    "no_proxy": loopback["no_proxy"], upstream.GATEWAY_MODELS_ENV: "0", **turn_env}
        relay_env = {RELAY_ENDPOINT_ENV: server.base_url, RELAY_UPSTREAM_ENV: server.upstream}
        bare = model[len(relay.prefix):] if relay.prefix and model.startswith(relay.prefix) else model
        with server:
            yield (dataclasses.replace(ctx, model=bare or ctx.model,
                                       options={**ctx.options, upstream.SETTINGS_ENV: settings}),
                   {**env, **turn_env, **relay_env})
        return
    yield ctx, env
