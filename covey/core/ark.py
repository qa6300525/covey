"""Optional standalone ``ark/`` model provider configuration (disabled by default).

When ``COVEY_ARK_ENABLED=1`` is set (and neither an enabled extension nor ``harnesses.json`` already defines
an ``ark`` gateway or ``ark/`` prefix), ``core/gateways.py`` appends this provider for Codex and Claude Code.
Credentials are never read from ``COVEY_*`` variables or stored in code/config: only ``ARK_API_KEY`` or an
owner-only 0600 file (default ``~/.config/harness-bridge/ark-api-key``) is used at runtime.
"""
from __future__ import annotations

from covey.core import env as cenv
from covey.core.process_env import env_flag

NAME = "ark"
PREFIX = "ark/"
DEFAULT_DISPLAY = "Ark Plan"
DEFAULT_BASE_URL = "http://127.0.0.1:18322"
DEFAULT_KEY_ENV = "ARK_API_KEY"
DEFAULT_KEY_FILE = "harness-bridge/ark-api-key"
DEFAULT_HARNESSES = ("codex", "claude")
ALLOWED_HARNESSES = frozenset({"codex", "claude"})
ALLOWED_WIRE_APIS = frozenset({"responses", "chat"})
ALLOWED_CLAUDE_AUTH = frozenset({"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"})

ENABLED_ENV = "COVEY_ARK_ENABLED"
BASE_URL_ENV = "COVEY_ARK_BASE_URL"
DISPLAY_ENV = "COVEY_ARK_DISPLAY"
HARNESSES_ENV = "COVEY_ARK_HARNESSES"
MODELS_ENV = "COVEY_ARK_MODELS"
WIRE_API_ENV = "COVEY_ARK_WIRE_API"
CLAUDE_AUTH_ENV = "COVEY_ARK_CLAUDE_AUTH"


def enabled(environ=None) -> bool:
    """Whether the built-in ``ark/`` provider switch is turned on (default off)."""
    return env_flag(ENABLED_ENV, False, environ)


def signature(environ=None) -> tuple:
    """Cheap snapshot of ``COVEY_ARK_*`` settings so gateway caches refresh when env toggles."""
    return (
        cenv.get(ENABLED_ENV, "", environ),
        cenv.get(BASE_URL_ENV, "", environ),
        cenv.get(DISPLAY_ENV, "", environ),
        cenv.get(HARNESSES_ENV, "", environ),
        cenv.get(MODELS_ENV, "", environ),
        cenv.get(WIRE_API_ENV, "", environ),
        cenv.get(CLAUDE_AUTH_ENV, "", environ),
    )


def _csv(raw: str) -> list[str]:
    items = []
    for part in str(raw or "").split(","):
        text = part.strip()
        if text and text not in items:
            items.append(text)
    return items


def gateway_fields(environ=None) -> dict | None:
    """Gateway field dict for ``core/gateways.parse('ark', ...)`` when enabled, else None."""
    if not enabled(environ):
        return None
    base_url = cenv.get(BASE_URL_ENV, "", environ).strip() or DEFAULT_BASE_URL
    display = cenv.get(DISPLAY_ENV, "", environ).strip() or DEFAULT_DISPLAY
    raw_harnesses = _csv(cenv.get(HARNESSES_ENV, "", environ))
    if raw_harnesses:
        harnesses = [h.lower() for h in raw_harnesses]
        bad = [h for h in harnesses if h not in ALLOWED_HARNESSES]
        if bad:
            raise ValueError(f"{HARNESSES_ENV} only supports: {', '.join(sorted(ALLOWED_HARNESSES))} (got {', '.join(bad)})")
    else:
        harnesses = list(DEFAULT_HARNESSES)
    wire_api = cenv.get(WIRE_API_ENV, "", environ).strip().lower() or "responses"
    if wire_api not in ALLOWED_WIRE_APIS:
        raise ValueError(f"{WIRE_API_ENV} must be one of: {', '.join(sorted(ALLOWED_WIRE_APIS))}")
    claude_auth = cenv.get(CLAUDE_AUTH_ENV, "", environ).strip() or "ANTHROPIC_AUTH_TOKEN"
    if claude_auth not in ALLOWED_CLAUDE_AUTH:
        raise ValueError(f"{CLAUDE_AUTH_ENV} must be one of: {', '.join(sorted(ALLOWED_CLAUDE_AUTH))}")
    models = _csv(cenv.get(MODELS_ENV, "", environ))
    return {
        "display": display,
        "prefix": PREFIX,
        "base_url": base_url,
        "base_url_env": BASE_URL_ENV,
        "key_env": DEFAULT_KEY_ENV,
        "key_file": DEFAULT_KEY_FILE,
        "harnesses": harnesses,
        "default_protocol": "both",
        "codex_wire_api": wire_api,
        "claude_auth_env": claude_auth,
        "models": models,
        "access": "Ark Connector 本地代理密钥（权限 600 的 ~/.config/harness-bridge/ark-api-key 或 ARK_API_KEY）",
    }
